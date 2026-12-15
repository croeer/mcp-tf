variable "region" { type = string }
variable "name" { type = string }
variable "wp_host" {
  type        = string
  description = "WordPress hostname used for HTTPS requests to the Amelia MCP endpoint."
}
variable "callback" {
  type = string
  validation {
    condition     = can(regex("^https://chatgpt[.]com/(connector/oauth/[a-zA-Z0-9._~-]+|connector_platform_oauth_redirect)$", var.callback))
    error_message = "Use the exact ChatGPT OAuth callback URL."
  }
}
data "aws_caller_identity" "me" {}
data "aws_partition" "current" {}
locals {
  wp_parameter_name = "/${var.name}/wordpress"
  name              = var.name
  origin            = aws_apigatewayv2_api.api.api_endpoint
  resource          = "${local.origin}/mcp"
  scope             = "amelia/occupancy"
  login             = "https://${aws_cognito_user_pool_domain.login.domain}.auth.${var.region}.amazoncognito.com"
}
resource "aws_cognito_user_pool" "pool" {
  name = local.name
  admin_create_user_config {
    allow_admin_create_user_only = true
  }
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
}
resource "aws_cognito_user_pool_domain" "login" {
  domain       = "${local.name}-${data.aws_caller_identity.me.account_id}"
  user_pool_id = aws_cognito_user_pool.pool.id
}
resource "aws_cognito_resource_server" "mcp" {
  identifier   = "amelia"
  name         = local.name
  user_pool_id = aws_cognito_user_pool.pool.id
  scope {
    scope_name        = "occupancy"
    scope_description = "Read aggregated occupancy"
  }
}
resource "aws_cognito_user_pool_client" "chat" {
  name                                 = local.name
  user_pool_id                         = aws_cognito_user_pool.pool.id
  generate_secret                      = true
  supported_identity_providers         = ["COGNITO"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = [local.scope]
  depends_on                           = [aws_cognito_resource_server.mcp]
  callback_urls                        = [var.callback]
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors        = "ENABLED"
}
resource "aws_cloudwatch_log_group" "logs" {
  name              = "/aws/lambda/${local.name}"
  retention_in_days = 7
}
resource "aws_iam_role" "fn" {
  name               = local.name
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }] })
}
resource "aws_iam_role_policy" "fn" {
  role = aws_iam_role.fn.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = "ssm:GetParameter", Resource = "arn:${data.aws_partition.current.partition}:ssm:${var.region}:${data.aws_caller_identity.me.account_id}:parameter${local.wp_parameter_name}" },
    { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.logs.arn}:*" }
  ] })
}
data "archive_file" "app" {
  type        = "zip"
  source_file = "${path.module}/app.py"
  output_path = "${path.module}/lambda.zip"
}
resource "aws_lambda_function" "app" {
  function_name    = local.name
  role             = aws_iam_role.fn.arn
  handler          = "app.handler"
  runtime          = "python3.12"
  timeout          = 28
  memory_size      = 256
  filename         = data.archive_file.app.output_path
  source_code_hash = data.archive_file.app.output_base64sha256
  depends_on       = [aws_iam_role_policy.fn]
  environment {
    variables = {
      ORIGIN            = local.origin
      LOGIN             = local.login
      WP_HOST           = var.wp_host
      WP_PARAMETER_NAME = local.wp_parameter_name
      CLIENT            = aws_cognito_user_pool_client.chat.id
      SCOPE             = local.scope
    }
  }
}
resource "aws_apigatewayv2_api" "api" {
  name          = local.name
  protocol_type = "HTTP"
}
resource "aws_apigatewayv2_authorizer" "jwt" {
  api_id           = aws_apigatewayv2_api.api.id
  name             = local.name
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  jwt_configuration {
    issuer   = "https://${aws_cognito_user_pool.pool.endpoint}"
    audience = [local.resource, aws_cognito_user_pool_client.chat.id]
  }
}
resource "aws_apigatewayv2_integration" "app" {
  api_id                 = aws_apigatewayv2_api.api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.app.invoke_arn
  payload_format_version = "2.0"
}
resource "aws_apigatewayv2_route" "mcp" {
  api_id               = aws_apigatewayv2_api.api.id
  route_key            = "POST /mcp"
  target               = "integrations/${aws_apigatewayv2_integration.app.id}"
  authorization_type   = "JWT"
  authorizer_id        = aws_apigatewayv2_authorizer.jwt.id
  authorization_scopes = [local.scope]
}
resource "aws_apigatewayv2_route" "public" {
  for_each  = toset(["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server", "/mcp"])
  api_id    = aws_apigatewayv2_api.api.id
  route_key = "GET ${each.value}"
  target    = "integrations/${aws_apigatewayv2_integration.app.id}"
}
resource "aws_apigatewayv2_stage" "live" {
  api_id      = aws_apigatewayv2_api.api.id
  name        = "$default"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 10
    throttling_rate_limit  = 5
  }
}
resource "aws_lambda_permission" "api" {
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.app.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.api.execution_arn}/*/*/*"
}
output "mcp_url" { value = local.resource }
output "client_id" { value = aws_cognito_user_pool_client.chat.id }
output "pool_id" { value = aws_cognito_user_pool.pool.id }
output "wp_parameter_name" { value = local.wp_parameter_name }
output "account_id" { value = data.aws_caller_identity.me.account_id }

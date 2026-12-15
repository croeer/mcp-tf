#!/usr/bin/env bash
set -euo pipefail
export AWS_REGION=eu-central-1 AWS_DEFAULT_REGION=eu-central-1 AWS_PAGER=""

out() {
  terragrunt output -raw "$1"
}

pool=$(out pool_id)
client=$(out client_id)
url=$(out mcp_url)
[[ "$url" == https://*.execute-api.eu-central-1.amazonaws.com/mcp ]] || {
  echo "Check deployment and region" >&2
  exit 1
}
case "${1:-}" in
secret)
  parameter=$(out wp_parameter_name)
  python3 -c 'import json,getpass,sys
print("WordPress login: ",file=sys.stderr,end="",flush=True)
user=input().strip()
pw=getpass.getpass("WordPress application password: ")
if not user or not pw: sys.exit(1)
print(json.dumps(dict(username=user,password=pw)))' </dev/tty | aws ssm put-parameter --name "$parameter" --type SecureString --tier Standard --value file:///dev/stdin --overwrite >/dev/null
  ;;
invite)
  aws cognito-idp admin-create-user --user-pool-id "$pool" --username "${2:?email}" --user-attributes "Name=email,Value=$2" Name=email_verified,Value=true --desired-delivery-mediums EMAIL >/dev/null
  ;;
connect)
  curl --fail --silent --show-error --retry 3 "${url%/mcp}/.well-known/oauth-protected-resource/mcp"
  printf '\nMCP URL: %s\nClient ID: %s\nClient secret (private):\n' "$url" "$client"
  aws cognito-idp describe-user-pool-client --user-pool-id "$pool" --client-id "$client" --query UserPoolClient.ClientSecret --output text
  ;;
*)
  echo 'Usage: bash setup.sh secret | invite EMAIL | connect'
  exit 2
  ;;
esac

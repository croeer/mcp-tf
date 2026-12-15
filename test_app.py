import os, sys, json, unittest
from unittest.mock import patch, MagicMock
import app

today = app.datetime.now(app.ZoneInfo("Europe/Berlin")).date().isoformat()
row = dict(
    id=1,
    bookingStart=today + " 15:00:00",
    bookingEnd=today + " 18:00:00",
    serviceId=4,
    status="approved",
    internalNotes="PRIVATE",
    bookings=[
        dict(status="approved", persons=9, customerId=123),
        dict(status="canceled", persons=8),
        dict(status="approved", persons=2),
    ],
)


@patch.dict(
    os.environ,
    dict(
        ORIGIN="https://test",
        LOGIN="https://login",
        CLIENT="client",
        SCOPE="amelia/occupancy",
        WP_HOST="wordpress.example.test",
        WP_PARAMETER_NAME="/test/wordpress",
    ),
)
class Test(unittest.TestCase):
    def call(self, method="tools/call", name="get_slot_occupancy", args=None, **claims):
        jwt = dict(token_use="access", scope="amelia/occupancy", client_id="client")
        jwt.update(claims)
        return app.handler(
            dict(
                rawPath="/mcp",
                requestContext=dict(
                    http=dict(method="POST"), authorizer=dict(jwt=dict(claims=jwt))
                ),
                body=json.dumps(
                    dict(
                        id=1,
                        jsonrpc="2.0",
                        method=method,
                        params=dict(name=name, arguments=args or {}),
                    )
                ),
            ),
            None,
        )

    def test_permissions(self):
        with patch("app.appointments") as upstream:
            for c in [
                dict(token_use="id"),
                dict(scope="other"),
                dict(client_id="other"),
                dict(aud="other"),
            ]:
                self.assertEqual(self.call(**c)["statusCode"], 403)
            for c in [
                dict(name="amelia-cancel-booking"),
                dict(method="tools/write"),
                dict(args={"days": 91}),
                dict(args={"url": "other"}),
                dict(args={"days": True}),
            ]:
                self.assertIn("error", json.loads(self.call(**c)["body"]))
            upstream.assert_not_called()

    def test_list(self):
        tools = json.loads(self.call("tools/list")["body"])["result"]["tools"]
        self.assertEqual([x["name"] for x in tools], ["get_slot_occupancy"])

    def test_totals(self):
        with patch("app.appointments", return_value=[row, dict(row, status="pending")]):
            body = self.call()["body"]
            for key in ["PRIVATE", "customerId", "internalNotes", "bookings"]:
                self.assertNotIn(key, body)
            slots = json.loads(body)["result"]["structuredContent"]["slots"]
            self.assertEqual([(s["groups"], s["persons"]) for s in slots], [(2, 11)])

    def test_failure(self):
        with patch("app.appointments", side_effect=RuntimeError("PRIVATE")):
            body = self.call()["body"]
            self.assertNotIn("PRIVATE", body)
            self.assertTrue(json.loads(body)["result"]["isError"])

    def test_pages(self):
        sdk = MagicMock()
        get_parameter = sdk.client.return_value.get_parameter
        get_parameter.return_value = {
            "Parameter": {"Value": json.dumps(dict(username="test", password="test"))}
        }

        def response(result):
            r = MagicMock(status=200)
            r.getheader.return_value = "session"
            r.read.return_value = json.dumps(dict(result=result))
            return r

        def page(i):
            return response(
                dict(
                    structuredContent=dict(
                        filteredCount=2,
                        appointments={today: dict(appointments=[dict(row, id=i)])},
                    )
                )
            )

        with patch.dict(sys.modules, {"boto3": sdk}), patch(
            "app.http.client.HTTPSConnection"
        ) as conn:
            client = conn.return_value
            for last in [2, 1]:
                client.getresponse.side_effect = [
                    response(dict(protocolVersion=app.VERSIONS[0])),
                    response({}),
                    page(1),
                    page(last),
                ]
                if last == 1:
                    with self.assertRaises(RuntimeError):
                        app.appointments()
                else:
                    self.assertEqual(len(app.appointments()), 2)
                request = client.request.call_args.args
                conn.assert_called_with("wordpress.example.test", timeout=4)
                sdk.client.assert_called_with("ssm")
                get_parameter.assert_called_with(Name="/test/wordpress", WithDecryption=True)
                self.assertEqual(request[3]["Authorization"], "Basic dGVzdDp0ZXN0")
                self.assertEqual(request[3]["Mcp-Session-Id"], "session")
                self.assertEqual(
                    json.loads(request[2])["params"],
                    dict(
                        name="amelia-list-appointments",
                        arguments=dict(limit=25, page=2),
                    ),
                )

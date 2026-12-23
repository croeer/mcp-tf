import os, sys, json, unittest
from datetime import date, timedelta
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


def slot(day, **updates):
    return dict(row, bookingStart=day + " 15:00:00", bookingEnd=day + " 18:00:00", **updates)


def period(start, end):
    return dict(periodStart=start, periodEnd=end)


event = dict(
    id=1,
    name="Töpferkurs",
    status="approved",
    show=True,
    periods=[period("2024-03-31 13:00:00", "2024-03-31 15:00:00")],
    bookedSpots=12,
    maxCapacity=10,
    description="PRIVATE",
    bookings=[dict(customerId=123, persons=1)],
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
        with patch("app.amelia_rows") as upstream:
            for c in [
                dict(token_use="id"),
                dict(scope="other"),
                dict(client_id="other"),
                dict(aud="other"),
            ]:
                self.assertEqual(self.call(**c)["statusCode"], 403)
                self.assertEqual(self.call(name="get_event_statistics", **c)["statusCode"], 403)
            for c in [
                dict(name="amelia-cancel-booking"),
                dict(name="amelia-list-events"),
                dict(name="get_event_statistics", args={"name": "amelia-book-event"}),
                dict(name="get_event_statistics", args={"days": 91}),
                dict(method="tools/write"),
                dict(args={"days": 91}),
                dict(args={"url": "other"}),
                dict(args={"days": True}),
            ]:
                self.assertIn("error", json.loads(self.call(**c)["body"]))
            upstream.assert_not_called()

    def test_list(self):
        tools = json.loads(self.call("tools/list")["body"])["result"]["tools"]
        self.assertEqual(
            [x["name"] for x in tools], ["get_slot_occupancy", "get_event_statistics"]
        )
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.assertIn("vergangene Termine", tools[0]["description"])

    def test_past_occupancy(self):
        rows = [slot(day) for day in ("2024-03-01", "2024-02-29", "2024-02-28")]
        with patch("app.amelia_rows", return_value=rows) as upstream:
            body = self.call(args={"start": "2024-02-29"})["body"]
            upstream.assert_called_once_with(date(2024, 2, 29), date(2024, 3, 1), events=False)
        slots = json.loads(body)["result"]["structuredContent"]["slots"]
        self.assertEqual(
            [(s["start"], s["groups"], s["persons"]) for s in slots],
            [("2024-02-29T15:00:00", 2, 11)],
        )

    def test_window_limits(self):
        def day(offset):
            return date.fromisoformat(today) + timedelta(days=offset)

        for offset, days in [(-365, 90), (-1, 3), (0, 90), (89, 1)]:
            with self.subTest(offset=offset, days=days):
                args = dict(start=day(offset).isoformat(), days=days)
                self.assertEqual(app.window(args), (day(offset), day(offset + days)))

        with patch("app.amelia_rows") as upstream:
            for offset, days in [(-365, 91), (-1, 0), (89, 2), (90, 1)]:
                with self.subTest(offset=offset, days=days):
                    args = dict(start=day(offset).isoformat(), days=days)
                    error = json.loads(self.call(args=args)["body"])["error"]
                    self.assertEqual(error["code"], -32602)
            upstream.assert_not_called()

    def test_totals(self):
        with patch("app.amelia_rows", return_value=[row, dict(row, status="pending")]):
            body = self.call()["body"]
            for key in ["PRIVATE", "customerId", "internalNotes", "bookings"]:
                self.assertNotIn(key, body)
            slots = json.loads(body)["result"]["structuredContent"]["slots"]
            self.assertEqual([(s["groups"], s["persons"]) for s in slots], [(2, 11)])

    def test_failure(self):
        with patch("app.amelia_rows", side_effect=RuntimeError("PRIVATE")):
            body = self.call()["body"]
            self.assertNotIn("PRIVATE", body)
            self.assertTrue(json.loads(body)["result"]["isError"])

    def test_event_statistics(self):
        periods = [
            period("2024-04-01 00:00", "2024-04-01 12:00"),
            period("2024-03-31 16:00", "2024-03-31 18:00"),
            period("2024-03-30 23:00", "2024-03-31 01:00"),
        ]
        rows = [
            dict(event, status="closed", bookedSpots=0),
            dict(event, status="full", periods=periods),
            dict(event, status="canceled"),
            dict(event, status="rejected"),
            dict(event, show=False),
            dict(event, periods=[period("2024-03-30 20:00", "2024-03-31 00:00")]),
            dict(event, periods=periods[:1]),
        ]
        with patch("app.amelia_rows", return_value=rows) as upstream:
            body = self.call(name="get_event_statistics", args={"start": "2024-03-31"})["body"]
            upstream.assert_called_once_with(date(2024, 3, 31), date(2024, 4, 1), events=True)
        result = json.loads(body)["result"]
        expected = dict(
            timezone="Europe/Berlin",
            events=[
                dict(name="Töpferkurs", persons=12, periods=[
                    dict(start="2024-03-30T23:00:00", end="2024-03-31T01:00:00"),
                    dict(start="2024-03-31T16:00:00", end="2024-03-31T18:00:00"),
                ]),
                dict(name="Töpferkurs", persons=0, periods=[
                    dict(start="2024-03-31T13:00:00", end="2024-03-31T15:00:00"),
                ]),
            ],
        )
        self.assertEqual(result["structuredContent"], expected)
        self.assertEqual(json.loads(result["content"][0]["text"]), expected)
        self.assertNotIn("PRIVATE", body)

    def test_invalid_event_data(self):
        for changes in [
            dict(bookedSpots=-1), dict(bookedSpots=True), dict(bookedSpots=None),
            dict(name=""), dict(periods=[]), dict(status="unknown"),
            dict(periods=[period("2024-03-31", "2024-04-01")]),
            dict(periods=[period("2024-03-31 18:00", "2024-03-31 17:00")]),
        ]:
            with self.subTest(changes=changes), patch(
                "app.amelia_rows", return_value=[event, dict(event, **changes)]
            ):
                body = self.call(name="get_event_statistics", args={"start": "2024-03-31"})["body"]
                self.assertTrue(json.loads(body)["result"]["isError"])
                self.assertNotIn("PRIVATE", body)
                self.assertNotIn("structuredContent", body)

    def mock_amelia(self, *pages):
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

        sdk_patch = patch.dict(sys.modules, {"boto3": sdk})
        conn_patch = patch("app.http.client.HTTPSConnection")
        sdk_patch.start()
        self.addCleanup(sdk_patch.stop)
        conn = conn_patch.start()
        self.addCleanup(conn_patch.stop)
        conn.return_value.getresponse.side_effect = [
            response(dict(protocolVersion=app.VERSIONS[0])),
            response({}),
            *(response(dict(structuredContent=page)) for page in pages),
        ]
        return conn, sdk

    def test_event_pages(self):
        conn, _ = self.mock_amelia(
            dict(count=2, countTotal=500, events=[event]),
            dict(count=2, countTotal=500, events=[dict(event, id=2, bookedSpots=3)]),
        )
        args = dict(start="2024-03-30", days=3)
        body = self.call(name="get_event_statistics", args=args)["body"]
        events = json.loads(body)["result"]["structuredContent"]["events"]
        self.assertEqual([e["persons"] for e in events], [12, 3])
        calls = conn.return_value.request.call_args_list[2:]
        self.assertEqual(len(calls), 2)
        for page, call in enumerate(calls, 1):
            self.assertEqual(
                json.loads(call.args[2])["params"],
                dict(
                    name="amelia-list-events",
                    arguments=dict(dates=["2024-03-30", "2024-04-01"], limit=25, page=page),
                ),
            )

    def test_empty_events(self):
        self.mock_amelia(dict(count=0, countTotal=10, events=[]))
        body = self.call(name="get_event_statistics")["body"]
        self.assertEqual(json.loads(body)["result"]["structuredContent"]["events"], [])

    def test_empty_appointments(self):
        self.mock_amelia(dict(filteredCount=0, appointments=[]))
        body = self.call()["body"]
        self.assertEqual(json.loads(body)["result"]["structuredContent"]["slots"], [])

    def test_incomplete_event_pages(self):
        for last in [
            dict(count=2, events=[event]),
            dict(count=2, events=[]),
            dict(count=3, events=[dict(event, id=2)]),
            dict(count=None, events=[]),
        ]:
            with self.subTest(last=last):
                self.mock_amelia(dict(count=2, events=[event]), last)
                body = self.call(name="get_event_statistics", args={"start": "2024-03-31"})["body"]
                self.assertTrue(json.loads(body)["result"]["isError"])
                self.assertNotIn("structuredContent", body)

    def test_pages(self):
        def page(i, day):
            return dict(
                filteredCount=2,
                appointments={day: dict(appointments=[slot(day, id=i)])},
            )

        first = "2024-03-30"
        for days, last_date, last_id in [(1, first, 2), (3, "2024-04-01", 2), (1, first, 1)]:
            with self.subTest(days=days, last_id=last_id):
                conn, sdk = self.mock_amelia(page(1, first), page(last_id, last_date))
                client = conn.return_value
                get_parameter = sdk.client.return_value.get_parameter
                result = json.loads(self.call(args=dict(start=first, days=days))["body"])["result"]
                if last_id == 1:
                    self.assertTrue(result["isError"])
                else:
                    slots = result["structuredContent"]["slots"]
                    self.assertEqual([s["start"][:10] for s in slots], [first, last_date])
                request = client.request.call_args.args
                conn.assert_called_with("wordpress.example.test", timeout=4)
                sdk.client.assert_called_with("ssm")
                get_parameter.assert_called_with(Name="/test/wordpress", WithDecryption=True)
                self.assertEqual(request[3]["Authorization"], "Basic dGVzdDp0ZXN0")
                self.assertEqual(request[3]["Mcp-Session-Id"], "session")
                requests = client.request.call_args_list[2:]
                self.assertEqual(len(requests), 2)
                for number, call in enumerate(requests, 1):
                    self.assertEqual(
                        json.loads(call.args[2])["params"],
                        dict(
                            name="amelia-list-appointments",
                            arguments=dict(dates=[first, last_date], limit=25, page=number),
                        ),
                    )

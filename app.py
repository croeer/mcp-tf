"""Stateless MCP endpoint. Only API Gateway can supply the trusted JWT context."""

import base64
import http.client
import json
import os
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

PATH = "/wp-json/mcp/amelia-mcp-server"
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
WINDOW_TOOL = {
    "annotations": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "openWorldHint": True,
    },
    "inputSchema": {
        "type": "object",
        "properties": {
            "start": {
                "type": "string",
                "format": "date",
                "description": "Erster Tag inklusive (JJJJ-MM-TT), auch in der Vergangenheit. Standard heute.",
            },
            "days": {"type": "integer", "minimum": 1, "maximum": 90, "default": 1},
        },
        "additionalProperties": False,
    },
}
SLOT_TOOL = {
    **WINDOW_TOOL,
    "name": "get_slot_occupancy",
    "description": (
        "Bestätigte Gruppen und Gäste pro vorhandenem Amelia-Termin in Europe/Berlin. "
        "Auch vergangene Termine sind abfragbar. Maximal 90 Tage pro Abfrage. "
        "Der letzte Tag darf höchstens 89 Tage in der Zukunft liegen. Keine Eventbuchungen, keine "
        "freien Plätze. Fehlende Termine bedeuten unbekannte Belegung."
    ),
}
EVENT_TOOL = {
    **WINDOW_TOOL,
    "name": "get_event_statistics",
    "description": (
        "Sichtbare, nicht abgesagte Amelia-Veranstaltungen und Workshops im Zeitraum "
        "(Europe/Berlin). Je Event einmal Name, überlappende Termine und belegte Plätze "
        "(persons, bestätigte und ausstehende Buchungen zusammen, keine Warteliste). "
        "Keine Aussage zur Anwesenheit. Auch vergangene Veranstaltungen, maximal 90 Tage "
        "pro Abfrage. Der letzte Tag darf höchstens 89 Tage in der Zukunft liegen."
    ),
}


def window(args):
    today = datetime.now(ZoneInfo("Europe/Berlin")).date()
    if not isinstance(args, dict) or args.keys() - {"start", "days"}:
        raise ValueError
    raw = args.get("start", today.isoformat())
    start = date.fromisoformat(raw)
    days = args.get("days", 1)
    if start.isoformat() != raw or type(days) != int or not 1 <= days <= 90:
        raise ValueError
    end = start + timedelta(days=days)
    if end > today + timedelta(days=90):
        raise ValueError
    return start, end


def amelia_rows(start, end, *, events):
    import boto3

    host = os.environ["WP_HOST"]
    parameter = boto3.client("ssm").get_parameter(
        Name=os.environ["WP_PARAMETER_NAME"], WithDecryption=True
    )
    secret = json.loads(parameter["Parameter"]["Value"])
    token = base64.b64encode(
        (secret["username"] + ":" + secret["password"]).encode()
    ).decode()
    headers = {
        "Authorization": "Basic " + token,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    def rpc(method, params, idx=None):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if idx is not None:
            msg["id"] = idx
        conn = http.client.HTTPSConnection(host, timeout=4)
        try:
            conn.request("POST", PATH, json.dumps(msg), headers)
            res = conn.getresponse()
            if res.status not in (200, 202, 204):
                raise RuntimeError
            if method == "initialize" and res.getheader("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = res.getheader("Mcp-Session-Id")
            if idx is None:
                return
            obj = json.loads(res.read(2000000))["result"]
            if obj.get("isError"):
                raise RuntimeError
            return obj
        finally:
            conn.close()

    init = rpc(
        "initialize",
        {
            "protocolVersion": VERSIONS[0],
            "capabilities": {},
            "clientInfo": {"name": "occupancy", "version": "1.0"},
        },
        1,
    )
    version = init["protocolVersion"]
    if version not in VERSIONS:
        raise RuntimeError
    headers["MCP-Protocol-Version"] = version
    rpc("notifications/initialized", {})
    # Amelia includes both dates, while window() returns an exclusive end.
    dates = [start.isoformat(), (end - timedelta(days=1)).isoformat()]
    seen = {}
    total = None
    for page in range(1, 11):
        data = rpc(
            "tools/call",
            {
                "name": "amelia-list-events" if events else "amelia-list-appointments",
                "arguments": {"dates": dates, "limit": 25, "page": page},
            },
            page + 1,
        )["structuredContent"]
        # For events, countTotal includes events outside the requested window.
        count = data["count" if events else "filteredCount"]
        if type(count) != int or not 0 <= count <= 250:
            raise RuntimeError
        if total is None:
            total = count
        elif total != count:
            raise RuntimeError
        if events:
            items = data["events"]
            if not isinstance(items, list):
                raise RuntimeError
        else:
            groups = data["appointments"]
            if total == 0 and groups == []:
                return []
            items = (
                item for group in groups.values() for item in group["appointments"]
            )
        before = len(seen)
        for item in items:
            key = item["id"]
            if type(key) != int or key < 1 or key in seen:
                raise RuntimeError
            seen[key] = item
        if len(seen) == total:
            return list(seen.values())
        if len(seen) <= before or len(seen) > total:
            break
    raise RuntimeError("Incomplete pagination")


def summarize(rows, start, end):
    slots = []
    for row in rows:
        dt = datetime.strptime(row["bookingStart"], "%Y-%m-%d %H:%M:%S")
        if not start <= dt.date() < end or row["status"] != "approved":
            continue
        finish = datetime.strptime(row["bookingEnd"], "%Y-%m-%d %H:%M:%S")
        counts = [b["persons"] for b in row["bookings"] if b["status"] == "approved"]
        if type(row["serviceId"]) != int or any(
            type(n) != int or n < 1 for n in counts
        ):
            raise ValueError
        slots.append(
            dict(
                start=dt.isoformat(),
                end=finish.isoformat(),
                serviceId=row["serviceId"],
                groups=len(counts),
                persons=sum(counts),
            )
        )
    return {
        "timezone": "Europe/Berlin",
        "slots": sorted(slots, key=lambda x: x["start"]),
    }


def event_time(value):
    # Amelia documents minute precision but also returns seconds.
    fmt = "%Y-%m-%d %H:%M" if len(value) == 16 else "%Y-%m-%d %H:%M:%S"
    return datetime.strptime(value, fmt)


def event_statistics(rows, start, end):
    lower = datetime.combine(start, datetime.min.time())
    upper = datetime.combine(end, datetime.min.time())
    events = []
    for row in rows:
        # Amelia may return either the raw event status or its display status.
        status = row["status"]
        if status in ("canceled", "rejected") or row.get("show") is False:
            continue
        if status not in ("approved", "pending", "open", "closed", "full", "upcoming"):
            raise ValueError
        name, persons = row["name"], row["bookedSpots"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError
        if type(persons) != int or persons < 0:
            raise ValueError
        if not isinstance(row["periods"], list) or not row["periods"]:
            raise ValueError
        periods = []
        for period in row["periods"]:
            begin = event_time(period["periodStart"])
            finish = event_time(period["periodEnd"])
            if finish <= begin:
                raise ValueError
            if begin < upper and finish > lower:
                periods.append(dict(start=begin.isoformat(), end=finish.isoformat()))
        if periods:
            # bookedSpots is for the entire event, even with multiple periods.
            periods.sort(key=lambda p: p["start"])
            events.append(dict(name=name, periods=periods, persons=persons))
    events.sort(key=lambda e: (e["periods"][0]["start"], e["name"]))
    return {"timezone": "Europe/Berlin", "events": events}


def reply(data, status=200, **headers):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Cache-Control": "no-store",
            **headers,
        },
        "body": json.dumps(data) if data is not None else "",
    }


def handler(event, context):
    origin = os.environ["ORIGIN"]
    login = os.environ["LOGIN"]
    scope = os.environ["SCOPE"]
    path = event["rawPath"]
    ctx = event["requestContext"]
    if ctx["http"]["method"] == "GET":
        if path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
        ):
            return reply(
                dict(
                    resource=origin + "/mcp",
                    authorization_servers=[origin],
                    scopes_supported=[scope],
                    bearer_methods_supported=["header"],
                )
            )
        if path == "/.well-known/oauth-authorization-server":
            return reply(
                dict(
                    issuer=origin,
                    authorization_endpoint=login + "/oauth2/authorize",
                    token_endpoint=login + "/oauth2/token",
                    response_types_supported=["code"],
                    grant_types_supported=["authorization_code", "refresh_token"],
                    code_challenge_methods_supported=["S256"],
                    token_endpoint_auth_methods_supported=[
                        "client_secret_basic",
                        "client_secret_post",
                    ],
                    scopes_supported=[scope],
                )
            )
        return reply({}, 405, Allow="POST")
    claims = ctx.get("authorizer", {}).get("jwt", {}).get("claims", {})
    if (
        path != "/mcp"
        or ctx["http"]["method"] != "POST"
        or claims.get("token_use") != "access"
        or claims.get("client_id") != os.environ["CLIENT"]
        or scope not in claims.get("scope", "").split()
        or claims.get("aud", origin + "/mcp") != origin + "/mcp"
    ):
        return reply({}, 403)
    try:
        body = event["body"]
        if len(body) > 32768:
            raise ValueError
        msg = json.loads(
            base64.b64decode(body) if event.get("isBase64Encoded") else body
        )
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("params", {}), dict)
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError, RecursionError):
        return reply({}, 400)
    method = msg.get("method")
    p = msg.get("params", {})
    if "id" not in msg:
        return reply(None, 202)
    envelope = {"jsonrpc": "2.0", "id": msg["id"]}

    def error(code, message):
        return reply({**envelope, "error": {"code": code, "message": message}})

    if method == "initialize":
        v = p.get("protocolVersion")
        result = dict(
            protocolVersion=v if v in VERSIONS else VERSIONS[0],
            capabilities={"tools": {"listChanged": False}},
            serverInfo={"name": "Kleine Auszeit", "version": "0.3.0"},
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [SLOT_TOOL, EVENT_TOOL]}
    elif method == "tools/call":
        if p.get("name") not in (SLOT_TOOL["name"], EVENT_TOOL["name"]):
            return error(-32602, "Unknown tool")
        try:
            start, end = window(p.get("arguments", {}))
        except (TypeError, ValueError, OverflowError):
            return error(
                -32602,
                "Invalid start/days. Use YYYY-MM-DD and 1 to 90 days. "
                "Past dates are allowed. The last day must be at most 89 days ahead.",
            )
        try:
            events = p["name"] == EVENT_TOOL["name"]
            rows = amelia_rows(start, end, events=events)
            summarize_rows = event_statistics if events else summarize
            data = summarize_rows(rows, start, end)
            result = {
                "structuredContent": data,
                "content": [{"type": "text", "text": json.dumps(data)}],
            }
        except Exception as exc:
            print("Occupancy unavailable", type(exc).__name__)
            result = {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": "Amelia-Abfrage fehlgeschlagen oder unvollständig.",
                    }
                ],
            }
    else:
        return error(-32601, "Method not found")
    return reply({**envelope, "result": result})

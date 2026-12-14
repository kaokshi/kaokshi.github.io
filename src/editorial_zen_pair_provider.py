"""Fresh, read-only RouterAI evidence for the private pair. No inference."""
import http.client
import json
import re
import time
from decimal import Decimal
from .editorial_zen_pair_funding import _check, _record, verified_observation
from .editorial_routerai_receipts import decode_evidence


def _result(raw, ident):
    # Keep the original result bytes. Converting money through float on a
    # round-trip would invalidate the independent agreement check.
    row = decode_evidence(raw, parse_float=Decimal)
    _check(type(row) is dict and row.get("jsonrpc") == "2.0" and "error" not in row
           and type(row.get("id")) is int and row["id"] == ident and type(row.get("result")) is dict)
    text = raw.decode("utf-8").strip()[1:]
    decoder = json.JSONDecoder(parse_float=Decimal)
    for _ in row:
        text = text.lstrip()
        key, end = decoder.raw_decode(text)
        text = text[end:].lstrip()[1:].lstrip()
        value, end = decoder.raw_decode(text)
        if key == "result":
            _check(value == row["result"])
            return text[:end].encode()
        text = text[end:].lstrip()[1:]
    _check(False)


def _request(token, path, *, rpc=None, session=None, version=None):
    _check(re.fullmatch(r"[!-~]{8,512}", token) and not token.startswith("rmcp_"))
    _check(path in ("key", "credits") if rpc is None else path == "mcp")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json", "Cache-Control": "no-store"}
    if rpc:
        headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": version})
        if session:
            headers["Mcp-Session-Id"] = session
    conn = http.client.HTTPSConnection("routerai.ru", timeout=12)
    try:
        conn.request("POST" if rpc else "GET", "/api/v1/" + path,
                     body=json.dumps(rpc) if rpc else None, headers=headers)
        resp = conn.getresponse()
        sid = resp.getheader("Mcp-Session-Id") or session
        if sid:
            _check(session in (None, sid) and re.fullmatch(r"[!-~]{1,180}", sid))
        if rpc and "id" not in rpc:
            _check(resp.status in (200, 202, 204))
            return b"", sid
        _check(resp.status == 200)
        mime = resp.getheader("Content-Type", "").split(";")[0].strip().lower()
        remaining = 1048576 if rpc else 65536
        if rpc and mime == "text/event-stream":
            for _ in range(64):
                line = resp.readline(remaining + 1)
                remaining -= len(line)
                _check(line and remaining >= 0)
                if line.startswith(b"data:"):
                    return _result(line[5:], rpc["id"]), sid
            _check(False)
        _check(mime == "application/json")
        raw = resp.read(remaining + 1)
        _check(len(raw) <= remaining)
        return (_result(raw, rpc["id"]) if rpc else raw), sid
    finally:
        conn.close()


def balance_record(token):
    version, session = "2025-03-26", None

    def rpc(method, args, ident=None):
        nonlocal session
        payload = {"jsonrpc": "2.0", "method": method, "params": args}
        if ident is not None:
            payload["id"] = ident
        raw, session = _request(token, "mcp", rpc=payload, version=version, session=session)
        return raw

    start = _record(rpc("initialize", {"protocolVersion": version, "capabilities": {},
                        "clientInfo": {"name": "editorial-read-only", "version": "1"}}, 1))
    version = start["protocolVersion"]
    _check(version in ("2025-03-26", "2025-06-18", "2025-11-25"))
    rpc("notifications/initialized", {})
    catalog = decode_evidence(rpc("tools/list", {}, 2), parse_float=Decimal)
    tools = [t for t in catalog["tools"] if t.get("name") == "get_balance"]
    _check(len(tools) == 1 and not tools[0].get("inputSchema", {}).get("required")
           and tools[0].get("annotations", {}).get("readOnlyHint", True) is True)
    schema = tools[0]["outputSchema"]
    descriptions = []

    def walk(node, depth=0):
        _check(depth <= 32)
        if type(node) is dict:
            if "usage_rub" in node.get("properties", {}):
                descriptions.append(node["properties"]["usage_rub"]["description"].lower())
            for child in node.values():
                walk(child, depth + 1)
        elif type(node) is list:
            for child in node:
                walk(child, depth + 1)

    walk(schema)
    _check(descriptions and all(re.search(r"lifetime|all.time|total|за вс[её] время|суммар|всего", d)
           and not re.search(r"daily|today|per.day|сегодн|сутк|день|дневн|period|период", d) for d in descriptions))
    return rpc("tools/call", {"name": "get_balance", "arguments": {}}, 3)


def observe(token, **context):
    started = time.time_ns() // 1000000
    key, _ = _request(token, "key")
    credits, _ = _request(token, "credits")
    result = balance_record(token)
    return verified_observation(key, credits, result, observed_ms=started, **context)

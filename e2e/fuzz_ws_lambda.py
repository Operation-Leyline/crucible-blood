"""WebSocket and Lambda event generators for `e2e/fuzz.py`."""

import base64
import json
import struct

import lambda_events
import wire

from fuzz_base import BAD_UTF8_SEQS, Case, JSON_CT, ODD_NUMBERS, mutate_bytes
from fuzz_json import nested_json

# ---- Area 9: websocket ---------------------------------------------------------------------

def raw_ws_frame(opcode, data=b"", fin=True, rsv=0, mask=b"\x01\x02\x03\x04", len_mode="min", fake_len=None):
    """Builds a WebSocket frame with controllable FIN, RSV bits, masking, and length encoding."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    first = (0x80 if fin else 0) | ((rsv & 0x7) << 4) | (opcode & 0xF)
    marked = 0x80 if mask is not None else 0
    length = len(data) if fake_len is None else fake_len
    if len_mode == "min" and length < 126:
        head = struct.pack("!BB", first, marked | length)
    elif len_mode == "16" or (len_mode == "min" and length < 65536):
        head = struct.pack("!BBH", first, marked | 126, length & 0xFFFF)
    else:
        head = struct.pack("!BBQ", first, marked | 127, length & 0xFFFFFFFFFFFFFFFF)
    if mask is None:
        return head + data
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return head + mask + masked


def gen_websocket(rng, index, ctx):
    service = "runner"
    socket_path = "/runner/socket"
    known = {"authorization": "Bearer runner-token"}
    closing = wire.frame(8, struct.pack("!H", 1000))
    tags = []

    sub = rng.randrange(12)
    if sub == 0:
        # Handshake mutations
        choice = rng.randrange(8)
        if choice == 0:
            raw = wire.handshake(socket_path, sec_websocket_version=rng.choice(("8", "12", "13", "14", "13, 13", "", None)), **known)
        elif choice == 1:
            key = rng.choice(("short", "", "A" * 24, base64.b64encode(b"15 bytes only!!").decode(), base64.b64encode(b"17 bytes too long").decode(), "not!base64!at!all!!!!!!!", None))
            raw = wire.handshake(socket_path, sec_websocket_key=key, **known)
            if key not in (None,):
                tags.append("ws_broken_key")
        elif choice == 2:
            raw = wire.handshake(socket_path, connection=rng.choice(("keep-alive", "keep-alive, Upgrade", "close", "", None)), **known)
        elif choice == 3:
            up = rng.choice(("h2c", "WEBSOCKET", "http/1.1, websocket", "", None))
            raw = wire.handshake(socket_path, upgrade=up, **known)
            if up == "":
                tags.append("ws_empty_upgrade")
                return Case("websocket", service, index, raw, tags=tags, note="ws_hs_3")
        elif choice == 4:
            raw = wire.handshake(socket_path, sec_websocket_protocol=rng.choice(("chat", "a, b", "", "bad proto")), **known)
            return Case("websocket", service, index, raw, frames=(closing,), tags=tags, note="ws_hs_proto")
        elif choice == 5:
            raw = wire.handshake(socket_path, authorization=rng.choice(("Bearer nope", "Bearer stranger-token", "Bearer banned-token", "Basic abc", "", None)))
        elif choice == 6:
            raw = wire.request(rng.choice(("POST", "PUT", "DELETE", "HEAD")), socket_path, known)
            if raw.startswith(b"HEAD"):
                tags.append("head")
        else:
            raw = wire.handshake(rng.choice(("/runner/socket/", "/nowhere", "/runner/socket?x=1")), **known)
        return Case("websocket", service, index, raw, tags=tags, note=f"ws_hs_{choice}")

    hs = wire.handshake(socket_path, **known)

    if sub == 1:
        # Fragmented text frames (valid, empty fragments, split UTF-8, interleaved ping/pong)
        msg = rng.choice((
            '{"keepalive":"parts"}',
            '{"hello":{"name":"caf\u00e9"}}',
            '{"hello":{"name":"\U0001f600"}}',
        )).encode("utf-8")
        # Split into 2..6 pieces, possibly splitting multi-byte UTF-8 across frames
        n = rng.randint(2, min(6, len(msg)))
        cuts = sorted(rng.sample(range(1, len(msg)), n - 1))
        parts = [msg[a:b] for a, b in zip([0, *cuts], [*cuts, len(msg)])]
        frames = [raw_ws_frame(1, parts[0], fin=False)]
        for p in parts[1:-1]:
            if rng.randrange(3) == 0:
                frames.append(raw_ws_frame(rng.choice((9, 10)), b"p", fin=True))
            frames.append(raw_ws_frame(0, p, fin=False))
        frames.append(raw_ws_frame(0, parts[-1], fin=True))
        frames.append(closing)
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note="ws_frag")

    if sub == 2:
        # Wrong frame order (orphan continuation, text mid-fragment, binary mid-fragment)
        choice = rng.randrange(4)
        if choice == 0:
            frames = (raw_ws_frame(0, b"orphan", fin=True),)
        elif choice == 1:
            frames = (raw_ws_frame(1, b'{"keepalive":', fin=False), raw_ws_frame(1, b'"x"}', fin=True))
        elif choice == 2:
            frames = (raw_ws_frame(1, b'{"keepalive":', fin=False), raw_ws_frame(2, b"\x00\x01", fin=True))
        else:
            frames = (closing, raw_ws_frame(1, b'{"keepalive":"after"}', fin=True))
            tags.append("ws_too_large")
        tags.append("ws_proto")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note=f"ws_order_{choice}")

    if sub == 3:
        # Unmasked frames (client -> server must be masked per RFC 6455)
        opcode = rng.choice((0, 1, 2, 8, 9, 10))
        payload = struct.pack("!H", 1000) if opcode == 8 else b'{"keepalive":"x"}'
        frames = (raw_ws_frame(opcode, payload, fin=True, mask=None),)
        tags.append("ws_proto")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note=f"ws_unmasked_{opcode}")

    if sub == 4:
        # Oversized single frame, multi-fragment sum > 65536, or bogus 64-bit length header
        choice = rng.randrange(3)
        if choice == 0:
            size = rng.choice((65536, 65537, 70000))
            frames = (raw_ws_frame(1, b'{"keepalive":"' + b"x" * size + b'"}', fin=True),)
            tags.append("ws_too_large")
        elif choice == 1:
            frames = (
                raw_ws_frame(1, b'{"keepalive":"' + b"a" * 33000, fin=False),
                raw_ws_frame(0, b"b" * 33000 + b'"}', fin=True),
            )
            tags.append("ws_too_large")
        else:
            # Declared 64-bit length with MSB=1 or huge value (send no payload, half-close)
            fake = rng.choice((0x8000000000000000, 0x7FFFFFFFFFFFFFFF, 0xFFFFFFFFFFFFFFFF, 100_000_000))
            frames = (raw_ws_frame(1, b"", fin=True, len_mode="64", fake_len=fake),)
            tags.append("ws_proto")
            tags.append("ws_too_large")
            return Case("websocket", service, index, hs, frames=frames, half_close=True, tags=tags, note="ws_fake_len")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note=f"ws_oversize_{choice}")

    if sub == 5:
        # Control frame violations: fin=0 or payload > 125 bytes
        op = rng.choice((8, 9, 10))
        if rng.randrange(2) == 0:
            payload = struct.pack("!H", 1000) if op == 8 else b"hi"
            frames = (raw_ws_frame(op, payload, fin=False),)
        else:
            payload = (struct.pack("!H", 1000) if op == 8 else b"") + b"x" * 126
            frames = (raw_ws_frame(op, payload, fin=True),)
        tags.append("ws_proto")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note=f"ws_ctrl_{op}")

    if sub == 6:
        # RSV bits set or reserved opcodes
        if rng.randrange(2) == 0:
            rsv = rng.choice((1, 2, 4, 7))
            frames = (raw_ws_frame(1, b'{"keepalive":"x"}', fin=True, rsv=rsv),)
        else:
            op = rng.choice((3, 4, 5, 6, 7, 11, 12, 13, 14, 15))
            frames = (raw_ws_frame(op, b"x", fin=True),)
        tags.append("ws_proto")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note="ws_rsv_or_opcode")

    if sub == 7:
        # Close frame edge cases: empty, 1-byte, invalid codes, valid codes, UTF-8 reason
        choice = rng.randrange(5)
        if choice == 0:
            payload = b""
        elif choice == 1:
            payload = b"\x03"
            tags.append("ws_proto")
        elif choice == 2:
            code = rng.choice((0, 999, 1004, 1005, 1006, 1015, 2999, 5000, 65535))
            payload = struct.pack("!H", code)
            tags.append("ws_proto")
        elif choice == 3:
            code = rng.choice((1000, 1001, 3000, 4000, 4999))
            payload = struct.pack("!H", code) + b"bye"
            tags.append("ws_close_reason")
        else:
            payload = struct.pack("!H", 1000) + rng.choice(BAD_UTF8_SEQS)
            tags.append("ws_proto")
        frames = (raw_ws_frame(8, payload, fin=True),)
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note=f"ws_close_{choice}")

    if sub == 8:
        # Non-minimal length encoding (RFC 6455 §5.2 requires 1002 close)
        mode = rng.choice(("16", "64"))
        frames = (raw_ws_frame(1, b'{"keepalive":"x"}', fin=True, len_mode=mode), closing)
        tags.append("ws_nonmin_len")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note=f"ws_nonmin_{mode}")

    if sub == 9:
        # Invalid UTF-8 in text frame (single -> 1002; fragmented -> RFC 6455 §7.4.1 1007)
        bad = rng.choice(BAD_UTF8_SEQS)
        if rng.randrange(2) == 0:
            frames = (raw_ws_frame(1, b'{"keepalive":"' + bad + b'"}', fin=True),)
            tags.append("ws_proto")
            return Case("websocket", service, index, hs, frames=frames, tags=tags, note="ws_bad_utf8")
        frames = (raw_ws_frame(1, b'{"keepalive":"', fin=False), raw_ws_frame(0, bad + b'"}', fin=True))
        tags.append("ws_bad_utf8_frag")
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note="ws_bad_utf8_frag")

    if sub == 10:
        # Binary frame
        frames = (raw_ws_frame(2, rng.choice((b"", b"\x00\x01", b'{"keepalive":"x"}')), fin=True),)
        return Case("websocket", service, index, hs, frames=frames, tags=tags, note="ws_binary")

    # Valid text frame with fuzzed JSON payload
    payload, valid_msg = rng.choice((
        (b'{"hello":{"name":"ok"}}', True),
        (b'{"hello":{"name":""}}', False),
        (b'{"hello":{"name":"' + b"x" * 300 + b'"}}', False),
        (b'{"hello":{"name":"\\uD800"}}', False),
        (b'{"keepalive":"a","keepalive":"b"}', False),
        (b'{"keepalive":' + nested_json(rng.choice((64, 128, 140)), 0).encode() + b"}", False),
        (b"{}", False),
        (b"[]", False),
        (b"not json", False),
        (b'{"keepalive":' + rng.choice(ODD_NUMBERS).encode() + b"}", False),
    ))
    frames = (raw_ws_frame(1, payload, fin=True), closing) if valid_msg else (raw_ws_frame(1, payload, fin=True),)
    return Case("websocket", service, index, hs, frames=frames, tags=tags, note="ws_json")


# ---- Area 10: lambda -----------------------------------------------------------------------

def gen_lambda(rng, index, ctx):
    suite = rng.choice(("lambda weather", "lambda mcp", "lambda runner", "lambda streaming"))
    tags = []
    mut = rng.randrange(11)

    if mut == 0:
        # Mutated V2 HTTP API / Function URL event
        base = lambda_events.function_url if rng.randrange(2) else lambda_events.v2
        path = rng.choice(("/ping", "/cities", "/cities/c-00000001", "/nowhere", "/mcp", "/cities/%2F", "/cities/%ff"))
        method = rng.choice(("GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", ""))
        query = rng.choice(("", "maxResults=1", "maxResults=0", "tag=a+b&tag=%26", "at=2026-01-02T03:04:05Z", "x=%FF"))
        hdrs = rng.choice((
            {},
            {"host": "api.example.com"},
            {"host": "bad host"},
            {"content-type": JSON_CT, "x-request-id": "req-1"},
            {"content-type": JSON_CT, "Content-Type": "text/plain"},
            {f"x-k-{i}": "v" for i in range(rng.choice((5, 40)))},
        ))
        ev_body = rng.choice((None, "", "{}", "{bad"))
        if method == "HEAD" and ev_body == "{bad":
            tags.append("head_bad_json")
        ev = base(method=method, path=path, query=query, headers=hdrs, body=ev_body)
        if rng.randrange(3) == 0:
            ev["cookies"] = rng.choice(([], ["a=1", "b=2"], ["=bad"]))
        raw = json.dumps(ev).encode()
    elif mut == 1:
        # Mutated REST API (V1) event (use >40-char city name so POST /cities rejects cleanly without growing store)
        ev = lambda_events.rest(
            method=rng.choice(("GET", "POST", "DELETE")),
            path=rng.choice(("/ping", "/cities", "/nowhere", "/cities/nope")),
            headers=rng.choice(({}, {"host": "api.example.com"}, {"content-type": JSON_CT})),
            query=rng.choice((None, {}, {"maxResults": "1"}, {"maxResults": "0"}, {"at": "yesterday"})),
            body=rng.choice((None, "", "{}", '{"name":"' + "x" * 60 + '"}')),
        )
        if rng.randrange(3) == 0:
            ev["multiValueHeaders"] = {"x-multi": ["a", "b"]}
            ev["multiValueQueryStringParameters"] = {"tag": ["a", "b"]}
        raw = json.dumps(ev).encode()
    elif mut == 2:
        # Mutated ALB event
        ev = lambda_events.alb(
            method=rng.choice(("GET", "POST", "HEAD")),
            path=rng.choice(("/ping", "/cities", "/nowhere")),
            headers=rng.choice(({}, {"host": "api.example.com"})),
            query=rng.choice(({}, {"maxResults": "1"}, {"tag": "coastal"})),
            body=rng.choice((None, "", "{}")),
        )
        raw = json.dumps(ev).encode()
    elif mut == 3:
        # Base64-encoded body edge cases
        b64 = rng.choice((
            base64.b64encode(b'{"cityId":"nope"}').decode(),
            base64.b64encode(b"{}").decode().rstrip("="),
            "not!valid!base64",
            "  " + base64.b64encode(b"{}").decode() + "\n",
            "",
            "A",
            "AAAA=",
        ))
        ev = lambda_events.v2("POST", "/service/Weather/operation/GetCity", headers={"content-type": JSON_CT}, body=b64, encoded=True)
        raw = json.dumps(ev).encode()
    elif mut == 4:
        # Deeply nested JSON inside Lambda event (direct invoke raw `input` & top-level containers)
        suite = rng.choice(("lambda weather", "lambda mcp", "lambda streaming"))
        depth = rng.choice((64, 125, 126, 127, 128, 129, 130, 160, 220))
        nest = nested_json(depth, rng.randrange(3))
        if rng.randrange(2) == 0:
            raw = ('{"operation":"GetCity","input":' + nest + "}").encode()
            if suite == "lambda streaming":
                tags.append("lambda_streaming_invoke")
            elif depth >= 127:
                tags.append("lambda_deep_invoke")
        else:
            raw = nest.encode()
            tags.append("lambda_unknown")
    elif mut == 5:
        # Direct invocation events (only on suites where both servers enable InvokeProtocol)
        suite = rng.choice(("lambda weather", "lambda mcp", "lambda streaming"))
        op = rng.choice(("GetCity", "Ping", "UnknownOp", "", 123, None))
        inp = rng.choice(({}, {"cityId": "nope"}, {"cityId": 5}, [], "str", None))
        raw = json.dumps({"operation": op, "input": inp}).encode()
        if suite == "lambda streaming":
            tags.append("lambda_streaming_invoke")
        if not isinstance(op, str):
            tags.append("lambda_unknown")
    elif mut == 6:
        # WebSocket API Gateway Lambda events (primarily for lambda runner)
        suite = "lambda runner"
        route = rng.choice(("$connect", "$default", "$disconnect", "unknown"))
        ev = {
            "requestContext": {
                "routeKey": route,
                "eventType": {"$connect": "CONNECT", "$disconnect": "DISCONNECT"}.get(route, "MESSAGE"),
                "connectionId": rng.choice(("conn-1", "", "c" * 200)),
                "domainName": "ws.example.com",
                "stage": "prod",
                "requestId": "event-request",
            },
            "headers": {"authorization": rng.choice(("Bearer runner-token", "Bearer nope", ""))},
            "body": rng.choice(('{"keepalive":"hi"}', '{"hello":{"name":""}}', "{bad", "", None)),
            "isBase64Encoded": False,
        }
        raw = json.dumps(ev).encode()
    elif mut == 7:
        # Malformed / truncated / non-object JSON events
        raw = rng.choice((
            b"",
            b"{",
            b"[]",
            b"null",
            b"true",
            b"42",
            b'"hello"',
            b'{"unknown":1}',
            b'{"version":"9.9"}',
            b'{"version":"2.0"}',
            b'{"version":"2.0","rawPath":"\xff"}',
        ))
        tags.append("lambda_unknown")
    elif mut == 8:
        # Duplicate keys in Lambda envelope
        suite = rng.choice(("lambda weather", "lambda mcp", "lambda streaming"))
        raw = rng.choice((
            b'{"operation":"Ping","operation":"GetCity","input":{}}',
            b'{"version":"2.0","version":"1.0","rawPath":"/ping","requestContext":{"http":{"method":"GET","path":"/ping"}}}',
        ))
        tags.append("lambda_unknown")
        if suite == "lambda streaming":
            tags.append("lambda_streaming_invoke")
    elif mut == 9:
        # MCP over Lambda V2
        suite = "lambda mcp"
        mcp_tok = ctx["auth_pool"][3][1] if "auth_pool" in ctx else "malformed"
        auth_val = rng.choice((f"Bearer {mcp_tok}", f"Bearer {mcp_tok}", "Bearer malformed", ""))
        body = rng.choice((
            '{"jsonrpc":"2.0","id":1,"method":"ping"}',
            '{"jsonrpc":"2.0","id":-0,"method":"ping"}',
            '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
            '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"Ping","arguments":{}}}',
            "{bad",
        ))
        hdrs = {"content-type": JSON_CT, "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"}
        if auth_val:
            hdrs["authorization"] = auth_val
        ev = lambda_events.v2("POST", "/mcp", headers=hdrs, body=body)
        raw = json.dumps(ev).encode()
    else:
        # Random byte edit on a valid V2 event
        base_ev = json.dumps(lambda_events.v2("GET", "/ping")).encode()
        raw = mutate_bytes(rng, base_ev, max_edits=2)
        tags.append("lambda_unknown")

    return Case("lambda", suite, index, lambda_event=raw, tags=tags, note=f"mut={mut}")

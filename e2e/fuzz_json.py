"""JSON body and number/time generators for `e2e/fuzz.py`."""

import json
import urllib.parse

from fuzz_base import (
    BAD_UTF8_SEQS,
    Case,
    EPOCH_TIMESTAMPS,
    JSON_CT,
    ODD_NUMBERS,
    SCHEMA_NUMBERS,
    SURROGATE_ESCAPES,
    TIMESTAMPS,
    build_raw,
    mutate_bytes,
    mutate_str,
)

# ---- Area 4: json_body ---------------------------------------------------------------------

def nested_json(depth, kind):
    if kind == 0:
        return "[" * depth + "0" + "]" * depth
    if kind == 1:
        return '{"a":' * depth + "{}" + "}" * depth
    return '[{"a":' * (depth // 2) + "null" + "}]" * (depth // 2)


def gen_json_body(rng, index, ctx):
    pick = rng.randrange(5)
    if pick == 0:
        service, method, target = "observability", "POST", "/echo?mode=echo&flag"
        valid = '{"profile":{"name":"public","password":"secret"},"scores":{"a":1},"choice":{"profile":{"name":"c","password":"p"}}}'
    elif pick == 1:
        service, method, target = "sparse", "POST", "/run"
        valid = '{"params":{"limit":10,"after":null},"dense":[1,2]}'
    elif pick == 2:
        service, method, target = "clearable-payloads", "PUT", rng.choice(("/document", "/structure", "/union"))
        valid = {"/document": '{"any":"value"}', "/structure": '{"name":"value"}', "/union": '{"text":"value"}'}[target]
    elif pick == 3:
        service, method, target = "mcp-custom", "POST", "/mcp"
        valid = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"describe","arguments":{"labels":{"a":1},"graph":{"k":[1,2]}}}}'
    else:
        service, method, target = "weather", "POST", rng.choice(("/service/Weather/operation/GetCity", "/mcp"))
        if target == "/mcp":
            valid = '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
        else:
            valid = '{"cityId":"nope"}'

    headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT)]
    if target == "/mcp":
        headers += [("accept", "application/json, text/event-stream"), ("mcp-protocol-version", "2025-06-18")]

    tags = []
    mut = rng.randrange(11)
    if mut == 0:
        # Deep nesting around MAX_DEPTH=128 (in document slots where both sides parse JSON Value)
        depth = rng.choice((1, 32, 64, 125, 126, 127, 128, 129, 130, 150, 200, 300))
        nest = nested_json(depth, rng.randrange(3))
        if service == "observability":
            # Place deep nesting in a document slot on sparse so both sides parse JSON Value
            service, method, target = "sparse", "POST", "/run"
            headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT)]
            body = ('{"params":{"k":' + nest + '},"dense":[]}').encode()
        elif service == "sparse":
            body = ('{"params":{"k":' + nest + '},"dense":[]}').encode()
        elif service == "mcp-custom":
            body = ('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"describe","arguments":{"graph":' + nest + "}}}").encode()
        elif target == "/document":
            body = nest.encode()
        else:
            body = ('{"cityId":' + nest + "}").encode()
            if depth >= 125 and target != "/mcp":
                tags.append("deep_non_doc")
    elif mut == 1:
        # Huge and odd numbers in typed integer, float, document, and JSON-RPC id slots
        num = rng.choice(ODD_NUMBERS)
        if service == "observability":
            body = rng.choice((
                f'{{"scores":{{"a":{num}}}}}',
                f'{{"profile":{{"name":{num},"password":"p"}}}}',
                f'{{"whole":{{"v":{num}}}}}',
            )).encode()
        elif service == "sparse":
            body = f'{{"params":{{"limit":{num}}},"dense":[{num}]}}'.encode()
        elif service == "mcp-custom":
            snum = rng.choice(SCHEMA_NUMBERS)
            body = rng.choice((
                f'{{"jsonrpc":"2.0","id":{num},"method":"ping"}}',
                f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"describe","arguments":{{"labels":{{"a":{snum}}}}}}}}}',
            )).encode()
        elif target == "/mcp":
            body = f'{{"jsonrpc":"2.0","id":{num},"method":"ping"}}'.encode()
        else:
            body = f'{{"cityId":{num}}}'.encode()
    elif mut == 2:
        # Bad UTF-8 bytes inside JSON strings and keys
        bad = rng.choice(BAD_UTF8_SEQS)
        if service == "observability":
            body = b'{"profile":{"name":"a' + bad + b'b","password":"p"}}'
        elif service == "sparse":
            body = b'{"params":{"' + bad + b'":1},"dense":[]}'
        elif target == "/mcp":
            body = b'{"jsonrpc":"2.0","id":"a' + bad + b'","method":"ping"}'
        elif target == "/structure":
            body = b'{"name":"' + bad + b'"}'
        elif target == "/union":
            body = b'{"text":"' + bad + b'"}'
        else:
            body = b'{"cityId":"' + bad + b'"}'
    elif mut == 3:
        # Surrogate escapes (lone, paired, reversed, escaped) inside known fields
        esc = rng.choice(SURROGATE_ESCAPES)
        if service == "observability":
            body = f'{{"profile":{{"name":"{esc}","password":"p"}}}}'.encode()
        elif service == "sparse":
            body = f'{{"params":{{"{esc}":1}},"dense":[]}}'.encode()
        elif target == "/mcp":
            body = f'{{"jsonrpc":"2.0","id":"{esc}","method":"ping"}}'.encode()
        elif target == "/structure":
            body = f'{{"name":"{esc}"}}'.encode()
        elif target == "/union":
            body = f'{{"text":"{esc}"}}'.encode()
        else:
            body = f'{{"cityId":"{esc}"}}'.encode()
    elif mut == 4:
        # Duplicate keys (top-level, nested, union, map, bad-first, valid-first)
        if service == "observability":
            body = rng.choice((
                '{"profile":{"name":"a","name":"b","password":"p"}}',
                '{"profile":{"name":5,"name":"b","password":"p"}}',
                '{"profile":{"name":"a","name":5,"password":"p"}}',
                '{"scores":{"a":1,"a":2}}',
                '{"scores":{"a":"bad","a":2}}',
                '{"choice":{"secret":"a","secret":"b"}}',
                '{"profile":{"name":"a","password":"p"},"profile":{"name":"b","password":"q"}}',
            )).encode()
            if body == b'{"profile":{"name":5,"name":"b","password":"p"}}':
                tags.append("dup_key_bad_first")
        elif service == "sparse":
            body = rng.choice((
                '{"params":{"a":1,"a":2},"dense":[]}',
                '{"params":{},"params":{"a":1},"dense":[]}',
                '{"params":{},"dense":[1],"dense":[2]}',
            )).encode()
        elif target == "/union":
            body = b'{"text":"a","text":"b"}'
        elif target == "/mcp":
            body = rng.choice((
                b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}',
                b'{"jsonrpc":"2.0","id":1,"method":"ping","method":"tools/list"}',
            ))
        else:
            body = rng.choice((
                b'{"cityId":"a","cityId":"b"}',
                b'{"cityId":5,"cityId":"nope"}',
                b'{"cityId":"nope","cityId":5}',
            ))
            if body == b'{"cityId":5,"cityId":"nope"}':
                tags.append("dup_key_bad_first")
    elif mut == 5:
        # Cut short / truncated JSON
        raw_v = valid.encode()
        cut = rng.randrange(0, max(1, len(raw_v)))
        body = raw_v[:cut]
    elif mut == 6:
        # BOM, trailing bytes, whitespace variants, non-object roots
        body = rng.choice((
            b"\xef\xbb\xbf" + valid.encode(),
            valid.encode() + b" trailing",
            valid.encode() + valid.encode(),
            b"",
            b"   \t\r\n  ",
            b"\x0b{}",
            b"\x0c{}",
            b"null",
            b"true",
            b"false",
            b"[]",
            b'"hello"',
            b"42",
        ))
    elif mut == 7:
        # Nested unknown fields and special key names
        key = rng.choice(("bogus", "", "__proto__", "constructor", "a/b", "a~0b", "x" * 200))
        if service == "observability":
            body = json.dumps({"profile": {"name": "a", "password": "p", key: 1}}).encode()
        elif service == "clearable-payloads" and target == "/structure":
            body = json.dumps({"name": "a", key: 1}).encode()
        elif service == "mcp-custom":
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "describe", "arguments": {key: 1}}}).encode()
        else:
            body = json.dumps({"cityId": "nope", key: 1}).encode()
    elif mut == 8:
        # Raw control characters inside strings
        ctrl = bytes([rng.choice((0, 1, 7, 8, 9, 10, 12, 13, 27, 31))])
        body = b'{"cityId":"a' + ctrl + b'b"}' if service == "weather" else b'{"params":{"k":"a' + ctrl + b'b"},"dense":[]}'
        if service not in ("weather", "sparse"):
            service, method, target = "weather", "POST", "/service/Weather/operation/GetCity"
            headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT)]
    elif mut == 9:
        # Weather coordinates & union mutations (using >40-char invalid city name so no store growth)
        service, method, target = "weather", "POST", "/cities"
        headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT)]
        num = rng.choice(ODD_NUMBERS)
        bad_name = "x" * 60
        body = rng.choice((
            f'{{"name":"{bad_name}","location":{{"coordinates":{{"latitude":{num},"longitude":1}}}}}}',
            f'{{"name":"{bad_name}","location":{{"coordinates":{{"latitude":1,"longitude":{num}}}}}}}',
            f'{{"name":"{bad_name}","location":{{"coordinates":{{"latitude":1,"longitude":2,"extra":3}}}}}}',
            f'{{"name":"{bad_name}","location":{{"coordinates":{{"latitude":1,"longitude":2}},"coordinates":{{"latitude":3,"longitude":4}}}}}}',
            '{"name":"' + "\u00e9" * rng.choice((39, 40, 41)) + '","location":{"unknown":1}}',
        )).encode()
    else:
        # Random byte edit on valid JSON
        body = mutate_bytes(rng, valid.encode(), max_edits=2)
        if service == "observability":
            try:
                json.loads(body)
            except Exception:
                tags.append("invalid_json_stream_type")

    headers.append(("content-length", str(len(body))))
    raw = build_raw(method, target, headers, body)
    return Case("json_body", service, index, raw, tags=tags, note=f"mut={mut}")


# ---- Area 5: numbers_time ------------------------------------------------------------------

def gen_numbers_time(rng, index, ctx):
    has_extended = ctx.get("has_extended", False)
    pick = rng.randrange(4 if has_extended else 2)
    if pick == 0:
        # Weather RFC3339 timestamp query & integer header
        service = "weather"
        if rng.randrange(2) == 0:
            ts = rng.choice(TIMESTAMPS)
            if rng.randrange(4) == 0:
                ts = mutate_str(rng, ts)
            q = urllib.parse.quote(ts, safe=":-TZ")
            raw = build_raw("GET", f"/cities/c-00000001?at={q}", [("host", "service.example"), ("connection", "close")])
        else:
            rev = rng.choice(ODD_NUMBERS)
            body = b'{"name":"' + b"x" * 60 + b'"}'
            raw = build_raw(
                "POST",
                "/cities",
                [
                    ("host", "service.example"),
                    ("connection", "close"),
                    ("content-type", JSON_CT),
                    ("content-length", str(len(body))),
                    ("x-expected-revision", rev),
                ],
                body,
            )
        return Case("numbers_time", service, index, raw, note=f"pick={pick}")

    if pick == 1:
        # MCP custom tool JSON Schema integer/number validation
        service = "mcp-custom"
        num = rng.choice(SCHEMA_NUMBERS)
        body = f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"describe","arguments":{{"labels":{{"a":{num}}}}}}}}}'.encode()
        raw = build_raw(
            "POST",
            "/mcp",
            [
                ("host", "service.example"),
                ("connection", "close"),
                ("content-type", JSON_CT),
                ("accept", "application/json, text/event-stream"),
                ("mcp-protocol-version", "2025-06-18"),
                ("content-length", str(len(body))),
            ],
            body,
        )
        return Case("numbers_time", service, index, raw, note=f"pick={pick}")

    # `extended` service: bigDecimal header (@range), bigInteger (@range), unique bigDecimal list, epoch-seconds timestamps
    service = "extended"
    dec_candidates = (
        "12345678901234567890",
        "12345678901234567890.0",
        "12345678901234567890.00000000000000000001",
        "12345678901234567890.5",
        "12345678901234567891",
        "12345678901234567891.00000000000000000000",
        "12345678901234567891.00000000000000000001",
        "12345678901234567889.99999999999999999999",
        "1.23456789012345678905e19",
        "12345678901234567890." + "0" * 2000,
        "12345678901234567890." + "0" * 2000 + "1",
        *ODD_NUMBERS,
    )
    bigint_candidates = (
        "0", "-0", "-1", "1", "100e-2", "100e-3", "0.00001e5", "1.0000", "1.0001",
        "0e99999999", "123456789012345678901234567890", "123456789012345678901234567891",
        "1e100", "1e9999", "1e10000", "1e10001", "1e1000000000", "1e-1000000000",
        "9" * 10000, "9" * 10001, *ODD_NUMBERS[:20],
    )
    sub = rng.randrange(4)
    tags = []
    hdr_dec = "12345678901234567890.5"
    if sub == 0:
        hdr_dec = rng.choice(dec_candidates)
        if hdr_dec in ("1e100001", "1e-100001"):
            tags.append("bigdec_scale_over_100k_header")
        body = b"{}"
    elif sub == 1:
        bi = rng.choice(bigint_candidates)
        body = f'{{"integer":{bi}}}'.encode()
    elif sub == 2:
        # unique bigDecimal list
        pairs = (
            ("1", "1.0"),
            ("0", "-0.0"),
            ("10000000000000000", "1e16"),
            ("1e-6", "0.000001"),
            ("1e-7", "0.0000001"),
            ("1." + "0" * 4000, "1"),
            ("1." + "0" * 4000 + "1", "1"),
            (rng.choice(ODD_NUMBERS), rng.choice(ODD_NUMBERS)),
        )
        a, b = rng.choice(pairs)
        if a in ("1e100001", "1e-100001") or b in ("1e100001", "1e-100001"):
            tags.append("bigdec_scale_over_100k_list")
        body = f'{{"choice":{{"numbers":[{a},{b}]}}}}'.encode()
    else:
        # epoch-seconds timestamps in sparse list inside map
        t1 = rng.choice(EPOCH_TIMESTAMPS)
        t2 = rng.choice(EPOCH_TIMESTAMPS)
        body = f'{{"choice":{{"dates":{{"k":[null,{t1},{t2}]}}}}}}'.encode()

    raw = build_raw(
        "POST",
        "/types",
        [
            ("host", "service.example"),
            ("connection", "close"),
            ("content-type", JSON_CT),
            ("content-length", str(len(body))),
            ("x-decimal", hdr_dec),
        ],
        body,
    )
    return Case("numbers_time", service, index, raw, tags=tags, note=f"extended sub={sub}")

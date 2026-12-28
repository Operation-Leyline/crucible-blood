"""Known Rust/Blood differences and answer classification for `e2e/fuzz.py`."""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [HERE, f"{REPO}/codegen/blood/e2e", f"{REPO}/tools/parity"]

import head_limits  # noqa: E402

# Services whose Rust tests construct operations without api_version / Vary headers (see wire.KNOWN).
HAND_BUILT_RUST = {
    "auth", "auth-headers", "auth-keys", "auth-modelled",
    "desk", "desk-shadow", "mail", "mail-refusals", "mail-shadow", "mail-story", "roles",
}
# Services whose serde_json syntax rejections omit a `reason` field (same `wire.KNOWN` syntax rule).
SERDE_SYNTAX_RE = re.compile(
    r"(EOF while parsing|expected value|expected `,` or `}`|expected `,` or `]`|expected `:`|"
    r"expected ident|trailing characters|key must be a string|invalid number|invalid escape|"
    r"invalid unicode code point|control character|lone leading surrogate|unexpected end of hex escape|"
    r"recursion limit exceeded)"
)


_BS_HEX_RE = re.compile(r"\\x[0-9a-f]{2}")


def _same_ws_close_without_reason(theirs, ours):
    """True when `ours` is a 4-byte close frame carrying the exact same 2-byte status code as
    `theirs` with only the close reason omitted (matching `wire.KNOWN`)."""
    if not (ours.startswith("\\x88\x02") and theirs.startswith("\\x88") and len(theirs) > 5):
        return False
    code_text = ours[5:]
    if len(_BS_HEX_RE.sub("?", code_text).encode("utf-8")) != 2:
        return False
    if not theirs[5:].startswith(code_text):
        return False
    payload_len = ord(theirs[4])
    if payload_len <= 2 or payload_len >= 126:
        return False
    reason = theirs[5 + len(code_text) :]
    return len(reason.encode("utf-8")) == payload_len - 2


def _is_pkg_http_error(ours, status, text, is_head=False):
    """True when Blood's `pkg/http` answered with its plain-text error `status` and `text`."""
    if ours.get("status") != status:
        return False
    if ours.get("content-type") != "text/plain":
        return False
    expected_body = "" if is_head else text
    return ours.get("body") == expected_body


def explained_part_by_known(case, part, theirs, ours):
    """Returns a `wire.KNOWN` rule name if this single-part difference is already documented in
    `wire.KNOWN`, or None otherwise."""
    if part == "content-type" and theirs is None and ours == "text/plain; charset=utf-8":
        return "known:empty_content_type"
    if part in ("body", "answer") and theirs is not None and ours is not None:
        if re.sub(r" at line \d+ column \d+", "", theirs) == re.sub(r" at line \d+ column \d+", "", ours):
            return "known:json_line_col"
    if part == "body" and theirs is not None and ours is not None:
        if '"cannotParse"' in theirs and '"message":"invalid JSON"' in ours:
            return "known:json_syntax_wording"
        if '"message":"invalid JSON"' in ours and SERDE_SYNTAX_RE.search(theirs):
            return "known:json_syntax_wording"
        if ('"cannotParse"' in theirs or SERDE_SYNTAX_RE.search(theirs)) and "expected a union object with exactly one member" in ours:
            return "known:union_wording"
    if case.service in HAND_BUILT_RUST and part in ("crucible-version", "vary") and theirs is None:
        return "known:hand_built_rust_headers"
    if "head" in case.tags and part == "content-length" and theirs is None and ours == "0":
        return "known:head_content_length"
    if case.area == "websocket":
        if "ws_proto" in case.tags and part == "body" and theirs is not None and ours is not None:
            if theirs.startswith("\\x88") and ours == "\\x88\x10\x03\\xeaprotocol error":
                return "known:ws_proto_1002"
        if "ws_close_reason" in case.tags and part == "body" and theirs is not None and ours is not None:
            if _same_ws_close_without_reason(theirs, ours):
                return "known:ws_close_reason"
        if "ws_too_large" in case.tags and part == "body" and theirs is not None and ours is not None:
            if theirs.replace("<ConnectionResetError>", "") == ours:
                return "known:ws_too_large_reset"
    if case.area == "lambda":
        if "lambda_unknown" in case.tags and part == "answer" and theirs is not None and ours is not None:
            if '"errorMessage"' in theirs and '"errorType":"Runtime.UnmarshalError"' in ours:
                return "known:lambda_unknown_event"
        if "head_bad_json" in case.tags and part == "headers.content-length":
            return "known:head_content_length"
        if case.service == "lambda runner" and part == "headers.x-request-id" and theirs is None and ours == '"event-request"':
            return "known:lambda_runner_request_id"
        if case.service == "lambda streaming" and part == "headers.content-type" and theirs == '"application/octet-stream"' and ours is None:
            return "known:lambda_streaming_content_type"
    return None


def _known_whole_match(case, theirs, ours):
    """Checks exact `(rust, blood)` pairs for whole-answer differences ALREADY in `wire.KNOWN`.
    Returns rule name or None."""
    is_head = "head" in case.tags or case.raw_blood.startswith(b"HEAD ")
    # A pair of long authorization fields can still exceed the whole head budget.
    end = case.raw_blood.find(b"\r\n\r\n")
    if end + 4 > head_limits.BLOOD_HEAD:
        if theirs.get("status") in ("200", "400", "401", "403", "404", "405") and _is_pkg_http_error(ours, "431", "Request Header Fields Too Large\n", is_head):
            return "known:head_over_16k"
    if "broken_escape" in case.tags:
        if theirs.get("status") in ("400", "404", "405") and _is_pkg_http_error(ours, "400", "Bad Request\n", is_head):
            return "known:broken_percent_escape"
    if "empty_host" in case.tags:
        if theirs.get("status") in ("200", "400", "403") and _is_pkg_http_error(ours, "400", "Bad Request\n", is_head):
            return "known:empty_host"
    if "expect_100" in case.tags:
        if theirs.get("status") == "100" and ours.get("status") in ("200", "201", "204", "400", "401", "403", "404", "405"):
            return "known:expect_100_continue"
    if "ws_broken_key" in case.tags:
        if theirs.get("status") == "101" and ours.get("status") == "400" and "Sec-WebSocket-Key" in ours.get("body", ""):
            return "known:ws_broken_key"
    if "future_iat" in case.tags:
        if theirs.get("status") == "200" and ours.get("status") == "401" and '"UnauthenticatedException"' in ours.get("body", ""):
            return "known:jwt_future_iat"
    if "lambda_streaming_invoke" in case.tags:
        # a function that streams still answers a direct invocation, whole (wire.KNOWN)
        if theirs.get("posted") == "/invocation/ID/error" and ours.get("posted") == "/invocation/ID/response":
            return "known:lambda_streaming_invoke"
    return None


def _only_connection_close_differs(case, theirs, ours):
    """True when Rust and Blood agree on every part (up to `wire.KNOWN`) except `connection`,
    where Rust omits it and Blood sends `close`."""
    if theirs.get("connection") is not None or ours.get("connection") != "close":
        return False
    for part in sorted({*theirs, *ours}):
        if part == "connection":
            continue
        rv, bv = theirs.get(part), ours.get(part)
        if rv != bv and explained_part_by_known(case, part, rv, bv) is None:
            return False
    return True


# Exact-pair differences NOT in `wire.KNOWN`. Every entry checks BOTH Rust (`theirs`) and Blood
# (`ours`) for one exact pair of answers and gives the reason in words.
ACCEPTED_EXACT_DIFFS = (
    (
        "options_star",
        lambda c, r, b: "options_star" in c.tags
        and r.get("status") == "400" and '"unknownOperation"' in r.get("body", "")
        and b.get("status") == "204" and "allow" in b and b.get("body") == "",
        "RFC 9110 §9.3.7 asterisk-form `OPTIONS *`: `pkg/http` answers 204 with Allow; Rust routes it as 400 unknownOperation",
    ),
    (
        "http10_conn_close",
        lambda c, r, b: "http10_conn_close" in c.tags and _only_connection_close_differs(c, r, b),
        "RFC 9112 §9.6 HTTP/1.0 response: identical status and body; `pkg/http` writes `connection: close`, hyper omits it",
    ),
    (
        "dup_conn_close",
        lambda c, r, b: "dup_conn_close" in c.tags and _only_connection_close_differs(c, r, b),
        "RFC 9112 §9.6 repeated `Connection: keep-alive, close`: identical status and body; `pkg/http` writes `connection: close`, hyper omits it",
    ),
    (
        "ws_nonmin_len",
        lambda c, r, b: "ws_nonmin_len" in c.tags
        and r.get("status") == "101" and b.get("status") == "101"
        and r.get("body") == '\\x81\r{"offer":"x"}\\x88\x02\x03\\xe8'
        and b.get("body") == "\\x88\x10\x03\\xeaprotocol error",
        "RFC 6455 §5.2 non-minimal WebSocket payload length: Blood closes 1002 protocol error as required; tungstenite accepts and replies",
    ),
    (
        "ws_bad_utf8_frag",
        lambda c, r, b: "ws_bad_utf8_frag" in c.tags
        and r.get("status") == "101" and b.get("status") == "101"
        and r.get("body") == "\\x88\x00"
        and b.get("body") == "\\x88\x11\x03\\xefinvalid message",
        "RFC 6455 §7.4.1 invalid UTF-8 in fragmented text frame: Blood closes with 1007 invalid message; tungstenite closes with empty close frame",
    ),
    (
        "ws_empty_upgrade",
        lambda c, r, b: "ws_empty_upgrade" in c.tags
        and r.get("status") == "400" and r.get("body") == "`Upgrade` header did not include 'websocket'"
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "Empty `Upgrade:` header on WebSocket handshake: both return 400; `pkg/http` rejects before routing as text/plain `Bad Request`",
    ),
    (
        "te_and_cl",
        lambda c, r, b: "te_and_cl" in c.tags
        and r.get("status") in ("200", "400")
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §6.3 both `Transfer-Encoding` and `Content-Length`: `pkg/http` rejects with 400 to prevent request smuggling; hyper accepts or passes to app",
    ),
    (
        "dup_or_list_cl",
        lambda c, r, b: "dup_or_list_cl" in c.tags
        and r.get("status") == "400" and r.get("body") == ""
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §6.3 conflicting or comma-listed `Content-Length`: both return 400; hyper sends empty body, `pkg/http` sends text/plain `Bad Request`",
    ),
    (
        "malformed_cl",
        lambda c, r, b: "malformed_cl" in c.tags
        and r.get("status") == "400" and r.get("body") == ""
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9110 §8.6 malformed `Content-Length`: both return 400; hyper sends empty body, `pkg/http` sends text/plain `Bad Request`",
    ),
    (
        "truncated_cl",
        lambda c, r, b: "truncated_cl" in c.tags
        and r.get("status") == "400"
        and b.get("status") == "" and b.get("body") == "",
        "RFC 9112 §6.3 truncated body before `Content-Length` with EOF: `pkg/http` closes connection without replying; Rust answers 400",
    ),
    (
        "truncated_chunked",
        lambda c, r, b: "truncated_chunked" in c.tags
        and r.get("status") == "400"
        and b.get("status") == "" and b.get("body") == "",
        "RFC 9112 §7.1 truncated chunked body with EOF: `pkg/http` closes connection without replying; Rust answers 400",
    ),
    (
        "chunk_overflow",
        lambda c, r, b: "chunk_overflow" in c.tags
        and r.get("status") == "400"
        and _is_pkg_http_error(b, "413", "Content Too Large\n"),
        "RFC 9110 §15.5.14 overflowing 64-bit chunk size (`ffffffffffffffff`): `pkg/http` rejects with 413 Content Too Large; Rust answers 400",
    ),
    (
        "malformed_chunk",
        lambda c, r, b: "malformed_chunk" in c.tags
        and r.get("status") == "400"
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §7.1 malformed chunk size or framing: both return 400; `pkg/http` rejects pre-routing as text/plain, Rust routes and answers JSON 400",
    ),
    (
        "unsupported_te",
        lambda c, r, b: "unsupported_te" in c.tags
        and r.get("status") in ("200", "400")
        and _is_pkg_http_error(b, "501", "Not Implemented\n"),
        "RFC 9112 §6.3 unsupported `Transfer-Encoding` coding (`gzip, chunked`): `pkg/http` responds 501 Not Implemented as RFC recommends",
    ),
    (
        "invalid_te",
        lambda c, r, b: "invalid_te" in c.tags
        and r.get("status") in ("200", "400")
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §6.3 invalid `Transfer-Encoding` (`chunked, chunked`, `identity`, `deflate`, `bogus`, empty): `pkg/http` rejects pre-routing with 400",
    ),
    (
        "header_ctl",
        lambda c, r, b: "header_ctl" in c.tags
        and r.get("status") == "400" and r.get("body") == ""
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9110 §5.5 VT/FF control byte (`\\x0b`/`\\x0c`) in header value: both return 400; hyper sends empty body, `pkg/http` sends text/plain `Bad Request`",
    ),
    (
        "header_del",
        lambda c, r, b: "header_del" in c.tags
        and r.get("status") == "400" and r.get("body") == ""
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9110 §5.5 DEL byte (`\\x7f`) in header value: both return 400; hyper sends empty body, `pkg/http` sends text/plain `Bad Request`",
    ),
    (
        "over_100_headers",
        lambda c, r, b: "over_100_headers" in c.tags
        and r.get("status") == "431" and r.get("body") == ""
        and _is_pkg_http_error(b, "431", "Request Header Fields Too Large\n"),
        "RFC 9110 §15.5.32 >100 headers: both return 431; hyper sends empty body, `pkg/http` sends text/plain `Request Header Fields Too Large`",
    ),
    (
        "missing_host",
        lambda c, r, b: "missing_host" in c.tags
        and r.get("status") in ("200", "400", "403")
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §3.2 missing `Host` in HTTP/1.1: `pkg/http` rejects with 400 as MUST-required; hyper accepts without Host",
    ),
    (
        "dup_host",
        lambda c, r, b: "dup_host" in c.tags
        and r.get("status") in ("200", "400", "403")
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §3.2 duplicate `Host` in HTTP/1.1: `pkg/http` rejects with 400 as MUST-required; hyper accepts duplicate Host",
    ),
    (
        "bad_host_authority",
        lambda c, r, b: "bad_host_authority" in c.tags
        and r.get("status") in ("200", "400", "403")
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9112 §3.2 invalid `Host` authority (`a b`, port `99999`): `pkg/http` rejects with 400 as MUST-required; hyper accepts",
    ),
    (
        "unknown_expect",
        lambda c, r, b: "unknown_expect" in c.tags
        and r.get("status") in ("200", "400", "403")
        and _is_pkg_http_error(b, "417", "Expectation Failed\n"),
        "RFC 9110 §10.1.1 unrecognized `Expect` header: `pkg/http` responds 417 Expectation Failed; hyper ignores unrecognized Expect",
    ),
    (
        "http2_on_h1",
        lambda c, r, b: "http2_on_h1" in c.tags
        and r.get("status") == "400" and r.get("body") == ""
        and _is_pkg_http_error(b, "505", "HTTP Version Not Supported\n", "head" in c.tags),
        "RFC 9110 §15.6.6 `HTTP/2.0` on an HTTP/1.1 socket: `pkg/http` answers 505 HTTP Version Not Supported; hyper answers 400",
    ),
    (
        "unknown_method",
        lambda c, r, b: "unknown_method" in c.tags
        and r.get("status") in ("400", "404", "405")
        and _is_pkg_http_error(b, "501", "Not Implemented\n"),
        "RFC 9110 §9.1 unrecognized/lowercase HTTP method (`get`, `Post`, `QUERY`, `TRACE`): `pkg/http` answers 501 Not Implemented; Rust routes as 400/404/405",
    ),
    (
        "invalid_connect_trace",
        lambda c, r, b: "invalid_connect_trace" in c.tags
        and r.get("status") in ("400", "404", "405")
        and _is_pkg_http_error(b, "400", "Bad Request\n"),
        "RFC 9110 §9.3.6/§9.3.8 origin-form `CONNECT` or `TRACE` with body: `pkg/http` rejects pre-routing with 400; Rust routes as 400/404/405",
    ),
    (
        "target_fragment",
        lambda c, r, b: "target_fragment" in c.tags
        and r.get("status") in ("200", "400", "404", "405")
        and _is_pkg_http_error(b, "400", "Bad Request\n", "head" in c.tags),
        "RFC 9112 §3.2 / RFC 3986 fragment `#` in request-target: `pkg/http` rejects with 400; hyper strips or passes it through",
    ),
    (
        "non_origin_target",
        lambda c, r, b: "non_origin_target" in c.tags
        and r.get("status") == "400"
        and _is_pkg_http_error(b, "400", "Bad Request\n", "head" in c.tags),
        "RFC 9112 §3.2 non-origin-form target (`GET *`, `GET ping`, `HEAD ?ping`): both return 400; `pkg/http` sends text/plain, Rust sends empty or JSON 400",
    ),
    (
        "invalid_target_bytes",
        lambda c, r, b: "invalid_target_bytes" in c.tags
        and r.get("status") in ("200", "400", "404")
        and _is_pkg_http_error(b, "400", "Bad Request\n", "head" in c.tags),
        "RFC 3986 / RFC 9112 §3.2 invalid URI bytes (`|`, `` ` ``, `[`, `]`, CTL, non-ASCII) in request-target: `pkg/http` rejects with 400; hyper accepts some or sends empty 400",
    ),
    (
        "deep_non_doc",
        lambda c, r, b: "deep_non_doc" in c.tags
        and r.get("status") == "400" and b.get("status") == "400"
        and ('"name: is required"' in r.get("body", "") or "invalid type:" in r.get("body", "") or "recursion limit exceeded" in r.get("body", ""))
        and '"invalid JSON"' in b.get("body", ""),
        "JSON depth 128 on skipped/typed non-document member: both return 400; Blood DOM parser rejects at 128 containers before field decode, serde streaming skips or type-checks first",
    ),
    (
        "lambda_deep_invoke",
        lambda c, r, b: "lambda_deep_invoke" in c.tags
        and r.get("posted") == "/invocation/ID/response" and b.get("posted") == "/invocation/ID/response"
        and '"ValidationError"' in r.get("answer", "")
        and ("invalid type: sequence" in r.get("answer", "") or "cityId: is required" in r.get("answer", ""))
        and '"ValidationError"' in b.get("answer", "") and '"invalid JSON"' in b.get("answer", ""),
        "Direct Lambda invoke with depth >=128 JSON input: both return ValidationError; Blood DOM parser rejects at 128 containers before field decode, serde streaming rejects `[` or skips unknown field and reports missing `cityId`",
    ),
    (
        "dup_key_bad_first",
        lambda c, r, b: "dup_key_bad_first" in c.tags
        and r.get("status") == "400" and b.get("status") == "400"
        and "invalid type: integer, expected a string" in r.get("body", "")
        and "duplicate field `" in b.get("body", ""),
        "Duplicate JSON key whose first value has wrong type: both return 400 ValidationError; Blood checks duplicate keys on the parsed object before reading field types, serde fails on the first value",
    ),
    (
        "invalid_json_stream_type",
        lambda c, r, b: "invalid_json_stream_type" in c.tags
        and r.get("status") == "400" and b.get("status") == "400"
        and '"ValidationError"' in r.get("body", "")
        and ("invalid type:" in r.get("body", "") or "unknown variant," in r.get("body", ""))
        and '"ValidationError"' in b.get("body", "") and '"invalid JSON"' in b.get("body", ""),
        "Malformed JSON whose earlier token fails typed/variant decode: both return 400 ValidationError; serde streaming reports type/variant error before hitting trailing syntax error, Blood DOM parser reports invalid JSON",
    ),
    (
        "bigdec_scale_over_100k_header",
        lambda c, r, b: "bigdec_scale_over_100k_header" in c.tags
        and r.get("status") == "400" and "decimal: must be between" in r.get("body", "")
        and b.get("status") == "400" and '"number out of range"' in b.get("body", ""),
        "BigDecimal scale > `BIGDEC_MAX_SCALE` (100,000) in `@range` header: both return 400 Bad; Blood enforces the 100,000-scale DoS cap before range validation",
    ),
    (
        "bigdec_scale_over_100k_list",
        lambda c, r, b: "bigdec_scale_over_100k_list" in c.tags
        and r.get("status") in ("200", "400")
        and b.get("status") == "400" and '"number out of range"' in b.get("body", ""),
        "BigDecimal scale > `BIGDEC_MAX_SCALE` (100,000) in unbounded list: Blood refuses with 400 `number out of range` per its 100,000-scale DoS bound; Rust `bigdecimal` allows arbitrary i64 scale",
    ),
)

ACCEPTED_REASONS = {name: reason for name, _, reason in ACCEPTED_EXACT_DIFFS}


def classify_answers(case, theirs, ours, raw_diffs=False):
    """Compares `theirs` (Rust) and `ours` (Blood).
    Returns `(outcome, cause_or_rules, mismatches)` where `outcome` is one of:
      - `"STRICT"`: byte-for-byte identical settled answers
      - `"KNOWN"`: every difference explained by an existing `wire.KNOWN` rule
      - `"ACCEPTED"`: exact `(rust, blood)` pair matched in `ACCEPTED_EXACT_DIFFS` (not in `wire.KNOWN`)
      - `"DIFF"`: unexpected difference (`mismatches` is non-empty)
    """
    raw_mismatches = []
    for part in sorted({*theirs, *ours}):
        rv, bv = theirs.get(part), ours.get(part)
        if rv != bv:
            raw_mismatches.append((part, rv, bv))
    if not raw_mismatches:
        return "STRICT", None, []
    if raw_diffs:
        return "DIFF", None, raw_mismatches

    # 1. Check whole-answer rules already in wire.KNOWN.
    known_whole = _known_whole_match(case, theirs, ours)
    if known_whole is not None:
        return "KNOWN", known_whole, []

    # 2. Check per-part rules already in wire.KNOWN.
    remaining = []
    known_parts = set()
    for part, rv, bv in raw_mismatches:
        rule = explained_part_by_known(case, part, rv, bv)
        if rule is not None:
            known_parts.add(rule)
        else:
            remaining.append((part, rv, bv))
    if not remaining:
        return "KNOWN", ",".join(sorted(known_parts)), []

    # 3. Check exact-pair rules NOT in wire.KNOWN (both Rust and Blood verified).
    for name, pred, _reason in ACCEPTED_EXACT_DIFFS:
        if pred(case, theirs, ours):
            return "ACCEPTED", name, []

    return "DIFF", None, remaining


def format_bytes(b, limit=400):
    shown = b[:limit]
    tail = f" ... (+{len(b) - limit} bytes)" if len(b) > limit else ""
    return f"{len(b)}B repr={shown!r}{tail}"


def describe_failure(seed, case, kind, detail, r_ans=None, b_ans=None):
    lines = [
        f"=== FAILURE [{kind}] seed={seed} area={case.area} index={case.index} service={case.service} ({case.note}) ===",
        f"replay: python3 e2e/fuzz.py --replay {seed}:{case.area}:{case.index}",
        f"detail: {detail}",
    ]
    if case.lambda_event is not None:
        lines.append(f"lambda_event: {format_bytes(case.lambda_event)}")
    else:
        lines.append(f"raw_rust:  {format_bytes(case.raw_rust)}")
        if case.raw_blood != case.raw_rust:
            lines.append(f"raw_blood: {format_bytes(case.raw_blood)}")
        if case.frames:
            lines.append("frames: " + ", ".join(f.hex()[:120] for f in case.frames))
    if r_ans is not None or b_ans is not None:
        lines.append(f"rust_status={r_ans.get('status') if r_ans else None!r}  blood_status={b_ans.get('status') if b_ans else None!r}")
    return "\n".join(lines)

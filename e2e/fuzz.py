#!/usr/bin/env python3
"""Repeatable differential random tester comparing the Blood and Rust servers over local HTTP,
WebSocket, and Lambda Runtime API.

    python3 e2e/fuzz.py [--seed 1] [--count 4000] [--area AREA ...]
    python3 e2e/fuzz.py --seeds 1..5 --count 20000
    python3 e2e/fuzz.py --replay 1:json_body:42 [--shrink]
    python3 e2e/fuzz.py --replay path/to/case.json [--shrink]

Reuses the servers, settling rules, and `wire.KNOWN` documented differences from `e2e/run.py`,
`e2e/wire.py`, `e2e/test_cases.py`, and `e2e/lambda_events.py`. Every case compares BOTH sides;
differences are reported honestly as strictly agreed, explained by `wire.KNOWN`, accepted exact-pair
differences (not in `wire.KNOWN`), or unexpected failures. All traffic targets 127.0.0.1."""
import argparse
import json
import os
import re
import signal
import socket
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [HERE, f"{REPO}/codegen/blood/e2e", f"{REPO}/tools/parity"]

import fuzz_cases  # noqa: E402
import lambda_events  # noqa: E402
import reference  # noqa: E402
import run as e2e_run  # noqa: E402
import wire  # noqa: E402

# Which binary pair serves each service name.
WEATHER_SERVICES = {"weather", "shop", "runner"}
# Services whose Rust tests construct operations without api_version / Vary headers (see wire.KNOWN).
HAND_BUILT_RUST = {
    "auth", "auth-headers", "auth-keys", "auth-modelled",
    "desk", "desk-shadow", "mail", "mail-refusals", "mail-shadow", "mail-story", "roles",
}
# Services where cases must run sequentially because requests mutate or depend on server state.
SEQUENTIAL_AREAS = {"lambda", "oauth"}


def rss_kib(pid):
    """Current resident set size (KiB) of `pid` from /proc, or None if gone."""
    try:
        with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        return None
    return None


def _response_complete(raw_head, rest, is_head=False):
    """True when an HTTP/1.1 response has received its full message body."""
    first, *lines = raw_head.split(b"\r\n")
    parts = first.split(b" ")
    status = parts[1] if len(parts) > 1 else b""
    if is_head or status in (b"204", b"304") or status.startswith(b"1"):
        return True
    cl = None
    chunked = False
    for line in lines:
        name, _, val = line.partition(b":")
        lname = name.strip().lower()
        if lname == b"content-length":
            try:
                cl = int(val.strip())
            except ValueError:
                pass
        elif lname == b"transfer-encoding" and b"chunked" in val.lower():
            chunked = True
    if chunked:
        return rest.endswith(b"0\r\n\r\n") or b"\r\n0\r\n\r\n" in rest
    if cl is not None:
        return len(rest) >= cl
    return False


def send_raw(address, raw, frames=(), timeout=3.0, half_close=False):
    """Sends exact `raw` bytes (and optional WebSocket `frames` after 101) to `address`."""
    host, port = address.rsplit(":", 1)
    is_head = raw.startswith(b"HEAD ")
    t0 = time.monotonic()
    got = bytearray()
    err = None
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as link:
            link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            link.settimeout(timeout)
            link.sendall(raw)
            if half_close and not frames:
                try:
                    link.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            while b"\r\n\r\n" not in got:
                part = link.recv(65536)
                if not part:
                    break
                got.extend(part)
            if got.startswith(b"HTTP/1.1 101") and frames:
                for number, frame in enumerate(frames):
                    if number and frame and frame[0] == 0x88:
                        got.extend(awaited_fast(link, timeout=min(0.6, timeout)))
                    link.sendall(frame)
                if half_close:
                    try:
                        link.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                while True:
                    part = link.recv(65536)
                    if not part:
                        break
                    got.extend(part)
            elif b"\r\n\r\n" in got:
                while True:
                    hb, _, rb = bytes(got).partition(b"\r\n\r\n")
                    if _response_complete(hb, rb, is_head=is_head):
                        break
                    part = link.recv(65536)
                    if not part:
                        break
                    got.extend(part)
    except TimeoutError:
        err = "TimeoutError"
        got.extend(b"<TimeoutError>")
    except ConnectionError as error:
        err = type(error).__name__
        got.extend(f"<{err}>".encode())
    elapsed = time.monotonic() - t0
    head_b, _, rest = bytes(got).partition(b"\r\n\r\n")
    return parse_answer(head_b.decode("latin-1"), rest), elapsed, err


def awaited_fast(link, timeout=0.5):
    got = bytearray()
    old = link.gettimeout()
    link.settimeout(timeout)
    try:
        while b"\x81" not in got and b"\x88" not in got:
            part = link.recv(65536)
            if not part:
                break
            got.extend(part)
    except (TimeoutError, ConnectionError):
        pass
    finally:
        link.settimeout(old)
    return bytes(got)


def parse_answer(head, rest):
    """Normalizes an HTTP/WebSocket answer identically to `wire.answer`."""
    first, *lines = head.split("\r\n")
    parts = first.split(" ")
    found = {"status": parts[1] if len(parts) > 1 else first}
    for line in lines:
        name, _, value = line.partition(":")
        name, value = name.lower(), value.strip()
        if name == "date":
            value = "<date>"
        if name == "transfer-encoding" and value.lower() == "chunked":
            rest = wire.dechunked(rest)
        found[name] = f"{found[name]}, {wire.settled(value)}" if name in found else wire.settled(value)
    if found.get("content-length") == str(len(rest)):
        found["content-length"] = "<true>" if rest else "0"
    found["body"] = wire.settled(rest.decode("utf-8", "backslashreplace"))
    return found


def health_probe_for(service):
    """Returns `(raw_bytes, expected_status)` for a benign health check of `service`."""
    if service in ("weather", "runner"):
        return wire.request("GET", "/ping"), "200"
    if service == "shop":
        return wire.request("GET", "/things/big", {"crucible-version": "v4"}), "200"
    if service == "observability":
        return wire.request("POST", "/echo?mode=echo&flag", {}, {}), "200"
    if service == "sparse":
        return wire.request("POST", "/run", {}, {"params": {}, "dense": []}), "200"
    if service == "clearable-payloads":
        return wire.request("PUT", "/document", wire.JSON, '{"any":"value"}'), "500"
    if service in ("mcp-custom",):
        return wire.rpc("ping"), "200"
    if service == "mcp-browser":
        return wire.request("GET", "/.well-known/oauth-protected-resource/mcp", {"host": "api.example"}), "200"
    if service == "mcp-tokens":
        return wire.request("GET", "/.well-known/oauth-protected-resource/mcp"), "200"
    if service in ("auth", "auth-headers", "auth-keys"):
        return wire.request("GET", "/public"), "200"
    if service == "mcp-clients":
        return wire.request("GET", "/.well-known/oauth-authorization-server", {"host": "api.example.com"}), "200"
    if service == "pages":
        return wire.request("GET", "/cities?maxResults=1", {"x-caller": "alice"}), "200"
    if service == "pages-versions":
        return wire.request("GET", "/things", {"crucible-version": "v2"}), "200"
    if service == "extended":
        return wire.request("GET", "/types"), "200"
    return wire.request("GET", "/ping"), "200"


class HttpPair:
    """One persistent Rust + Blood server pair for an HTTP/WebSocket service."""

    def __init__(self, runner, service, rust_prog, blood_prog):
        self.runner = runner
        self.service = service
        self.rust_prog = rust_prog
        self.blood_prog = blood_prog
        self.rust_proc = None
        self.blood_proc = None
        self.rust_addr = None
        self.blood_addr = None
        self.probe_raw, self.probe_status = health_probe_for(service)
        self.blood_rss_history = []
        self.rust_rss_history = []
        self._lock = threading.Lock()
        self.start()

    def _launch(self, prog):
        proc = self.runner.servers.start(prog, self.service)
        line = proc.stdout.readline()
        if not line.startswith("listening on "):
            log_path = f"{e2e_run.WORK}/{os.path.basename(prog)}-{self.service}.log"
            tail = open(log_path).read()[-2000:] if os.path.isfile(log_path) else ""
            sys.exit(f"{prog} {self.service} did not start: {line}{tail}")
        return proc, line.split()[-1]

    def start(self):
        self.rust_proc, self.rust_addr = self._launch(self.rust_prog)
        self.blood_proc, self.blood_addr = self._launch(self.blood_prog)
        self.record_rss()

    def restart_side(self, side, crashed_proc=None):
        with self._lock:
            if side == "blood":
                if crashed_proc is not None and self.blood_proc is not crashed_proc:
                    return
                if self.blood_proc in self.runner.servers.running:
                    self.runner.servers.end(self.blood_proc)
                self.blood_proc, self.blood_addr = self._launch(self.blood_prog)
            else:
                if crashed_proc is not None and self.rust_proc is not crashed_proc:
                    return
                if self.rust_proc in self.runner.servers.running:
                    self.runner.servers.end(self.rust_proc)
                self.rust_proc, self.rust_addr = self._launch(self.rust_prog)

    def record_rss(self):
        br = rss_kib(self.blood_proc.pid) if self.blood_proc else None
        rr = rss_kib(self.rust_proc.pid) if self.rust_proc else None
        if br is not None:
            self.blood_rss_history.append(br)
        if rr is not None:
            self.rust_rss_history.append(rr)
        return br, rr

    def check_health(self, timeout=3.0):
        issues = []
        if self.blood_proc.poll() is not None:
            issues.append(("BLOOD_CRASH", f"blood {self.service} exited with code {self.blood_proc.returncode}"))
            self.restart_side("blood")
        if self.rust_proc.poll() is not None:
            issues.append(("RUST_CRASH", f"rust {self.service} exited with code {self.rust_proc.returncode}"))
            self.restart_side("rust")
        b_ans, b_t, b_err = send_raw(self.blood_addr, self.probe_raw, timeout=timeout)
        if b_err or b_ans.get("status") != self.probe_status:
            issues.append(("BLOOD_HEALTH_FAIL", f"blood {self.service} health probe got status={b_ans.get('status')!r} err={b_err!r} ({b_t:.2f}s)"))
            self.restart_side("blood")
        r_ans, r_t, r_err = send_raw(self.rust_addr, self.probe_raw, timeout=timeout)
        if r_err or r_ans.get("status") != self.probe_status:
            issues.append(("RUST_HEALTH_FAIL", f"rust {self.service} health probe got status={r_ans.get('status')!r} err={r_err!r} ({r_t:.2f}s)"))
            self.restart_side("rust")
        br, rr = self.record_rss()
        return issues, br, rr


class LambdaPair:
    """One persistent Rust + Blood Lambda process pair behind local RuntimeApi servers."""

    def __init__(self, runner, suite, rust_prog, blood_prog):
        self.runner = runner
        self.suite = suite
        _, self.service, self.streaming, _ = lambda_events.SUITES[suite]
        self.rust_prog = rust_prog
        self.blood_prog = blood_prog
        self.rust_api = None
        self.blood_api = None
        self.rust_proc = None
        self.blood_proc = None
        self.blood_rss_history = []
        self.rust_rss_history = []
        self.start()

    def _launch(self, prog):
        api = lambda_events.RuntimeApi()
        proc = self.runner.servers.start(prog, self.service, **api.environment(self.streaming))
        return api, proc

    def start(self):
        self.rust_api, self.rust_proc = self._launch(self.rust_prog)
        self.blood_api, self.blood_proc = self._launch(self.blood_prog)
        self.record_rss()

    def restart_side(self, side):
        if side == "blood":
            if self.blood_api:
                self.blood_api.stop()
            if self.blood_proc in self.runner.servers.running:
                self.runner.servers.end(self.blood_proc)
            self.blood_api, self.blood_proc = self._launch(self.blood_prog)
        else:
            if self.rust_api:
                self.rust_api.stop()
            if self.rust_proc in self.runner.servers.running:
                self.runner.servers.end(self.rust_proc)
            self.rust_api, self.rust_proc = self._launch(self.rust_prog)

    def invoke_both(self, event_bytes):
        t0 = time.monotonic()
        r_ans = self.rust_api.invoke(event_bytes)
        r_t = time.monotonic() - t0
        t1 = time.monotonic()
        b_ans = self.blood_api.invoke(event_bytes)
        b_t = time.monotonic() - t1
        r_err = "TimeoutError" if r_ans.get("posted") == "nothing" else None
        b_err = "TimeoutError" if b_ans.get("posted") == "nothing" else None
        return r_ans, r_t, r_err, b_ans, b_t, b_err

    def record_rss(self):
        br = rss_kib(self.blood_proc.pid) if self.blood_proc else None
        rr = rss_kib(self.rust_proc.pid) if self.rust_proc else None
        if br is not None:
            self.blood_rss_history.append(br)
        if rr is not None:
            self.rust_rss_history.append(rr)
        return br, rr

    def check_health(self):
        issues = []
        if self.blood_proc.poll() is not None:
            issues.append(("BLOOD_CRASH", f"blood {self.suite} exited with code {self.blood_proc.returncode}"))
            self.restart_side("blood")
        if self.rust_proc.poll() is not None:
            issues.append(("RUST_CRASH", f"rust {self.suite} exited with code {self.rust_proc.returncode}"))
            self.restart_side("rust")
        ping = json.dumps(lambda_events.v2("GET", "/ping")).encode()
        r_ans, r_t, r_err, b_ans, b_t, b_err = self.invoke_both(ping)
        if b_err or b_ans.get("posted") != "/invocation/ID/response":
            issues.append(("BLOOD_HEALTH_FAIL", f"blood {self.suite} health probe failed: {b_ans!r} ({b_t:.2f}s)"))
            self.restart_side("blood")
        if r_err or r_ans.get("posted") != "/invocation/ID/response":
            issues.append(("RUST_HEALTH_FAIL", f"rust {self.suite} health probe failed: {r_ans!r} ({r_t:.2f}s)"))
            self.restart_side("rust")
        br, rr = self.record_rss()
        return issues, br, rr

    def stop(self):
        for api in (self.rust_api, self.blood_api):
            if api:
                try:
                    api.stop()
                except Exception:
                    pass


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
    head_block = case.raw_blood.split(b"\r\n\r\n", 1)[0] if case.raw_blood else b""
    first_line_len = len(head_block.split(b"\r\n", 1)[0])
    is_head = "head" in case.tags or case.raw_blood.startswith(b"HEAD ")

    if ("large_header" in case.tags or len(head_block) >= 8192):
        if theirs.get("status") in ("200", "400", "401", "403", "404", "405", "431") and _is_pkg_http_error(ours, "431", "Request Header Fields Too Large\n", is_head):
            return "known:header_over_8k"
    if ("long_request_line" in case.tags or first_line_len >= 8192):
        if theirs.get("status") in ("200", "400", "401", "403", "404", "405", "500") and _is_pkg_http_error(ours, "414", "URI Too Long\n", is_head):
            return "known:request_line_over_8k"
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
        "over_32_headers",
        lambda c, r, b: "over_32_headers" in c.tags
        and r.get("status") in ("200", "400", "403")
        and _is_pkg_http_error(b, "431", "Request Header Fields Too Large\n"),
        "RFC 9110 §15.5.32 33..100 headers: `pkg/http`'s reactor opens connections with `Conn.open` defaults (`MAX_HEADERS = 32`; `Conn.with_limits` is not exposed via `http.Config` or `http.ServerConfig`) and answers 431; hyper allows up to 100",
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


class FuzzHarness:
    """Owns persistent servers, context setup, execution, health checks, and shrinking."""

    def __init__(self, rust_repo, timeout=3.0, slow=1.5, raw_diffs=False, skip_build=False):
        self.runner = e2e_run.Run(os.path.abspath(rust_repo))
        self.timeout = timeout
        self.slow = slow
        self.raw_diffs = raw_diffs
        self.skip_build = skip_build
        self.http_pairs = {}
        self.lambda_pairs = {}
        self.ctx = {}
        self.issuer_started = False
        self._extended_checked = False
        self._extended_rust = None

    def _rust_prog(self, service):
        if service == "extended":
            return self._extended_rust
        ex = "e2e_server" if service in WEATHER_SERVICES else "e2e_tests"
        if self.skip_build:
            p = f"{e2e_run.WORK}/rust/e2e/target/debug/examples/{ex}"
            if os.path.isfile(p):
                return p
        return self.runner.rust_server(ex)

    def _blood_prog(self, service):
        pkg = "weather_service" if service in WEATHER_SERVICES else "test_services"
        if self.skip_build:
            p = f"{e2e_run.WORK}/bin/{pkg}"
            if os.path.isfile(p):
                return p
        return self.runner.blood_server(pkg)

    def ensure_issuer(self):
        if not self.issuer_started:
            prog = self._rust_prog("auth")
            os.environ["E2E_ISSUER"] = f"http://{self.runner.servers.serve(prog, 'issuer')}"
            self.issuer_started = True

    def ensure_extended(self):
        if self._extended_checked:
            return self.ctx.get("has_extended", False)
        self._extended_checked = True
        ext_rs = os.path.join(HERE, "rust", "extended.rs")
        if not os.path.isfile(ext_rs):
            self.ctx["has_extended"] = False
            return False
        ext_bin = f"{e2e_run.WORK}/rust/e2e/target/debug/examples/e2e_extended"
        if not (self.skip_build and os.path.isfile(ext_bin)):
            work = self.runner.rust()
            e2e_run.put(f"{work}/e2e/weather-client/examples/e2e_extended.rs", open(ext_rs).read())
            e2e_run.cargo(f"{work}/e2e", "build", "--locked", "-p", "weather-client", "--example", "e2e_extended")
        self._extended_rust = ext_bin
        self.ctx["has_extended"] = True
        return True

    def get_http_pair(self, service):
        if service not in self.http_pairs:
            if service in ("auth", "auth-headers", "auth-keys", "mcp-tokens", "mcp-clients"):
                self.ensure_issuer()
            if service == "extended":
                self.ensure_extended()
            self.http_pairs[service] = HttpPair(
                self.runner, service, self._rust_prog(service), self._blood_prog(service)
            )
        return self.http_pairs[service]

    def get_lambda_pair(self, suite):
        if suite not in self.lambda_pairs:
            if suite in ("lambda mcp", "lambda clients"):
                self.ensure_issuer()
            which, svc, _, _ = lambda_events.SUITES[suite]
            r_prog = self._rust_prog(svc)
            b_prog = self._blood_prog(svc)
            self.lambda_pairs[suite] = LambdaPair(self.runner, suite, r_prog, b_prog)
        return self.lambda_pairs[suite]

    def prepare_area(self, area):
        if area == "numbers_time":
            self.ensure_extended()
        if area == "page_tokens" and "pages_tokens" not in self.ctx:
            p = self.get_http_pair("pages")
            for addr in (p.rust_addr, p.blood_addr):
                for name in ("Lisbon", "Oslo", "Porto", "Quito", "Riga"):
                    send_raw(addr, wire.request("POST", "/cities", {"x-expected-revision": "7"}, {"name": name}), timeout=self.timeout)
            req = wire.request("GET", "/cities?maxResults=1", {"x-caller": "alice"})
            r_tok = json.loads(wire.exchange(p.rust_addr, req)[1])["nextToken"]
            b_tok = json.loads(wire.exchange(p.blood_addr, req)[1])["nextToken"]
            self.ctx["pages_tokens"] = (r_tok, b_tok)

            pv = self.get_http_pair("pages-versions")
            pv_tokens = {}
            for path in ("/things", "/tags"):
                for release in ("v1", "v2"):
                    field = "token" if path == "/tags" else ("nextToken" if release == "v1" else "pageToken")
                    q = wire.request("GET", path, {"crucible-version": release})
                    rt = json.loads(wire.exchange(pv.rust_addr, q)[1])[field]
                    bt = json.loads(wire.exchange(pv.blood_addr, q)[1])[field]
                    pv_tokens[(path, release)] = (rt, bt)
            self.ctx["pages_versions_tokens"] = pv_tokens
        if area == "auth" and "auth_pool" not in self.ctx:
            self.ensure_issuer()
            self.ctx["auth_pool"] = fuzz_cases.build_auth_pool()
        if area == "oauth" and "oauth_clients" not in self.ctx:
            pair = self.get_http_pair("mcp-clients")
            reg = wire.request(
                "POST",
                "/oauth/register",
                {"host": "api.example.com", "origin": "https://client.example", "content-type": "application/json"},
                json.dumps({"redirect_uris": [fuzz_cases.REDIRECT_SEEDS[0]], "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"}),
            )
            rc = json.loads(wire.exchange(pair.rust_addr, reg)[1])["client_id"]
            bc = json.loads(wire.exchange(pair.blood_addr, reg)[1])["client_id"]
            self.ctx["oauth_clients"] = (rc, bc)
        if area == "lambda" and "auth_pool" not in self.ctx:
            self.ensure_issuer()
            self.ctx["auth_pool"] = fuzz_cases.build_auth_pool()

    def run_case(self, case):
        """Runs one case against both Rust and Blood and returns `(outcome, detail, r_ans, b_ans)`.
        Passing outcomes are `"STRICT"`, `"KNOWN"`, or `"ACCEPTED"`; failing outcomes are
        `"BLOOD_CRASH"`, `"RUST_CRASH"`, `"BLOOD_HANG"`, `"RUST_HANG"`, `"BLOOD_SLOW"`, `"DIFF"`."""
        if case.lambda_event is not None:
            pair = self.get_lambda_pair(case.service)
            r_ans, r_t, r_err, b_ans, b_t, b_err = pair.invoke_both(case.lambda_event)
            if pair.blood_proc.poll() is not None:
                code = pair.blood_proc.returncode
                pair.restart_side("blood")
                return "BLOOD_CRASH", f"blood {case.service} exited with code {code}", r_ans, b_ans
            if pair.rust_proc.poll() is not None:
                code = pair.rust_proc.returncode
                pair.restart_side("rust")
                return "RUST_CRASH", f"rust {case.service} exited with code {code}", r_ans, b_ans
            if b_err == "TimeoutError" and r_err != "TimeoutError":
                pair.restart_side("blood")
                return "BLOOD_HANG", f"blood {case.service} timed out ({b_t:.2f}s) while rust took {r_t:.2f}s", r_ans, b_ans
            if r_err == "TimeoutError" and b_err != "TimeoutError":
                pair.restart_side("rust")
                return "RUST_HANG", f"rust {case.service} timed out ({r_t:.2f}s) while blood took {b_t:.2f}s", r_ans, b_ans
            if b_t > self.slow and b_t > r_t * 4 + 0.5:
                return "BLOOD_SLOW", f"blood took {b_t:.2f}s vs rust {r_t:.2f}s", r_ans, b_ans
            outcome, cause, mismatches = classify_answers(case, r_ans, b_ans, raw_diffs=self.raw_diffs)
            if outcome == "DIFF":
                parts = "; ".join(f"{p}: rust={rv!r:.200} vs blood={bv!r:.200}" for p, rv, bv in mismatches[:4])
                return "DIFF", parts, r_ans, b_ans
            return outcome, cause, r_ans, b_ans

        pair = self.get_http_pair(case.service)
        with pair._lock:
            r_proc, r_addr = pair.rust_proc, pair.rust_addr
            b_proc, b_addr = pair.blood_proc, pair.blood_addr
        r_ans, r_t, r_err = send_raw(r_addr, case.raw_rust, case.frames, timeout=self.timeout, half_close=case.half_close)
        b_ans, b_t, b_err = send_raw(b_addr, case.raw_blood, case.frames, timeout=self.timeout, half_close=case.half_close)

        if b_proc.poll() is not None:
            code = b_proc.returncode
            pair.restart_side("blood", crashed_proc=b_proc)
            return "BLOOD_CRASH", f"blood {case.service} exited with code {code}", r_ans, b_ans
        if r_proc.poll() is not None:
            code = r_proc.returncode
            pair.restart_side("rust", crashed_proc=r_proc)
            return "RUST_CRASH", f"rust {case.service} exited with code {code}", r_ans, b_ans
        if b_err == "TimeoutError" and r_err != "TimeoutError":
            return "BLOOD_HANG", f"blood timed out ({b_t:.2f}s) while rust returned {r_ans.get('status')!r} in {r_t:.2f}s", r_ans, b_ans
        if r_err == "TimeoutError" and b_err != "TimeoutError":
            return "RUST_HANG", f"rust timed out ({r_t:.2f}s) while blood returned {b_ans.get('status')!r} in {b_t:.2f}s", r_ans, b_ans
        if b_t > self.slow and b_t > r_t * 4 + 0.5:
            return "BLOOD_SLOW", f"blood took {b_t:.2f}s vs rust {r_t:.2f}s", r_ans, b_ans
        outcome, cause, mismatches = classify_answers(case, r_ans, b_ans, raw_diffs=self.raw_diffs)
        if outcome == "DIFF":
            parts = "; ".join(f"{p}: rust={rv!r:.200} vs blood={bv!r:.200}" for p, rv, bv in mismatches[:4])
            return "DIFF", parts, r_ans, b_ans
        return outcome, cause, r_ans, b_ans

    def shrink(self, case, target_kind):
        """Shrinks a failing case toward the smallest input preserving `target_kind`."""
        def still_fails(cand):
            res = self.run_case(cand)
            return res[0] == target_kind

        cur = case
        if cur.lambda_event is not None:
            try:
                obj = json.loads(cur.lambda_event)
            except Exception:
                return cur
            if isinstance(obj, dict):
                for key in list(obj.keys()):
                    smaller = {k: v for k, v in obj.items() if k != key}
                    cand = fuzz_cases.Case(cur.area, cur.service, cur.index, lambda_event=json.dumps(smaller).encode(), tags=cur.tags, note=cur.note)
                    if still_fails(cand):
                        obj, cur = smaller, cand
            return cur

        if cur.frames:
            frames = list(cur.frames)
            i = 0
            while i < len(frames) and len(frames) > 1:
                trial = frames[:i] + frames[i + 1 :]
                cand = fuzz_cases.Case(cur.area, cur.service, cur.index, cur.raw_rust, cur.raw_blood, frames=trial, half_close=cur.half_close, tags=cur.tags, note=cur.note)
                if still_fails(cand):
                    frames, cur = trial, cand
                else:
                    i += 1
            return cur

        if cur.raw_rust != cur.raw_blood:
            return cur

        head_b, sep, body_b = cur.raw_rust.partition(b"\r\n\r\n")
        if not sep:
            return cur
        lines = head_b.split(b"\r\n")
        req_line, hdr_lines = lines[0], lines[1:]

        # 1. Try dropping non-essential headers
        i = 0
        while i < len(hdr_lines):
            lower = hdr_lines[i].lower()
            if lower.startswith((b"host:", b"connection:", b"content-length:")):
                i += 1
                continue
            trial_hdrs = hdr_lines[:i] + hdr_lines[i + 1 :]
            raw = b"\r\n".join([req_line, *trial_hdrs]) + b"\r\n\r\n" + body_b
            cand = fuzz_cases.Case(cur.area, cur.service, cur.index, raw, half_close=cur.half_close, tags=cur.tags, note=cur.note)
            if still_fails(cand):
                hdr_lines, cur = trial_hdrs, cand
            else:
                i += 1

        # 2. Try shrinking JSON body by dropping keys or shortening long strings
        if body_b:
            def rebuild(new_body):
                updated = []
                for h in hdr_lines:
                    if h.lower().startswith(b"content-length:"):
                        updated.append(f"content-length: {len(new_body)}".encode("ascii"))
                    else:
                        updated.append(h)
                return b"\r\n".join([req_line, *updated]) + b"\r\n\r\n" + new_body

            try:
                parsed = json.loads(body_b)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                for key in list(parsed.keys()):
                    smaller = {k: v for k, v in parsed.items() if k != key}
                    nb = json.dumps(smaller).encode()
                    cand = fuzz_cases.Case(cur.area, cur.service, cur.index, rebuild(nb), half_close=cur.half_close, tags=cur.tags, note=cur.note)
                    if still_fails(cand):
                        parsed, body_b, cur = smaller, nb, cand
            while len(body_b) > 32:
                half = body_b[: len(body_b) // 2]
                cand = fuzz_cases.Case(cur.area, cur.service, cur.index, rebuild(half), half_close=cur.half_close, tags=cur.tags, note=cur.note)
                if still_fails(cand):
                    body_b, cur = half, cand
                else:
                    break
        return cur

    def stop(self):
        for lp in self.lambda_pairs.values():
            lp.stop()
        self.runner.servers.stop()


def parse_seeds(seed, seeds_spec):
    if not seeds_spec:
        return [seed]
    out = []
    for part in seeds_spec.split(","):
        part = part.strip()
        if ".." in part:
            lo, hi = part.split("..", 1)
            out.extend(range(int(lo), int(hi) + 1))
        elif part:
            out.append(int(part))
    return out


def parse_areas(area_args):
    if not area_args:
        return list(fuzz_cases.AREAS)
    out = []
    for item in area_args:
        for name in item.split(","):
            name = name.strip()
            if name not in fuzz_cases.AREAS:
                sys.exit(f"unknown area {name!r}; choose from {', '.join(fuzz_cases.AREAS)}")
            if name not in out:
                out.append(name)
    return out


PASSING_OUTCOMES = {"STRICT", "KNOWN", "ACCEPTED"}


def run_replay(harness, spec, do_shrink):
    if os.path.isfile(spec):
        rec = json.load(open(spec))
        seed = rec.get("seed", 0)
        case = fuzz_cases.Case.from_record(rec)
        harness.prepare_area(case.area)
    else:
        parts = spec.split(":")
        if len(parts) != 3:
            sys.exit("--replay expects a file path or SEED:AREA:INDEX")
        seed, area, idx = int(parts[0]), parts[1], int(parts[2])
        harness.prepare_area(area)
        case = fuzz_cases.generate_case(seed, area, idx, harness.ctx)

    outcome, detail, r_ans, b_ans = harness.run_case(case)
    if outcome in PASSING_OUTCOMES:
        extra = f" ({detail})" if detail else ""
        e2e_run.say(f"PASS [{outcome}{extra}] replay {spec}")
        return 0
    e2e_run.say(describe_failure(seed, case, outcome, detail, r_ans, b_ans))
    if do_shrink:
        e2e_run.say("shrinking...")
        shrunk = harness.shrink(case, outcome)
        o2, d2, r2, b2 = harness.run_case(shrunk)
        if o2 not in PASSING_OUTCOMES:
            e2e_run.say("=== SHRUNK CASE ===")
            e2e_run.say(describe_failure(seed, shrunk, o2, d2, r2, b2))
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=int, default=1, help="PRNG seed (default: 1)")
    parser.add_argument("--seeds", default="", help="multiple seeds, e.g. 1..5 or 1,2,3")
    parser.add_argument("--count", type=int, default=4000, help="total cases per seed across selected areas (default: 4000; <2 min)")
    parser.add_argument("--long", action="store_true", help="shortcut for --seeds 1..4 --count 25000 (100,000 cases)")
    parser.add_argument("--area", action="append", default=[], help=f"areas to run ({', '.join(fuzz_cases.AREAS)})")
    parser.add_argument("--batch", type=int, default=250, help="cases per batch before health + RSS check (default: 250)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent workers for stateless areas (default: 8)")
    parser.add_argument("--timeout", type=float, default=3.0, help="per-request timeout seconds (default: 3.0)")
    parser.add_argument("--slow", type=float, default=1.5, help="flag blood response slower than this seconds (default: 1.5)")
    parser.add_argument("--max-failures", type=int, default=20, help="max reported failures per area (0=unlimited, default: 20)")
    parser.add_argument("--replay", default="", help="replay one case: SEED:AREA:INDEX or path/to/case.json")
    parser.add_argument("--save-failures", default="", help="directory to save failing case JSON files")
    parser.add_argument("--shrink", action="store_true", help="shrink failures to smallest reproducer")
    parser.add_argument("--raw-diffs", action="store_true", help="do not filter differences explained by wire.KNOWN or ACCEPTED_EXACT_DIFFS")
    parser.add_argument("--skip-build", action="store_true", help="reuse already-built e2e/.work binaries without rebuilding")
    parser.add_argument("--rust-repo", default=str(reference.CHECKOUT), help="read-only Rust checkout")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    os.makedirs(e2e_run.WORK, exist_ok=True)
    if args.save_failures:
        os.makedirs(args.save_failures, exist_ok=True)

    harness = FuzzHarness(args.rust_repo, timeout=args.timeout, slow=args.slow, raw_diffs=args.raw_diffs, skip_build=args.skip_build)
    try:
        if args.replay:
            sys.exit(run_replay(harness, args.replay, args.shrink))

        seeds = parse_seeds(args.seed, "1..4" if args.long and not args.seeds else args.seeds)
        total_per_seed = 25000 if args.long and args.count == 4000 else args.count
        areas = parse_areas(args.area)

        base_n, rem = divmod(total_per_seed, len(areas))
        per_area = {a: base_n + (1 if i < rem else 0) for i, a in enumerate(areas)}

        t_start = time.monotonic()
        area_counts = Counter()
        area_strict = Counter()
        area_known = Counter()
        area_accepted = Counter()
        known_by_rule = Counter()
        accepted_by_cause = Counter()
        area_failures = defaultdict(list)
        health_failures = []
        rust_faults = []

        for seed in seeds:
            e2e_run.say(f"\n--- seed {seed} ({total_per_seed} cases across {len(areas)} areas) ---")
            for area in areas:
                n = per_area[area]
                if n <= 0:
                    continue
                harness.prepare_area(area)
                workers = 1 if area in SEQUENTIAL_AREAS else max(1, args.workers)
                area_t0 = time.monotonic()
                seen_sigs = set()
                touched_http = set()
                touched_lambda = set()

                for batch_start in range(0, n, args.batch):
                    batch_end = min(n, batch_start + args.batch)
                    cases = [fuzz_cases.generate_case(seed, area, i, harness.ctx) for i in range(batch_start, batch_end)]
                    for c in cases:
                        if c.lambda_event is not None:
                            touched_lambda.add(c.service)
                        else:
                            touched_http.add(c.service)
                            harness.get_http_pair(c.service)

                    if workers == 1:
                        results = [(c, harness.run_case(c)) for c in cases]
                    else:
                        with ThreadPoolExecutor(workers) as pool:
                            results = list(zip(cases, pool.map(harness.run_case, cases)))

                    area_counts[area] += len(cases)
                    for c, (outcome, detail, r_ans, b_ans) in results:
                        if outcome == "STRICT":
                            area_strict[area] += 1
                            continue
                        if outcome == "KNOWN":
                            area_known[area] += 1
                            known_by_rule[detail] += 1
                            continue
                        if outcome == "ACCEPTED":
                            area_accepted[area] += 1
                            accepted_by_cause[detail] += 1
                            continue
                        sig = (outcome, c.service, detail[:100])
                        if outcome in ("RUST_CRASH", "RUST_HANG"):
                            rust_faults.append((seed, c, outcome, detail))
                            e2e_run.say(describe_failure(seed, c, outcome, detail, r_ans, b_ans))
                            continue
                        area_failures[area].append((seed, c, outcome, detail))
                        if sig not in seen_sigs and (args.max_failures == 0 or len(seen_sigs) < args.max_failures):
                            seen_sigs.add(sig)
                            e2e_run.say(describe_failure(seed, c, outcome, detail, r_ans, b_ans))
                            if args.save_failures:
                                path = os.path.join(args.save_failures, f"s{seed}_{area}_{c.index}_{outcome}.json")
                                with open(path, "w") as f:
                                    json.dump(c.to_record(seed), f, indent=2)
                            if args.shrink:
                                shrunk = harness.shrink(c, outcome)
                                o2, d2, r2, b2 = harness.run_case(shrunk)
                                if o2 not in PASSING_OUTCOMES:
                                    e2e_run.say("--- shrunk ---")
                                    e2e_run.say(describe_failure(seed, shrunk, o2, d2, r2, b2))

                    for svc in sorted(touched_http):
                        issues, br, rr = harness.http_pairs[svc].check_health(timeout=args.timeout)
                        for kind, msg in issues:
                            health_failures.append((seed, area, batch_end, kind, msg))
                            e2e_run.say(f"HEALTH [{kind}] {msg}")
                    for suite in sorted(touched_lambda):
                        issues, br, rr = harness.lambda_pairs[suite].check_health()
                        for kind, msg in issues:
                            health_failures.append((seed, area, batch_end, kind, msg))
                            e2e_run.say(f"HEALTH [{kind}] {msg}")

                elapsed = time.monotonic() - area_t0
                fails = len(area_failures[area])
                rss_notes = []
                for svc in sorted(touched_http):
                    h = harness.http_pairs[svc].blood_rss_history
                    if h:
                        rss_notes.append(f"{svc}:blood={h[0]}->{h[-1]}KiB(peak={max(h)})")
                for suite in sorted(touched_lambda):
                    h = harness.lambda_pairs[suite].blood_rss_history
                    if h:
                        rss_notes.append(f"{suite}:blood={h[0]}->{h[-1]}KiB(peak={max(h)})")
                e2e_run.say(f"{'ok' if fails == 0 else 'FAIL'}  seed={seed} {area:12} {n:6} cases in {elapsed:5.1f}s  fails={fails}  {' '.join(rss_notes)}")

        total_elapsed = time.monotonic() - t_start
        total_cases = sum(area_counts.values())
        total_strict = sum(area_strict.values())
        total_known = sum(area_known.values())
        total_accepted = sum(area_accepted.values())
        total_fails = sum(len(v) for v in area_failures.values()) + len(health_failures) + len(rust_faults)
        e2e_run.say(f"\n=== SUMMARY ({total_cases} cases in {total_elapsed:.1f}s across seeds {seeds}) ===")
        e2e_run.say(f"  {'area':14} {'cases':>7} {'strict':>8} {'known':>7} {'accepted':>9} {'unexpected':>10}")
        for area in areas:
            e2e_run.say(
                f"  {area:14} {area_counts[area]:7} {area_strict[area]:8} "
                f"{area_known[area]:7} {area_accepted[area]:9} {len(area_failures[area]):10}"
            )
        e2e_run.say(
            f"  {'TOTAL':14} {total_cases:7} {total_strict:8} "
            f"{total_known:7} {total_accepted:9} {total_fails:10}"
        )
        e2e_run.say(f"  health_checks  {len(health_failures)} failures")
        if rust_faults:
            e2e_run.say(f"  rust_faults    {len(rust_faults)}")
        if known_by_rule:
            e2e_run.say("\nDifferences explained by wire.KNOWN:")
            for rule, count in known_by_rule.most_common():
                e2e_run.say(f"  {count:6}  {rule}")
        if accepted_by_cause:
            e2e_run.say("\nAccepted exact-pair differences (not in wire.KNOWN):")
            for cause, count in accepted_by_cause.most_common():
                e2e_run.say(f"  {count:6}  {cause}: {ACCEPTED_REASONS.get(cause, '')}")
        e2e_run.say("\nMemory (Blood RSS KiB: start -> end, peak):")
        for svc, p in sorted(harness.http_pairs.items()):
            if p.blood_rss_history:
                h = p.blood_rss_history
                r = p.rust_rss_history
                e2e_run.say(f"  {svc:20} blood={h[0]:7} -> {h[-1]:7} (peak {max(h):7}, delta {h[-1]-h[0]:+7})  rust={r[0] if r else 0:7} -> {r[-1] if r else 0:7}")
        for suite, p in sorted(harness.lambda_pairs.items()):
            if p.blood_rss_history:
                h = p.blood_rss_history
                r = p.rust_rss_history
                e2e_run.say(f"  {suite:20} blood={h[0]:7} -> {h[-1]:7} (peak {max(h):7}, delta {h[-1]-h[0]:+7})  rust={r[0] if r else 0:7} -> {r[-1] if r else 0:7}")
        sys.exit(1 if total_fails else 0)
    finally:
        harness.stop()


if __name__ == "__main__":
    main()

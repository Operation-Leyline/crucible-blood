"""Persistent HTTP and Lambda server pairs and raw request helpers for `e2e/fuzz.py`."""

import json
import os
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [HERE, f"{REPO}/codegen/blood/e2e", f"{REPO}/tools/parity"]

import run as e2e_run  # noqa: E402
import lambda_events  # noqa: E402
import wire  # noqa: E402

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
    return wire.parse_answer(head_b.decode("latin-1"), rest, True), elapsed, err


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


def record_rss(pair):
    br = rss_kib(pair.blood_proc.pid) if pair.blood_proc else None
    rr = rss_kib(pair.rust_proc.pid) if pair.rust_proc else None
    if br is not None:
        pair.blood_rss_history.append(br)
    if rr is not None:
        pair.rust_rss_history.append(rr)
    return br, rr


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
        record_rss(self)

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
        br, rr = record_rss(self)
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
        record_rss(self)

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
        br, rr = record_rss(self)
        return issues, br, rr

    def stop(self):
        for api in (self.rust_api, self.blood_api):
            if api:
                try:
                    api.stop()
                except Exception:
                    pass

"""Deterministic request, WebSocket frame, and Lambda event generators for `e2e/fuzz.py`.

Each area starts from valid requests of `wire.py`, `test_cases.py`, and `lambda_events.py` and
applies structured and byte-level mutations so most cases reach past initial framing checks."""
import base64
import json
import os
import random
import struct
import urllib.parse

import lambda_events
import test_cases
import wire

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

JSON_CT = "application/json"

# Canonical area names in execution order.
AREAS = (
    "http_line",
    "headers",
    "framing",
    "json_body",
    "numbers_time",
    "page_tokens",
    "auth",
    "oauth",
    "websocket",
    "lambda",
)


class Case:
    """One deterministic test case sent to both Rust and Blood."""

    __slots__ = (
        "area",
        "service",
        "index",
        "raw_rust",
        "raw_blood",
        "frames",
        "half_close",
        "lambda_event",
        "tags",
        "note",
    )

    def __init__(
        self,
        area,
        service,
        index,
        raw_rust=b"",
        raw_blood=None,
        frames=(),
        half_close=False,
        lambda_event=None,
        tags=(),
        note="",
    ):
        self.area = area
        self.service = service
        self.index = index
        self.raw_rust = raw_rust
        self.raw_blood = raw_rust if raw_blood is None else raw_blood
        self.frames = tuple(frames)
        self.half_close = half_close
        self.lambda_event = lambda_event
        self.tags = frozenset(tags)
        self.note = note

    def to_record(self, seed):
        rec = {
            "seed": seed,
            "area": self.area,
            "service": self.service,
            "index": self.index,
            "half_close": self.half_close,
            "tags": sorted(self.tags),
            "note": self.note,
        }
        if self.lambda_event is not None:
            rec["lambda_event_b64"] = base64.b64encode(self.lambda_event).decode("ascii")
        else:
            rec["raw_rust_b64"] = base64.b64encode(self.raw_rust).decode("ascii")
            if self.raw_blood != self.raw_rust:
                rec["raw_blood_b64"] = base64.b64encode(self.raw_blood).decode("ascii")
            if self.frames:
                rec["frames_b64"] = [base64.b64encode(f).decode("ascii") for f in self.frames]
        return rec

    @classmethod
    def from_record(cls, rec):
        if "lambda_event_b64" in rec:
            return cls(
                area=rec["area"],
                service=rec["service"],
                index=rec.get("index", 0),
                lambda_event=base64.b64decode(rec["lambda_event_b64"]),
                tags=rec.get("tags", ()),
                note=rec.get("note", ""),
            )
        raw_rust = base64.b64decode(rec["raw_rust_b64"])
        raw_blood = base64.b64decode(rec["raw_blood_b64"]) if "raw_blood_b64" in rec else raw_rust
        frames = tuple(base64.b64decode(f) for f in rec.get("frames_b64", ()))
        return cls(
            area=rec["area"],
            service=rec["service"],
            index=rec.get("index", 0),
            raw_rust=raw_rust,
            raw_blood=raw_blood,
            frames=frames,
            half_close=rec.get("half_close", False),
            tags=rec.get("tags", ()),
            note=rec.get("note", ""),
        )


def build_raw(method, target, headers, body=b"", version="HTTP/1.1"):
    """Builds raw HTTP/1.1 bytes preserving duplicate headers and exact byte values."""
    if isinstance(method, str):
        method = method.encode("latin-1")
    if isinstance(target, str):
        target = target.encode("latin-1")
    if isinstance(version, str):
        version = version.encode("latin-1")
    if isinstance(body, str):
        body = body.encode("utf-8")
    lines = [method + b" " + target + b" " + version]
    for name, value in headers:
        nb = name.encode("latin-1") if isinstance(name, str) else name
        vb = value.encode("latin-1") if isinstance(value, str) else value
        lines.append(nb + b": " + vb)
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


def mutate_bytes(rng, data, max_edits=3):
    """Applies small random byte edits to `data`."""
    buf = bytearray(data)
    edits = rng.randint(1, max_edits)
    for _ in range(edits):
        op = rng.randrange(5)
        if not buf or op == 0:
            pos = rng.randrange(len(buf) + 1)
            buf.insert(pos, rng.choice((0, 9, 10, 13, 32, 37, 47, 61, 127, 128, 255, rng.randrange(256))))
        elif op == 1:
            pos = rng.randrange(len(buf))
            del buf[pos]
        elif op == 2:
            pos = rng.randrange(len(buf))
            buf[pos] ^= 1 << rng.randrange(8)
        elif op == 3:
            pos = rng.randrange(len(buf))
            buf[pos] = rng.randrange(256)
        else:
            pos = rng.randrange(len(buf) + 1)
            chunk = rng.choice((b"%00", b"%2F", b"%ff", b"%zz", b"..", b"//", b"\r\n", b"\\uD800", b"\xef\xbb\xbf"))
            buf[pos:pos] = chunk
    return bytes(buf)


def mutate_str(rng, text, alphabet=None):
    """Applies 1-2 character edits to `text`."""
    if not text:
        return rng.choice(("a", " ", "%2F", "..", "\x00"))
    op = rng.randrange(5)
    pos = rng.randrange(len(text))
    if op == 0:
        return text[:pos] + text[pos + 1 :]
    if op == 1:
        ch = rng.choice(alphabet) if alphabet else chr(rng.randrange(32, 127))
        return text[:pos] + ch + text[pos + 1 :]
    if op == 2:
        ch = rng.choice(alphabet) if alphabet else chr(rng.randrange(32, 127))
        return text[:pos] + ch + text[pos:]
    if op == 3:
        return text[:pos]
    return text + rng.choice(("A", "=", ".", "/", "%20", " ", "\t"))


# ---- Shared boundary value pools -----------------------------------------------------------

ODD_NUMBERS = (
    "0", "-0", "0.0", "-0.0", "1e0", "1e+0", "1e-0", "0e99999999",
    "127", "128", "-128", "-129",
    "32767", "32768", "-32768", "-32769",
    "2147483647", "2147483648", "-2147483648", "-2147483649",
    "9223372036854775807", "9223372036854775808", "-9223372036854775808", "-9223372036854775809",
    "18446744073709551615", "18446744073709551616",
    "999999999999999999999999999999", "-999999999999999999999999999999",
    "1e308", "1.7976931348623157e308", "1e309", "-1e309", "1e999", "-1e999",
    "1e-308", "5e-324", "1e-325", "1e-999",
    "3.4028235e38", "3.4028236e38", "1e39", "-1e39",
    "10000000000000000", "1e16", "1e-6", "0.000001", "1e-7", "0.0000001",
    "1." + "0" * 400, "1." + "0" * 4000, "1." + "0" * 4000 + "1",
    "1e10000", "1e10001", "1e100000", "1e100001", "1e-100000", "1e-100001",
    "01", "+1", ".5", "1.", "1e", "1e+", "-", "NaN", "Infinity", "-Infinity",
)

SCHEMA_NUMBERS = (
    "0", "-0", "0.0", "-0.0", "1e0", "1e+0", "1e-0", "0e99999999",
    "127", "128", "-128", "-129",
    "32767", "32768", "-32768", "-32769",
    "2147483647", "2147483648", "-2147483648", "-2147483649",
    "9223372036854775807", "9223372036854775808", "-9223372036854775808", "-9223372036854775809",
    "18446744073709551615", "18446744073709551616",
    "999999999999999999999999999999", "-999999999999999999999999999999",
    "1e308", "1.7976931348623157e308", "1e309", "-1e309", "1e400", "1e9999",
    "1e-308", "5e-324", "1e-325", "1e-999",
    "3.4028235e38", "3.4028236e38", "1e39", "-1e39",
    "10000000000000000", "1e16", "1e-6", "0.000001", "1e-7", "0.0000001",
    "1." + "0" * 400, "1." + "0" * 400 + "1", "1." + "0" * 4000,
    "1e" + "1" + "0" * 39, "1e-" + "1" + "0" * 39,
    "01", "+1", ".5", "1.", "1e", "1e+", "-", "NaN", "Infinity", "-Infinity",
)

BAD_UTF8_SEQS = (
    b"\x80", b"\xbf", b"\xc0\xaf", b"\xc1\xbf", b"\xc2",
    b"\xe0\x80\x80", b"\xe0\xa0", b"\xed\xa0\x80", b"\xed\xbf\xbf",
    b"\xf0\x80\x80\x80", b"\xf4\x90\x80\x80", b"\xfe", b"\xff",
)

SURROGATE_ESCAPES = (
    r"\uD800", r"\uDBFF", r"\uDC00", r"\uDFFF",
    r"\uDC00\uD800", r"\uD800\u0041", r"\uD800x", r"\uD83D\uDE00",
    r"\uD83d\uDe00", r"\\uD800", r"\uD8", r"\uD80G", r"\u0000",
)

TIMESTAMPS = (
    "2026-01-02T03:04:05Z",
    "2026-01-02t03:04:05z",
    "2026-01-02 03:04:05Z",
    "2026-01-02T03:04:05+00:00",
    "2026-01-02T03:04:05-00:00",
    "2026-01-02T03:04:05+23:59",
    "2026-01-02T03:04:05-23:59",
    "2026-01-02T03:04:05+24:00",
    "2026-01-02T03:04:05+00:60",
    "2026-06-30T23:59:60Z",
    "2026-06-30T23:59:60.5Z",
    "2026-06-30T23:59:61Z",
    "0000-01-01T00:00:00Z",
    "9999-12-31T23:59:59.999999999Z",
    "9999-12-31T23:59:59.9999999999Z",
    "10000-01-01T00:00:00Z",
    "-0001-01-01T00:00:00Z",
    "2024-02-29T12:00:00Z",
    "2025-02-29T12:00:00Z",
    "2000-02-29T12:00:00Z",
    "1900-02-29T12:00:00Z",
    "2026-01-02T03:04:05.1234567890123456789Z",
    "2026-01-02T03:04:05." + "0" * 60 + "Z",
    "2026-01-02T03:04:05.Z",
    "2026-01-02T03:04:05",
    "2026-13-01T00:00:00Z",
    "2026-00-01T00:00:00Z",
    "2026-01-00T00:00:00Z",
    "2026-01-02T24:00:00Z",
    "2026-01-02T03:04:05Z ",
    " 2026-01-02T03:04:05Z",
    "",
    "yesterday",
)

EPOCH_TIMESTAMPS = (
    "0", "-0", "0.0", "-0.0", "1700000000", "1700000000.123456789",
    "1700000000.1234567890", "1700000000.1234567891",
    "-0.000000001", "-0.0000000001", "-1.5", "-1.000000000",
    "1e9", "1e-9", "1e-10", "0.0000000001e1", "1000000000e-9",
    "253402300799", "253402300800", "-62135596800", "-62135596801",
    "8210298412799", "8334632851199", "8334632851200", "-8334632851200",
    "9223372036854775807", "-9223372036854775808",
    "1e30", "1e2147483647", "1e2147483648", "1e-2147483648", "1e-2147483649",
    "0e99999999", "1." + "0" * 500,
)


# ---- Area 1: http_line ---------------------------------------------------------------------

def has_broken_escape(target_bytes):
    """True when `target_bytes` contains a malformed `%` escape or non-UTF-8 percent byte that
    `pkg/http` rejects before routing (see `wire.KNOWN`)."""
    hex_digits = b"0123456789abcdefABCDEF"
    i = 0
    n = len(target_bytes)
    while i < n:
        if target_bytes[i] == 0x25:  # '%'
            if i + 2 >= n or target_bytes[i + 1] not in hex_digits or target_bytes[i + 2] not in hex_digits:
                return True
            val = int(target_bytes[i + 1 : i + 3], 16)
            if val >= 0x80 or val == 0x00 or val == 0x2F:
                return True
            i += 3
        else:
            i += 1
    return False


def gen_http_line(rng, index, ctx):
    mode = rng.randrange(10)
    if mode < 5:
        service = "weather"
        seeds = (
            ("GET", "/ping"),
            ("GET", "/status"),
            ("HEAD", "/ping"),
            ("OPTIONS", "/ping"),
            ("GET", "/cities"),
            ("GET", "/cities?maxResults=1"),
            ("GET", "/cities?tag=coastal&tag=capital"),
            ("GET", "/cities/c-00000001?at=2026-01-02T03:04:05Z"),
        )
        method, target = rng.choice(seeds)
        headers = [("host", "service.example"), ("connection", "close")]
        body = b""
    elif mode < 8:
        service = "observability"
        method, target = "POST", rng.choice(("/echo?mode=echo&flag", "/echo?mode=other", "/echo?mode=echo"))
        body = b"{}"
        headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT), ("content-length", "2")]
    else:
        service = "shop"
        method, target = rng.choice((
            ("GET", "/things/big"),
            ("GET", "/items?max=1"),
            ("GET", "/items?limit=2&sort=name"),
            ("GET", "/labels/big"),
            ("DELETE", "/items/a?force=true"),
        ))
        headers = [("host", "service.example"), ("connection", "close"), ("crucible-version", rng.choice(("v1", "v2", "v3", "v4")))]
        body = b""

    tags = []
    mut = rng.randrange(10)
    version = "HTTP/1.1"
    if mut == 0:
        # Path segment / dot-segment / slash mutations
        path, sep, query = target.partition("?")
        choice = rng.randrange(8)
        if choice == 0:
            path = "/" + "/".join(["seg"] * rng.choice((1, 5, 15, 16, 17, 24)))
        elif choice == 1:
            path = path + rng.choice(("/", "//", "/.", "/..", "/../ping", "/%2e%2e/ping"))
        elif choice == 2:
            path = "/cities/" + rng.choice(("a%2Fb", "a%2fb", "c%2D00000001", "a%252Fb", "%00", "%20", "a%2fb%2fc", "x" * rng.choice((40, 200, 1024))))
        elif choice == 3:
            path = "/cities/" + rng.choice(("%", "%2", "%zz", "%GG", "%ff", "%c0%af", "%ed%a0%80"))
            tags.append("broken_escape")
        elif choice == 4:
            path = "//" + path.lstrip("/")
        elif choice == 5:
            path = rng.choice(("http://service.example/ping", "*", "ping", "/"))
            if path == "*" and method == "OPTIONS":
                tags.append("options_star")
            elif path in ("*", "ping"):
                tags.append("non_origin_target")
        elif choice == 6:
            path = "/cities/" + "a%2F" * rng.choice((2, 8, 16, 18)) + "end"
        else:
            suf = rng.choice(("#frag", ";v=1", "?"))
            path = "/ping" + suf
            if suf == "#frag":
                tags.append("target_fragment")
        target = f"{path}{sep}{query}" if sep else path
    elif mut == 1:
        # Query parameter combinations and escapes
        path, _, query = target.partition("?")
        extra = rng.choice((
            "maxResults=1&maxResults=2",
            "maxResults=0",
            "maxResults=-1",
            "maxResults=%2B1",
            "maxResults=2147483648",
            "maxResults=99999999999999999999",
            "tag=a+b&tag=%26&tag=%3D",
            "tag=&tag=ok",
            "mode=other&mode=echo&flag",
            "mode=oth%65r&flag=",
            "mode=echo&flag=1&ignored=x",
            "a=1&" * rng.choice((10, 60, 150)) + "flag",
            "=",
            "&&&",
            "k=%00",
            "k=%ff",
            "k=%2",
            "k=%GG",
            "at=2026-01-02T03:04:05%2B02:00",
            "force=TRUE",
            "force=1",
            "force=",
        ))
        if "%2" == extra[-2:] or "%GG" in extra:
            tags.append("broken_escape")
        target = f"{path}?{query}&{extra}" if query else f"{path}?{extra}"
    elif mut == 2:
        # Method mutations
        method = rng.choice(("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE", "CONNECT", "QUERY", "get", "Post"))
        if method == "HEAD":
            tags.append("head")
        if method == "CONNECT" or (method == "TRACE" and body):
            tags.append("invalid_connect_trace")
        elif method in ("TRACE", "QUERY", "get", "Post"):
            tags.append("unknown_method")
    elif mut == 3:
        # Long paths / queries (both below and above 8 KiB)
        path = target.split("?")[0]
        length = rng.choice((512, 2048, 4096, 7800, 8192, 9000))
        if length >= 8192:
            tags.append("long_request_line")
        target = f"{path}?pad=" + "a" * length
    elif mut == 4:
        # Percent-encoding valid characters in literal path
        path, sep, query = target.partition("?")
        if len(path) > 2:
            pos = rng.randrange(1, len(path))
            ch = path[pos]
            if ch != "/":
                path = path[:pos] + f"%{ord(ch):02X}" + path[pos + 1 :]
        target = f"{path}{sep}{query}" if sep else path
    elif mut == 5:
        # HTTP version variations
        version = rng.choice(("HTTP/1.1", "HTTP/1.0", "HTTP/1.2", "HTTP/2.0"))
        if version == "HTTP/1.0":
            tags.append("http10_conn_close")
        elif version == "HTTP/2.0":
            tags.append("http2_on_h1")
    elif mut == 6:
        # Raw byte mutation on target
        tb = mutate_bytes(rng, target.encode("latin-1"), max_edits=1)
        if b"\r" not in tb and b"\n" not in tb and b" " not in tb:
            target = tb
            if has_broken_escape(tb):
                tags.append("broken_escape")
            if not tb.startswith(b"/"):
                tags.append("non_origin_target")
            elif any(c < 0x21 or c > 0x7E or c in b'"<>\\^`{|}#[]' for c in tb):
                tags.append("invalid_target_bytes")
    elif mut == 7:
        # Invoke URL path mutations
        service = "weather"
        op = rng.choice(("GetCity", "getcity", "Ping", "UnknownOp", "GetCity%20", "", "a/b"))
        method = rng.choice(("POST", "GET", "PUT"))
        target = f"/service/Weather/operation/{op}"
        body = b'{"cityId":"nope"}' if method != "GET" else b""
        headers = [("host", "service.example"), ("connection", "close")]
        if body:
            headers += [("content-type", JSON_CT), ("content-length", str(len(body)))]
    elif mut == 8:
        # Duplicate query params with mixed encoding
        service = "observability"
        q = rng.choice((
            "mode=echo&flag&flag",
            "mode=echo&flag=0",
            "mode=echo&flag=%61",
            "%6dode=echo&flag",
            "mode=echo&%66lag",
            "mode=echo&flag#tail",
        ))
        if "#tail" in q:
            tags.append("target_fragment")
        method, target, body = "POST", f"/echo?{q}", b"{}"
        headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT), ("content-length", "2")]
    else:
        # Valid seed with case-flipped path
        path, sep, query = target.partition("?")
        target = f"{path.upper()}{sep}{query}" if sep else path.upper()

    if method == "HEAD":
        tags.append("head")
    raw = build_raw(method, target, headers, body, version)
    return Case("http_line", service, index, raw, tags=tags, note=f"mut={mut}")


# ---- Area 2: headers -----------------------------------------------------------------------

def gen_headers(rng, index, ctx):
    pick = rng.randrange(4)
    if pick == 0:
        service = "weather"
        method, target, body = rng.choice((
            ("GET", "/ping", b""),
            ("GET", "/status", b""),
            ("POST", "/service/Weather/operation/GetCity", b'{"cityId":"nope"}'),
        ))
        headers = [("host", "service.example"), ("connection", "close")]
        if body:
            headers += [("content-type", JSON_CT), ("content-length", str(len(body)))]
    elif pick == 1:
        service = "shop"
        method, target, body = "GET", rng.choice(("/things/big", "/labels/big", "/items?max=1")), b""
        headers = [("host", "service.example"), ("connection", "close"), ("crucible-version", rng.choice(("v1", "v2", "v3", "v4")))]
    elif pick == 2:
        service = "observability"
        method, target, body = "POST", "/echo?mode=echo&flag", b"{}"
        headers = [("host", "service.example"), ("connection", "close"), ("content-type", JSON_CT), ("content-length", "2")]
    else:
        service = "mcp-browser"
        if rng.randrange(2) == 0:
            method, target = "OPTIONS", "/mcp"
            body = b""
            headers = [
                ("host", "api.example"),
                ("connection", "close"),
                ("origin", "https://agent.example"),
                ("access-control-request-method", "POST"),
                ("access-control-request-headers", "content-type"),
            ]
        else:
            method, target = "POST", "/mcp"
            body = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
            headers = [
                ("host", "api.example"),
                ("connection", "close"),
                ("origin", "https://agent.example"),
                ("authorization", "Bearer allowed"),
                ("accept", "application/json, text/event-stream"),
                ("mcp-protocol-version", "2025-06-18"),
                ("content-type", JSON_CT),
                ("content-length", str(len(body))),
            ]

    tags = []
    mut = rng.randrange(10)
    if mut == 0:
        # Duplicate headers (same or different values)
        if service == "shop":
            headers.append(("Crucible-Version", rng.choice(("v1", "v2", "v4", "v9", ""))))
        elif service == "mcp-browser" and method == "POST":
            headers.append(rng.choice((
                ("Content-Type", "text/plain"),
                ("Content-Type", JSON_CT),
                ("MCP-Protocol-Version", "2025-03-26"),
                ("Origin", "https://other.example"),
                ("Accept", "text/html"),
            )))
        else:
            headers.append(rng.choice((
                ("X-Request-Id", "req-2"),
                ("Accept", "application/json"),
                ("Accept", "text/html"),
                ("Content-Type", "text/plain"),
                ("X-Expected-Revision", "1"),
            )))
            headers.append(("X-Expected-Revision", "2"))
    elif mut == 1:
        # OWS and non-ASCII whitespace around values
        ws = rng.choice((b" ", b"\t", b"  \t ", b"\xc2\xa0", b"\x0b", b"\x0c"))
        if ws in (b"\x0b", b"\x0c"):
            tags.append("header_ctl")
        headers.append((b"x-request-id", ws + b"req-1" + ws))
        if service == "shop":
            headers = [(k, ws + v.encode("latin-1") + ws if k == "crucible-version" else v) for k, v in headers]
    elif mut == 2:
        # Many headers (`pkg/http` caps at 32 headers with 431; hyper caps at 100)
        count = rng.choice((20, 64, 100, 140))
        for i in range(count):
            headers.append((f"x-fuzz-{i}", f"v{i}"))
        if len(headers) > 100:
            tags.append("over_100_headers")
        elif len(headers) > 32:
            tags.append("over_32_headers")
    elif mut == 3:
        # Header size boundary around 4 KiB / 8 KiB
        size = rng.choice((128, 1024, 4096, 7800, 8192, 9000))
        if size >= 8192:
            tags.append("large_header")
        headers.append((rng.choice(("x-request-id", "x-pad", "accept")), "x" * size))
    elif mut == 4:
        # Host header edge cases
        host_val = rng.choice(("", "service.example:80", "service.example:65535", "service.example:99999", "[::1]:8080", "a b", None))
        if host_val == "":
            tags.append("empty_host")
        if host_val is None:
            headers = [(k, v) for k, v in headers if k != "host"]
            tags.append("missing_host")
        else:
            headers = [(k, host_val if k == "host" else v) for k, v in headers]
            if host_val in ("a b", "service.example:99999"):
                tags.append("bad_host_authority")
            if rng.randrange(3) == 0:
                headers.append(("host", "other.example"))
                tags.append("dup_host")
    elif mut == 5:
        # CORS Access-Control-Request-Headers edge cases
        if service == "mcp-browser" and method == "OPTIONS":
            acrh = rng.choice(("", ",", "content-type,", ",content-type", "content-type,,authorization", " , ", "x-a, x-b", "CONTENT-TYPE"))
            headers = [(k, acrh if k == "access-control-request-headers" else v) for k, v in headers]
        else:
            headers.append(("origin", rng.choice(("null", "", "https://service.example", "http://127.0.0.1"))))
    elif mut == 6:
        # Content-Type parameter edge cases
        ct = rng.choice((
            "application/json",
            "APPLICATION/JSON",
            "application/json; charset=utf-8",
            "application/json; charset=UTF-16",
            "application/json; boundary=x",
            "application/problem+json",
            "text/plain",
            "",
            "application/json;",
            ";charset=utf-8",
        ))
        headers = [(k, v) for k, v in headers if k.lower() != "content-type"]
        headers.append(("content-type", ct))
    elif mut == 7:
        # Accept header edge cases
        acc = rng.choice(("*/*", "application/*", "application/json;q=0.5", "application/json;q=0", "text/html, application/json", "text/html", ""))
        headers.append(("accept", acc))
    elif mut == 8:
        # X-Request-Id edge cases (length, control chars, non-ASCII)
        rid = rng.choice((b"", b"a", b"x" * 128, b"x" * 129, b"a\tb", b"a b", b"a\x7fb", b"a\xc3\xa9b", b"req-ok-1"))
        if b"\x7f" in rid:
            tags.append("header_del")
        headers.append((b"x-request-id", rid))
    else:
        # Expect / Connection / custom casing
        added = rng.choice((
            ("Expect", "100-continue"),
            ("Expect", "unknown-expect"),
            ("Connection", "keep-alive, close"),
            ("X_Under_Score", "val"),
        ))
        headers.append(added)
        if added == ("Expect", "100-continue"):
            tags.append("expect_100")
        elif added == ("Expect", "unknown-expect"):
            tags.append("unknown_expect")
        elif added == ("Connection", "keep-alive, close"):
            tags.append("dup_conn_close")

    raw = build_raw(method, target, headers, body)
    return Case("headers", service, index, raw, tags=tags, note=f"mut={mut}")


# ---- Area 3: framing -----------------------------------------------------------------------

def chunk_encode(body, splits, ext="", trailers=(), upper=False, leading_zeros=0):
    out = bytearray()
    pos = 0
    for sz in splits:
        part = body[pos : pos + sz]
        if not part:
            continue
        pos += len(part)
        hx = f"{len(part):X}" if upper else f"{len(part):x}"
        if leading_zeros:
            hx = "0" * leading_zeros + hx
        out.extend(f"{hx}{ext}\r\n".encode("ascii"))
        out.extend(part)
        out.extend(b"\r\n")
    if pos < len(body):
        part = body[pos:]
        hx = f"{len(part):X}" if upper else f"{len(part):x}"
        out.extend(f"{hx}\r\n".encode("ascii"))
        out.extend(part)
        out.extend(b"\r\n")
    out.extend(b"0\r\n")
    for k, v in trailers:
        out.extend(f"{k}: {v}\r\n".encode("latin-1"))
    out.extend(b"\r\n")
    return bytes(out)


def gen_framing(rng, index, ctx):
    seed_pick = rng.randrange(4)
    if seed_pick == 0:
        service, method, target = "weather", "POST", "/service/Weather/operation/GetCity"
        body, ct = b'{"cityId":"nope"}', JSON_CT
    elif seed_pick == 1:
        service, method, target = "weather", "PUT", "/cities/nope/photo"
        body, ct = b"\xff\xd8raw-photo-bytes", "image/jpeg"
    elif seed_pick == 2:
        service, method, target = "observability", "POST", "/echo?mode=echo&flag"
        body, ct = b'{"profile":{"name":"a","password":"b"}}', JSON_CT
    else:
        service, method, target = "weather", "POST", rng.choice(("/mcp", "/nowhere"))
        body, ct = b'{"jsonrpc":"2.0","id":1,"method":"ping"}', JSON_CT

    base = [("host", "service.example"), ("connection", "close"), ("content-type", ct)]
    if target == "/mcp":
        base += [("accept", "application/json, text/event-stream"), ("mcp-protocol-version", "2025-06-18")]

    mut = rng.randrange(10)
    half_close = False
    tags = []
    if mut == 0:
        # Valid chunked encoding with splits, extensions, trailers, uppercase/leading-zero hex
        n = max(1, len(body))
        splits = [rng.randint(1, max(1, n // 2)) for _ in range(rng.randint(1, 5))]
        ext = rng.choice(("", ";ext=1", ";foo"))
        trailers = () if rng.randrange(2) else (("X-Trailer", "done"),)
        chunked = chunk_encode(body, splits, ext=ext, trailers=trailers, upper=bool(rng.randrange(2)), leading_zeros=rng.choice((0, 0, 4)))
        headers = base + [("transfer-encoding", rng.choice(("chunked", "CHUNKED", "Chunked")))]
        raw = build_raw(method, target, headers, chunked)
    elif mut == 1:
        # Both Content-Length and Transfer-Encoding (RFC 9112 §6.3 forbids both)
        chunked = chunk_encode(body, [len(body)])
        cl = rng.choice((str(len(body)), str(len(chunked)), "0", "999"))
        if rng.randrange(2):
            headers = base + [("content-length", cl), ("transfer-encoding", "chunked")]
        else:
            headers = base + [("transfer-encoding", "chunked"), ("content-length", cl)]
        raw = build_raw(method, target, headers, chunked if rng.randrange(2) else body)
        tags.append("te_and_cl")
    elif mut == 2:
        # Duplicate Content-Length (same or conflicting)
        cl1 = str(len(body))
        cl2 = rng.choice((cl1, str(len(body) + 1), "0", "999"))
        if rng.randrange(2):
            headers = base + [("content-length", cl1), ("content-length", cl2)]
            if cl1 != cl2:
                tags.append("dup_or_list_cl")
        else:
            headers = base + [("content-length", f"{cl1}, {cl2}")]
            tags.append("dup_or_list_cl")
        raw = build_raw(method, target, headers, body)
    elif mut == 3:
        # Malformed Content-Length values
        cl = rng.choice(("-1", "+5", "00" + str(len(body)), "abc", "", " 5 ", "99999999999999999999999", "18446744073709551616"))
        headers = base + [("content-length", cl)]
        raw = build_raw(method, target, headers, body)
        if cl not in ("00" + str(len(body)), " 5 "):
            tags.append("malformed_cl")
    elif mut == 4:
        # Truncated body (Content-Length > actual bytes sent)
        extra = rng.choice((1, 10, 1000))
        headers = base + [("content-length", str(len(body) + extra))]
        raw = build_raw(method, target, headers, body[: max(0, len(body) - rng.randint(0, len(body)))])
        half_close = True
        tags.append("truncated_cl")
    elif mut == 5:
        # Oversized Content-Length against body limits (4 KiB photo vs 1 MiB JSON)
        declared = rng.choice((4096, 4097, 65536, 1048576, 1048577, 10_000_000))
        headers = base + [("content-length", str(declared))]
        send_body = b"x" * declared if declared <= 4097 else b"x" * 64
        raw = build_raw(method, target, headers, send_body)
        half_close = len(send_body) < declared
        if half_close:
            tags.append("truncated_cl")
    elif mut == 6:
        # Malformed chunked framing
        bad_chunk = rng.choice((
            b"zz\r\nhello\r\n0\r\n\r\n",
            b"-1\r\n0\r\n\r\n",
            b"ffffffffffffffff\r\nabc\r\n0\r\n\r\n",
            b"5\r\nhi",
            b"5\r\nhelloXX0\r\n\r\n",
            b"0\r\n",
            b"1\r\na\r\n",
        ))
        headers = base + [("transfer-encoding", "chunked")]
        raw = build_raw(method, target, headers, bad_chunk)
        half_close = True
        if bad_chunk.startswith(b"ffffffffffffffff"):
            tags.append("chunk_overflow")
        elif bad_chunk in (b"5\r\nhi", b"0\r\n", b"1\r\na\r\n"):
            tags.append("truncated_chunked")
        else:
            tags.append("malformed_chunk")
    elif mut == 7:
        # Unusual Transfer-Encoding values
        te = rng.choice(("gzip, chunked", "chunked, chunked", "identity", "chunked, identity", "deflate", "bogus", ""))
        chunked = chunk_encode(body, [len(body)])
        headers = base + [("transfer-encoding", te)]
        raw = build_raw(method, target, headers, chunked)
        if te == "gzip, chunked":
            tags.append("unsupported_te")
        else:
            tags.append("invalid_te")
    elif mut == 8:
        # Missing Content-Length on POST/PUT with empty or non-empty body (both treat as 0-byte body)
        headers = base
        sent = b"" if rng.randrange(2) else body
        raw = build_raw(method, target, headers, sent)
    else:
        # Content-Length: 0 with trailing bytes or valid zero-length body (both read 0-byte body)
        headers = base + [("content-length", "0")]
        sent = b"" if rng.randrange(2) else body
        raw = build_raw(method, target, headers, sent)

    return Case("framing", service, index, raw, half_close=half_close, tags=tags, note=f"mut={mut}")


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


# ---- Area 6: page_tokens -------------------------------------------------------------------

def mutate_token_pair(rng, rust_tok, blood_tok):
    """Applies the same structural mutation to each server's own sealed token."""
    op = rng.randrange(10)
    if op == 0:
        # Flip one character at the same relative index
        n = min(len(rust_tok), len(blood_tok))
        pos = rng.randrange(max(1, n))
        flip = lambda t: t[:pos] + ("B" if t[pos] == "A" else "A") + t[pos + 1 :]
        return flip(rust_tok), flip(blood_tok)
    if op == 1:
        # Truncate to same length
        cut = rng.randrange(0, min(len(rust_tok), len(blood_tok)))
        return rust_tok[:cut], blood_tok[:cut]
    if op == 2:
        # Append suffix
        suf = rng.choice(("A", "=", "==", ".extra", "%00", "%20"))
        return rust_tok + suf, blood_tok + suf
    if op == 3:
        # Mutate prefix version or key id
        pfx = rng.choice(("p0.", "p2.", "p99.", "p1.k0.", "p1.k99.", "p1..", "..", ""))
        swap = lambda t: pfx + t.split(".", 2)[-1]
        return swap(rust_tok), swap(blood_tok)
    if op == 4:
        # Cross-server token swap (both servers must reject the other's sealed token)
        return blood_tok, rust_tok
    if op == 5:
        # Invalid base64url characters
        bad = rng.choice(("+", "/", "=", "!", "*", "%20"))
        ins = lambda t: t[:10] + bad + t[11:]
        return ins(rust_tok), ins(blood_tok)
    if op == 6:
        # Oversized token
        big = "p1.k1." + "A" * rng.choice((512, 2048, 4096))
        return big, big
    if op == 7:
        # Empty or junk
        junk = rng.choice(("", "garbage", "p1", "p1.k1", "p1.k1.", "p1.k1.A", "p1.k1.AAAA"))
        return junk, junk
    if op == 8:
        # Valid token unchanged (re-verify filters/callers/tenants mismatch)
        return rust_tok, blood_tok
    # Swap dots
    return rust_tok.replace(".", "-"), blood_tok.replace(".", "-")


def gen_page_tokens(rng, index, ctx):
    if rng.randrange(2) == 0:
        service = "pages"
        rtok, btok = ctx["pages_tokens"]
        r_mut, b_mut = mutate_token_pair(rng, rtok, btok)
        caller = rng.choice(("alice", "alice", "bob", None))
        tenant = rng.choice((None, None, "t-a", "t-b"))
        size = rng.choice(("1", "2", "0", "-1", "99999999999", "x", None))
        extra_tag = rng.choice((None, None, "Oslo", "Riga"))
        dup_tok = rng.randrange(6) == 0

        def make(tok):
            params = []
            if size is not None:
                params.append(f"maxResults={size}")
            if extra_tag is not None:
                params.append(f"tag={extra_tag}")
            params.append(f"nextToken={tok}")
            if dup_tok:
                params.append(f"nextToken={tok}")
            hdrs = [("host", "service.example"), ("connection", "close")]
            if caller is not None:
                hdrs.append(("x-caller", caller))
            if tenant is not None:
                hdrs.append(("x-tenant", tenant))
            return build_raw("GET", "/cities?" + "&".join(params), hdrs)

        return Case("page_tokens", service, index, make(r_mut), make(b_mut), note="pages")

    service = "pages-versions"
    release = rng.choice(("v1", "v2"))
    path = rng.choice(("/things", "/tags"))
    param = "token" if path == "/tags" else ("nextToken" if release == "v1" else "pageToken")
    rtok, btok = ctx["pages_versions_tokens"][(path, release)]
    r_mut, b_mut = mutate_token_pair(rng, rtok, btok)
    other_path = rng.randrange(6) == 0
    if other_path:
        path = "/tags" if path == "/things" else "/things"
        param = "token" if path == "/tags" else ("nextToken" if release == "v1" else "pageToken")
    prefix = rng.choice((None, None, "a", "b"))
    limit = rng.choice((None, None, "0", "1", "2147483648"))

    def make_v(tok):
        params = [f"{param}={tok}"]
        if prefix is not None:
            params.append(f"prefix={prefix}")
        if limit is not None:
            params.append(f"{'maxResults' if path == '/things' else 'limit'}={limit}")
        return build_raw(
            "GET",
            f"{path}?" + "&".join(params),
            [("host", "service.example"), ("connection", "close"), ("crucible-version", release)],
        )

    return Case("page_tokens", service, index, make_v(r_mut), make_v(b_mut), note=f"pages-versions {release}")


# ---- Area 7: auth --------------------------------------------------------------------------

def build_auth_pool():
    """Pre-mints signed JWTs (normal + odd claims) once per run via `E2E_ISSUER`."""
    url = os.environ["E2E_ISSUER"]
    pool = []
    # Valid baselines
    pool.append(("valid_rsa_id", test_cases.minted("rsa"), ()))
    pool.append(("valid_ec_id", test_cases.minted("ec"), ()))
    pool.append(("valid_rsa_access", test_cases.minted("rsa", "access"), ()))
    pool.append(("valid_ec_mcp", test_cases.minted("ec", "access", aud="https://api.example.com/mcp", scope="weather/mcp"), ()))
    # Odd claim values
    odd_claims = (
        ("exp", 0, ()),
        ("exp", 1, ()),
        ("exp", -1, ()),
        ("exp", 1.5, ()),
        ("exp", 2**53, ()),
        ("exp", 2**63 - 1, ()),
        ("exp", 2**64 - 1, ()),
        ("exp", 2**64, ()),
        ("exp", "9999999999", ()),
        ("exp", None, ()),
        ("nbf", 0, ()),
        ("nbf", -1, ()),
        ("nbf", 1.5, ()),
        ("nbf", 9999999999, ()),
        ("nbf", 2**64 - 1, ()),
        ("nbf", 2**64, ()),
        ("nbf", "1", ()),
        ("iat", 0, ()),
        ("iat", 1.5, ()),
        ("iat", 1.999999, ()),
        ("iat", -1, ("future_iat",)),
        ("iat", "0", ("future_iat",)),
        ("iat", None, ("future_iat",)),
        ("iat", 9999999999, ("future_iat",)),
        ("iat", 1e20, ("future_iat",)),
        ("iat", 1e30, ("future_iat",)),
        ("iat", 1e308, ("future_iat",)),
        ("sub", "", ()),
        ("sub", 42, ()),
        ("sub", None, ()),
        ("sub", 'a","b', ()),
        ("sub", "x" * 512, ()),
        ("iss", "", ()),
        ("iss", f"{url}/rsa/", ()),
        ("iss", "https://wrong.example", ()),
        ("iss", 123, ()),
        ("aud", "", ()),
        ("aud", [], ()),
        ("aud", ["client", 1], ()),
        ("aud", ["client", "other"], ()),
        ("aud", {"nested": "client"}, ()),
        ("scope", "", ()),
        ("scope", "   ", ()),
        ("scope", ["read"], ()),
        ("scope", 7, ()),
        ("roles", ["admin", 1], ()),
        ("roles", "admin", ()),
        ("token_use", "access", ()),
        ("token_use", "", ()),
        ("client_id", "", ()),
        ("client_id", 123, ()),
    )
    for name, val, tags in odd_claims:
        pool.append((f"claim_{name}_{str(val)[:16]}", test_cases.minted("rsa", **{name: val}), tags))
    # Deeply nested extra claim inside a valid signed JWT
    deep = 0
    for _ in range(120):
        deep = [deep]
    pool.append(("claim_deep_120", test_cases.minted("rsa", extra=deep), ()))
    # Unknown kid & mismatched issuer
    pool.append(("unknown_kid", test_cases.minted("rsa", kid="rsa-unknown"), ()))
    pool.append(("long_kid", test_cases.minted("rsa", kid="k" * 300), ()))
    return pool


def mutate_jwt(rng, token):
    parts = token.split(".")
    if len(parts) != 3:
        return token
    h, p, s = parts
    op = rng.randrange(10)
    if op == 0:
        return f"{h}.{p}"
    if op == 1:
        return f"{h}.{p}.{s}.extra"
    if op == 2:
        return f"{h}.{p}."
    if op == 3:
        return f"{h}==.{p}==.{s}=="
    if op == 4:
        bad_h = base64.urlsafe_b64encode(rng.choice((
            b'{"alg":"none","typ":"JWT"}',
            b'{"alg":"HS256","typ":"JWT","kid":"rsa-1"}',
            b'{"alg":"RS256","kid":123}',
            b'{"alg":"RS256","crit":["exp"]}',
            b'{"alg":"RS256","jku":"http://127.0.0.1/jwks"}',
            b"{bad",
            b"[]",
        ))).decode().rstrip("=")
        return f"{bad_h}.{p}.{s}"
    if op == 5:
        bad_p = base64.urlsafe_b64encode(rng.choice((
            b'{"iss":"x","sub":"y","exp":9999999999,"iat":1e400}',
            b'{"iss":"x","sub":"y","exp":9999999999,"exp":1}',
            b"{bad",
            b"null",
            b"\xff\xfe",
        ))).decode().rstrip("=")
        return f"{h}.{bad_p}.{s}"
    if op == 6:
        return f"{h}.{p}.{mutate_str(rng, s)}"
    if op == 7:
        return f"{mutate_str(rng, h)}.{p}.{s}"
    if op == 8:
        return rng.choice(("..", "a..c", ".", "", "a" * 4096, "a" * 9000))
    return f"{h}.{mutate_str(rng, p)}.{s}"


def gen_auth(rng, index, ctx):
    pool = ctx["auth_pool"]
    pick = rng.randrange(4)
    tags = []
    if pick == 0:
        service = "auth"
        path = rng.choice(("/protected", "/public", "/bearer"))
        label, tok, ttags = rng.choice(pool)
        if path != "/public":
            tags.extend(ttags)
        if rng.randrange(2) == 0:
            tok = mutate_jwt(rng, tok)
        if len(tok) > 8000:
            tags.append("large_header")
        scheme = rng.choice(("Bearer ", "Bearer ", "bearer ", "BEARER ", "Bearer  ", "Basic ", ""))
        hdrs = [("host", "service.example"), ("connection", "close"), ("authorization", f"{scheme}{tok}")]
        if rng.randrange(8) == 0:
            hdrs.append(("authorization", f"Bearer {pool[0][1]}"))
        raw = build_raw("GET", path, hdrs)
        return Case("auth", service, index, raw, tags=tags, note=label)

    if pick == 1:
        service = "auth-headers"
        t1 = pool[0][1]
        label2, t2, ttags2 = rng.choice(pool)
        if rng.randrange(2):
            t2 = mutate_jwt(rng, t2)
        h1 = rng.choice((f"Bearer {t1}", f"Bearer {t2}", "", "Bearer bad", t1, None))
        h2 = rng.choice((f"Bearer {t1}", f"Bearer {t2}", "Basic dGVzdA==", "", None))
        if h1 == f"Bearer {t2}" or h2 == f"Bearer {t2}":
            tags.extend(ttags2)
        if (h1 is not None and len(h1) > 8000) or (h2 is not None and len(h2) > 8000):
            tags.append("large_header")
        hdrs = [("host", "service.example"), ("connection", "close")]
        if h1 is not None:
            hdrs.append(("x-leyline-authorization", h1))
        if h2 is not None:
            hdrs.append(("authorization", h2))
        raw = build_raw("GET", "/protected", hdrs)
        return Case("auth", service, index, raw, tags=tags, note=f"auth-headers {label2}")

    if pick == 2:
        service = "auth-keys"
        path = rng.choice(("/bearer", "/protected", "/public"))
        key = rng.choice((
            "pgn_e2e_0123456789",
            "pgn_e2e_forged",
            "pgn_e2e_revoked",
            "pgn_",
            "pgx_e2e_0123456789",
            "pgn_e2e 0123456789",
            "pgn_" + "a" * rng.choice((64, 512, 2000, 8200)),
            mutate_str(rng, "pgn_e2e_0123456789"),
            pool[1][1],
            "",
        ))
        if len(key) > 8000:
            tags.append("large_header")
        scheme = rng.choice(("Bearer ", "Bearer ", "bearer ", "", "Basic "))
        hdrs = [("host", "service.example"), ("connection", "close"), ("authorization", f"{scheme}{key}")]
        if rng.randrange(6) == 0:
            hdrs.append(("authorization", "Bearer pgn_e2e_0123456789"))
        raw = build_raw("GET", path, hdrs)
        return Case("auth", service, index, raw, tags=tags, note="auth-keys")

    service = "mcp-tokens"
    label, tok, ttags = rng.choice(pool)
    tags.extend(ttags)
    if rng.randrange(2):
        tok = mutate_jwt(rng, tok)
    if len(tok) > 8000:
        tags.append("large_header")
    body = rng.choice((
        b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"Ping","arguments":{}}}',
    ))
    hdrs = [
        ("host", "service.example"),
        ("connection", "close"),
        ("content-type", JSON_CT),
        ("accept", "application/json, text/event-stream"),
        ("mcp-protocol-version", "2025-06-18"),
        ("authorization", f"Bearer {tok}"),
        ("content-length", str(len(body))),
    ]
    raw = build_raw("POST", "/mcp", hdrs, body)
    return Case("auth", service, index, raw, tags=tags, note=f"mcp-tokens {label}")


# ---- Area 8: oauth -------------------------------------------------------------------------

REDIRECT_SEEDS = (
    "https://client.example/callback",
    "http://127.0.0.1:8787/callback",
    "http://127.0.0.1/callback",
    "http://127.0.0.2/callback",
    "http://[::1]:8787/callback",
    "http://[::ffff:127.0.0.1]/callback",
    "http://localhost:8787/callback",
    "http://localhost/callback",
    "http://0.0.0.0:8787/callback",
    "http://2130706433/callback",
    "http://0x7f000001/callback",
    "https://localhost/callback",
    "https://127.0.0.1/callback",
    "https://client.example/callback#frag",
    "https://user:pass@client.example/callback",
    "https://client.example:0/callback",
    "https://client.example:65535/callback",
    "https://client.example:65536/callback",
    "https://client.example:99999999999/callback",
    "https://client.example./callback",
    "https://..client.example/callback",
    "https://xn--bcher-kva.example/cb",
    "https://xn--invalid---punycode.example/cb",
    "https://b\u00fccher.example/cb",
    "cursor://anysphere.cursor-mcp/oauth/callback",
    "cursor://anysphere.cursor-mcp/oauth/callback/",
    "cursor://anysphere.cursor-mcp/x/../oauth/callback",
    "ftp://client.example/callback",
    "data:text/plain,callback",
    "custom-app:/callback",
    "http://[::1/callback",
    "",
)


def mutate_redirect(rng):
    uri = rng.choice(REDIRECT_SEEDS)
    if rng.randrange(2) == 0:
        folded = "\u0430\u0435\u200b\u3002\uff0f\u0130\u212a"
        at = rng.randrange(len(uri) + 1)
        add = rng.choice(("./:?#%@\\[]", "%2e", "%2F", "//", "/../", "/./", "%00", " ", "\t", rng.choice(folded)))
        op = rng.randrange(4)
        if op == 0:
            uri = uri[:at] + add + uri[at:]
        elif op == 1 and uri:
            uri = uri[:at] + uri[at + 1 :]
        elif op == 2:
            uri = uri[:at] + uri[at : at + 1].swapcase() + uri[at + 1 :]
        else:
            uri = uri[:at] + add + uri[at + 1 :]
        # Avoid `^` which Rust's older url crate parses differently (see test_cases.py).
        uri = uri.replace("^", "")
    return uri


def gen_oauth(rng, index, ctx):
    service = "mcp-clients"
    r_client, b_client = ctx["oauth_clients"]
    at = [("host", "api.example.com"), ("connection", "close"), ("origin", "https://client.example")]
    sub = rng.randrange(5)
    tags = []

    if sub == 0:
        # Client registration metadata mutations (keep most invalid so MemoryOAuthStore stays bounded)
        uri = mutate_redirect(rng)
        choice = rng.randrange(6)
        if choice == 0:
            body = json.dumps({"redirect_uris": [uri], "token_endpoint_auth_method": rng.choice(("client_secret_basic", "invalid", None, "none"))}).encode()
        elif choice == 1:
            body = json.dumps({
                "redirect_uris": [uri] * rng.choice((0, 1, 11)),
                "grant_types": rng.choice(([], ["implicit"], ["authorization_code", 1], "authorization_code")),
                "response_types": rng.choice(([], ["token"], "code")),
            }).encode()
        elif choice == 2:
            body = json.dumps({"redirect_uris": [uri], "client_name": "n" * rng.choice((0, 256, 2000)), "token_endpoint_auth_method": "bad"}).encode()
        elif choice == 3:
            body = rng.choice((b"{", b"[]", b"null", b"", b'{"redirect_uris":["a"],"redirect_uris":["b"]}', b'{"redirect_uris":' + b"[" * 140 + b"]" * 140 + b"}"))
        elif choice == 4:
            body = b'{"redirect_uris":["https://client.example/' + rng.choice(BAD_UTF8_SEQS) + b'"]}'
        else:
            # Test metadata with unusual fields + invalid auth method
            body = json.dumps({"redirect_uris": [uri], "jwks_uri": uri, "token_endpoint_auth_methods_supported": rng.choice(([], ["bad"], "none"))}).encode()
        hdrs = at + [("content-type", rng.choice((JSON_CT, f"{JSON_CT}; charset=utf-8", "text/plain"))), ("content-length", str(len(body)))]
        raw = build_raw("POST", "/oauth/register", hdrs, body)
        return Case("oauth", service, index, raw, tags=tags, note=f"register choice={choice}")

    if sub == 1:
        # Authorization endpoint query & redirect URI mutations
        uri = mutate_redirect(rng)
        challenge = rng.choice(("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", "short", "a" * 200, "bad+char/="))
        method = rng.choice(("S256", "plain", "none", ""))
        state = rng.choice(("st-1", "", "x" * 1025, "a&b=c"))
        scope = rng.choice(("weather/mcp", "", "unknown", "weather/mcp extra"))
        resp_type = rng.choice(("code", "token", "", "code token"))
        extra = rng.choice(("", "&state=dup", "&response_mode=fragment", "&response_mode=query", "&extra=1", "&extra=%FF"))

        use_mode = rng.randrange(5)
        def make_auth_det(cid):
            c = cid if use_mode < 2 else ("dcr_unknown", "https://client.example/native", "")[use_mode - 2]
            q = urllib.parse.urlencode({
                "response_type": resp_type,
                "client_id": c,
                "redirect_uri": uri,
                "scope": scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": method,
                "resource": "https://api.example.com/mcp",
            }) + extra
            return build_raw("GET", f"/oauth/authorize?{q}", [("host", "api.example.com"), ("connection", "close")])

        return Case("oauth", service, index, make_auth_det(r_client), make_auth_det(b_client), tags=tags, note="authorize")

    if sub == 2:
        # Token endpoint form & PKCE & Basic auth mutations
        form = rng.choice((
            "grant_type=authorization_code&code=oac_none&client_id=dcr_none&redirect_uri=https://client.example/callback&code_verifier=" + "a" * rng.choice((42, 43, 128, 129)),
            "grant_type=authorization_code&code=oac_none&code_verifier=bad!char@here",
            "grant_type=refresh_token&refresh_token=ort_none&client_id=dcr_none",
            "grant_type=password&username=a&password=b",
            "grant_type=refresh_token&grant%5ftype=authorization_code",
            "grant_type=authorization_code&code=%FF",
            "grant_type=&code=",
            "=",
            "",
            "&".join(f"k{i}=v{i}" for i in range(rng.choice((10, 80, 200)))),
            "grant_type=authorization_code&pad=" + "x" * rng.choice((1024, 16385)),
        )).encode()
        hdrs = at + [
            ("content-type", rng.choice((test_cases.OAUTH_FORM, f"{test_cases.OAUTH_FORM}; charset=utf-8", JSON_CT))),
            ("content-length", str(len(form))),
        ]
        auth_h = rng.choice((None, None, "Basic dGVzdDpzZWNyZXQ=", "Basic dGVzdA==", "Basic !!!", "Bearer tok", ""))
        if auth_h is not None:
            hdrs.append(("authorization", auth_h))
        raw = build_raw("POST", "/oauth/token", hdrs, form)
        return Case("oauth", service, index, raw, tags=tags, note="token")

    if sub == 3:
        # Revocation endpoint form mutations
        form = rng.choice((
            "token=oat_unknown",
            "token=a&token=b",
            "token=&token_type_hint=access_token",
            "token=a&token_type_hint=invalid",
            "token=a&extra=%FF",
            "token=a&client_id=dcr_none",
            "",
            "=",
        )).encode()
        hdrs = at + [("content-type", test_cases.OAUTH_FORM), ("content-length", str(len(form)))]
        raw = build_raw("POST", "/oauth/revoke", hdrs, form)
        return Case("oauth", service, index, raw, tags=tags, note="revoke")

    # Discovery & CORS preflight mutations
    path = rng.choice((*test_cases.OAUTH_DOCUMENTS, "/oauth/register", "/oauth/token", "/oauth/revoke"))
    method = rng.choice(("OPTIONS", "GET", "HEAD", "POST", "PUT"))
    if method == "HEAD":
        tags.append("head")
    hdrs = [
        ("host", rng.choice(("api.example.com", "api.example.com", "other.example"))),
        ("connection", "close"),
        ("origin", rng.choice(("https://client.example", "https://other.example", "null", ""))),
    ]
    if method == "OPTIONS":
        hdrs.append(("access-control-request-method", rng.choice(("POST", "GET", "PUT", "DELETE", ""))))
        acrh = rng.choice(("content-type", "content-type,", ",content-type", "a,,b", "", "authorization, content-type", None))
        if acrh is not None:
            hdrs.append(("access-control-request-headers", acrh))
    raw = build_raw(method, path, hdrs)
    return Case("oauth", service, index, raw, tags=tags, note="discovery_cors")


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


GENERATORS = {
    "http_line": gen_http_line,
    "headers": gen_headers,
    "framing": gen_framing,
    "json_body": gen_json_body,
    "numbers_time": gen_numbers_time,
    "page_tokens": gen_page_tokens,
    "auth": gen_auth,
    "oauth": gen_oauth,
    "websocket": gen_websocket,
    "lambda": gen_lambda,
}


def generate_case(seed, area, index, ctx):
    rng = random.Random(f"{seed}:{area}:{index}")
    return GENERATORS[area](rng, index, ctx)

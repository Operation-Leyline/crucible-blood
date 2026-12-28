"""HTTP line, header and framing generators for `e2e/fuzz.py`."""

from fuzz_base import Case, JSON_CT, build_raw, mutate_bytes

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
        # Both standalone hosts count all header lines, including Host.
        count = rng.choice((20, 64, 100, 140))
        for i in range(count):
            headers.append((f"x-fuzz-{i}", f"v{i}"))
        if len(headers) > 100:
            tags.append("over_100_headers")
    elif mut == 3:
        # Header size boundary around 4 KiB / 8 KiB
        size = rng.choice((128, 1024, 4096, 7800, 8192, 9000))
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

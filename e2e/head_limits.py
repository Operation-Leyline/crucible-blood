"""Check each host's framing decisions, including refusals before the service runs."""
import http.client
import socket

OK = (200, b"")
RUST_LARGE = (431, b"")
BLOOD_LARGE = (431, b"Request Header Fields Too Large\n")
BLOOD_URI = (414, b"URI Too Long\n")
BLOOD_HEAD = 16 * 1024
RUST_BUFFER = 417792
PREFIX = b"GET /ping HTTP/1.1\r\nHost: a\r\n"


def padded(size, fields):
    """One large value, or the same total split over several header lines."""
    fill, extra = divmod(size - len(PREFIX) - 2 - fields * len(b"X: \r\n"), fields)
    return PREFIX + (b"X: " + b"a" * fill + b"\r\n") * (fields - 1) + b"Y: " + b"a" * (fill + extra) + b"\r\n\r\n"


def cases():
    # Both standalone hosts speak HTTP/1 only. Send the HTTP/2 preface and an empty SETTINGS.
    yield "HTTP/2 prior knowledge", b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + bytes(3) + b"\x04" + bytes(5), None, (501, b"Not Implemented\n")
    for n in (99, 100, 101):
        raw = PREFIX + b"X: a\r\n" * (n - 1) + b"\r\n"
        yield f"{n} headers", raw, OK if n <= 100 else RUST_LARGE, OK if n <= 100 else BLOOD_LARGE

    for count in (1, 16):
        for n in (BLOOD_HEAD - 1, BLOOD_HEAD, BLOOD_HEAD + 1):
            yield f"{count} fields, {n} bytes", padded(n, count), OK, OK if n <= BLOOD_HEAD else BLOOD_LARGE
        for n in (RUST_BUFFER - 1, RUST_BUFFER):
            yield f"{count} fields, {n} bytes", padded(n, count), OK, BLOOD_LARGE
        # Hyper tries to parse the latest read before testing buffer fullness. Withhold
        # the last LF of an over-limit request so a coalesced final read cannot rescue it.
        yield f"{count} fields, full Rust buffer", padded(RUST_BUFFER + 1, count)[:-1], RUST_LARGE, BLOOD_LARGE

    # Blood tests the entire head and reports 414 only if the scan ends inside the target.
    start, end = b"GET ", b" HTTP/1.1\r\nHost: a\r\n\r\n"
    fits = BLOOD_HEAD - len(start) - len(end)
    for n in (fits - 1, fits, fits + 1, BLOOD_HEAD - 5, BLOOD_HEAD - 4, 65533, 65534, 65535):
        raw = start + b"/ping?" + b"a" * (n - 6) + end
        blood = OK if n <= fits else BLOOD_LARGE if n + len(start) < BLOOD_HEAD else BLOOD_URI
        yield f"target of {n} bytes", raw, OK if n <= 65534 else (414, b""), blood


def response(address, raw):
    host, port = address.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=5) as link:
        link.sendall(raw)
        with http.client.HTTPResponse(link) as reply:
            try:
                reply.begin()
            except http.client.RemoteDisconnected:
                return None
            return reply.status, reply.read()


def check(tally, rust, blood):
    passed, failures = 0, []
    for title, raw, rust_want, blood_want in cases():
        got = response(rust, raw), response(blood, raw)
        if got == (rust_want, blood_want):
            passed += 1
        else:
            failures.append(f"{title}: expected Rust {rust_want}, Blood {blood_want}, got {got!r:.500}")
    tally.add("HTTP request head limits", passed, len(failures), "\n".join(failures))

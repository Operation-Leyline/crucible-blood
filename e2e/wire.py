"""Requests sent byte for byte to the Rust and the Blood service, whose answers must agree in
status, headers and body.

Each case is one request on a connection of its own. What two runs of one server already differ
in is written as a placeholder first: the date, request ids it made up, and times of day."""
import base64
import json
import os
import re
import socket
import struct
from concurrent.futures import ThreadPoolExecutor

import head_limits

JSON = {"content-type": "application/json"}
# How long a server may be silent before its answer counts as ended.
PATIENCE = 3


def request(method, path, headers=None, body=b""):
    """A well-formed request. A header given as None is left out."""
    if isinstance(body, (dict, list)):
        body, headers = json.dumps(body).encode(), {**JSON, **(headers or {})}
    elif isinstance(body, str):
        body = body.encode()
    fields = {"host": "service.example", "connection": "close"}
    if body or method in ("POST", "PUT"):
        fields["content-length"] = str(len(body))
    fields.update(headers or {})
    lines = [f"{name}: {value}" for name, value in fields.items() if value is not None]
    return "\r\n".join([f"{method} {path} HTTP/1.1", *lines, "", ""]).encode("latin-1") + body


def exchange(address, raw, frames=()):
    """Sends `raw`, then WebSocket `frames` once the handshake is accepted; returns the head and
    everything after it."""
    host, port = address.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=PATIENCE) as link:
        link.sendall(raw)
        got = b""
        try:
            while b"\r\n\r\n" not in got:
                part = link.recv(65536)
                if not part:
                    break
                got += part
            if got.startswith(b"HTTP/1.1 101"):
                for number, frame in enumerate(frames):
                    # A server may skip what it was about to say once it is told to close.
                    if number and frame[0] == 0x88:
                        got += awaited(link)
                    link.sendall(frame)
            while part := link.recv(65536):
                got += part
        except (TimeoutError, ConnectionError) as error:
            got += f"<{type(error).__name__}>".encode()
    head, _, rest = got.partition(b"\r\n\r\n")
    return head.decode("latin-1"), rest


def awaited(link):
    """What a server says up to its first text or close frame, or until it has been silent for a
    second: a pong alone is not the answer yet."""
    got = b""
    link.settimeout(1)
    try:
        while b"\x81" not in got and b"\x88" not in got and (part := link.recv(65536)):
            got += part
    except TimeoutError:
        pass
    link.settimeout(PATIENCE)
    return got


def dechunked(rest):
    out = b""
    while rest:
        size, _, rest = rest.partition(b"\r\n")
        try:
            size = int(size.split(b";")[0], 16)
        except ValueError:
            return out + b"<broken chunk>" + size + rest
        if size == 0:
            break
        out, rest = out + rest[:size], rest[size + 2 :]
    return out


UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
TIME = re.compile(r"\b20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)")


EPOCH = re.compile(r'(\\?"(?:createdAt|client_id_issued_at)\\?":)\d+(\.\d+)?')


def settled(text):
    text = re.sub(r"p1\.k1\.[\w-]+", "<page token>", text)
    text = re.sub(r"\b(dcr|otx|oac|oat|ort)_[\w-]{20,}", r"<\1>", text)
    return EPOCH.sub(r"\1<time>", TIME.sub("<time>", UUID.sub("<uuid>", text)))


def answer(address, raw, frames=()):
    """The answer as a dictionary to compare: `status`, one entry per header, and `body`."""
    head, rest = exchange(address, raw, frames)
    first, *lines = head.split("\r\n")
    found = {"status": first.split(" ")[1] if " " in first else first}
    for line in lines:
        name, _, value = line.partition(":")
        name, value = name.lower(), value.strip()
        if name == "date":
            value = "<date>"
        if name == "transfer-encoding" and value == "chunked":
            rest = dechunked(rest)
        found[name] = f"{found[name]}, {settled(value)}" if name in found else settled(value)
    # A body with a time in it varies in length; what matters is that its length is true.
    if found.get("content-length") == str(len(rest)):
        found["content-length"] = "<true>" if rest else "0"
    found["body"] = settled(rest.decode("utf-8", "backslashreplace"))
    return found


def frame(opcode, data=b"", fin=True, mask=b"\x01\x02\x03\x04"):
    """One client frame; `mask=None` leaves it unmasked, which a server must refuse."""
    if isinstance(data, str):
        data = data.encode()
    first = (0x80 if fin else 0) | opcode
    marked = 0x80 if mask else 0
    if len(data) < 126:
        head = struct.pack("!BB", first, marked | len(data))
    elif len(data) < 65536:
        head = struct.pack("!BBH", first, marked | 126, len(data))
    else:
        head = struct.pack("!BBQ", first, marked | 127, len(data))
    if not mask:
        return head + data
    return head + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))


def handshake(path, **headers):
    fields = {
        "connection": "Upgrade", "upgrade": "websocket", "sec-websocket-version": "13",
        "sec-websocket-key": base64.b64encode(b"sixteen byte key").decode(),
    }
    fields.update({name.replace("_", "-"): value for name, value in headers.items()})
    return request("GET", path, fields)


def rpc(method, params=None, id=1, **headers):
    """One MCP message."""
    body = {"jsonrpc": "2.0", "method": method}
    if id is not None:
        body["id"] = id
    if params is not None:
        body["params"] = params
    fields = {"accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"}
    fields.update({name.replace("_", "-"): value for name, value in headers.items()})
    return request("POST", "/mcp", fields, body)


def tool(name, arguments, **headers):
    return rpc("tools/call", {"name": name, "arguments": arguments}, **headers)


def weather():
    city = {"name": "Oslo", "location": {"coordinates": {"latitude": 59.9, "longitude": 10.7}}}
    invoke = lambda operation, body: request("POST", f"/service/Weather/operation/{operation}", {}, body)
    bad = lambda body: request("POST", "/cities", {}, body)
    yield "ping", request("GET", "/ping")
    fixed = len(request("GET", "/ping", {"x-pad": ""}))
    for n in (head_limits.BLOOD_HEAD, head_limits.BLOOD_HEAD + 1):
        yield f"a head of {n} bytes", request("GET", "/ping", {"x-pad": "a" * (n - fixed)})
    for body in ("{}", "[]", '{"nope":1}', "null", "{nope"):
        yield f"ping with the body {body}", request("GET", "/ping", JSON, body)
    yield "status", request("GET", "/status")
    yield "a request id is echoed", request("GET", "/ping", {"x-request-id": "mine-1"})
    yield "a request id too long is replaced", request("GET", "/ping", {"x-request-id": "x" * 200})
    yield "a request id with a control character", request("GET", "/ping", {"x-request-id": "a\tb"})
    yield "HEAD", request("HEAD", "/ping")
    yield "OPTIONS", request("OPTIONS", "/ping")
    yield "an unknown route", request("GET", "/nowhere")
    yield "an unknown method", request("DELETE", "/ping")
    yield "a trailing slash", request("GET", "/ping/")
    yield "a doubled slash", request("GET", "//ping")
    yield "create", request("POST", "/cities", {}, city)
    yield "create with a token", request("POST", "/cities", {}, {"name": "Bergen", "clientToken": "token-1"})
    yield "a replay of the token", request("POST", "/cities", {}, {"name": "Bergen", "clientToken": "token-1"})
    yield "a taken name", bad({"name": "Oslo"})
    yield "read", request("GET", "/cities/c-00000001")
    yield "read a missing city", request("GET", "/cities/nope")
    yield "a percent-encoded label", request("GET", "/cities/c%2D00000001")
    yield "an encoded slash in a label", request("GET", "/cities/a%2Fb")
    yield "a broken escape in a label", request("GET", "/cities/%zz")
    yield "an escape that is not UTF-8", request("GET", "/cities/%ff")
    yield "an empty label", request("GET", "/cities/")
    yield "list", request("GET", "/cities")
    yield "a page", request("GET", "/cities?maxResults=1")
    yield "a page of zero", request("GET", "/cities?maxResults=0")
    yield "a page size that is no number", request("GET", "/cities?maxResults=many")
    yield "a page size out of range", request("GET", "/cities?maxResults=99999999999")
    yield "a signed page size", request("GET", "/cities?maxResults=%2B1")
    yield "a page size sent twice", request("GET", "/cities?maxResults=1&maxResults=2")
    yield "an unknown query parameter", request("GET", "/cities?nope=1")
    yield "a broken page token", request("GET", "/cities?nextToken=%21%21")
    yield "a page token of nothing", request("GET", "/cities?nextToken=")
    yield "tags", request("GET", "/cities?tag=coastal&tag=capital")
    yield "tags with plus and escapes", request("GET", "/cities?tag=a+b&tag=%26")
    yield "no body", request("POST", "/cities", JSON)
    yield "a body that is not JSON", request("POST", "/cities", JSON, "{nope")
    yield "a body cut short", request("POST", "/cities", JSON, '{"name":')
    yield "trailing text after the body", request("POST", "/cities", JSON, '{"name":"X"} x')
    yield "a body that is a list", bad([])
    yield "a body that is null", request("POST", "/cities", JSON, "null")
    yield "a missing member", bad({})
    yield "a null member", bad({"name": None})
    yield "a member of another type", bad({"name": 5})
    yield "a member that is a fraction", bad({"name": 5.5})
    yield "a member past every integer", bad({"name": 10**30})
    yield "a member that is true", bad({"name": True})
    yield "a member that is a list", bad({"name": ["x"]})
    yield "an unknown member", bad({"name": "Known", "nope": 1})
    yield "a member given twice", request("POST", "/cities", JSON, '{"name":"A1","name":"B1"}')
    yield "a name too long", bad({"name": "x" * 41})
    yield "a name too long, in characters", bad({"name": "\u00e9" * 41})
    yield "an empty name", bad({"name": ""})
    yield "a union", bad({"name": "U1", "location": {"coordinates": {"latitude": 1, "longitude": 2}}})
    yield "a union with a member nobody knows", bad({"name": "U2", "location": {"planet": "Mars"}})
    yield "a union of nothing", bad({"name": "U3", "location": {}})
    yield "a union of two", bad({"name": "U4", "location": {"coordinates": {"latitude": 1, "longitude": 2}, "planet": "Mars"}})
    yield "a union that is text", bad({"name": "U5", "location": "here"})
    yield "a nested member missing", bad({"name": "N1", "location": {"coordinates": {"latitude": 1}}})
    yield "a nested member of another type", bad({"name": "N2", "location": {"coordinates": {"latitude": "x", "longitude": 1}}})
    yield "a number too large for a double", request("POST", "/cities", JSON, '{"name":"N3","location":{"coordinates":{"latitude":1e999,"longitude":1}}}')
    yield "a revision", request("POST", "/cities", {"x-expected-revision": "7"}, {"name": "R1"})
    yield "a revision that is no number", request("POST", "/cities", {"x-expected-revision": "seven"}, {"name": "R2"})
    yield "a revision out of range", request("POST", "/cities", {"x-expected-revision": "9" * 30}, {"name": "R3"})
    yield "a revision of nothing", request("POST", "/cities", {"x-expected-revision": ""}, {"name": "R4"})
    yield "a revision sent twice", request("POST", "/cities", {"x-expected-revision": "1", "X-Expected-Revision": "2"}, {"name": "R5"})
    yield "a revision in the body", bad({"name": "R6", "expectedRevision": 7})
    yield "a time", request("GET", "/cities/c-00000001?at=2026-01-02T03:04:05Z")
    yield "a time with an offset", request("GET", "/cities/c-00000001?at=2026-01-02T03:04:05%2B02:00")
    yield "a time that is none", request("GET", "/cities/c-00000001?at=yesterday")
    yield "a time of the 30th of February", request("GET", "/cities/c-00000001?at=2026-02-30T03:04:05Z")
    yield "a label that breaks its pattern", request("GET", "/cities/C-1")
    yield "a tag too long", request("GET", "/cities?tag=toolong")
    yield "several broken parameters", request("GET", "/cities?maxResults=0&tag=toolong&tag=ok&tag=alsotoolong")
    yield "a lone surrogate", request("POST", "/cities", JSON, '{"name":"\\ud800"}')
    yield "a body that is not UTF-8", request("POST", "/cities", JSON, b'{"name":"\xff"}')
    yield "a byte order mark", request("POST", "/cities", JSON, b'\xef\xbb\xbf{"name":"N4"}')
    yield "deep nesting", request("POST", "/cities", JSON, '{"nope":' + "[" * 200 + "]" * 200 + "}")
    yield "another content type", request("POST", "/cities", {"content-type": "text/plain"}, '{"name":"N5"}')
    yield "no content type", request("POST", "/cities", {}, '{"name":"N6"}')
    yield "a content type with a charset", request("POST", "/cities", {"content-type": "application/json; charset=utf-8"}, '{"name":"N7"}')
    yield "an accept the service cannot meet", request("GET", "/status", {"accept": "text/html"})
    yield "a throttled request", request("GET", "/ping", {"x-fail-times": "1", "x-fail-key": "wire"})
    yield "its retry", request("GET", "/ping", {"x-fail-times": "1", "x-fail-key": "wire"})
    photo = "/cities/c-00000001/photo"
    yield "store a payload", request("PUT", photo, {"content-type": "image/jpeg", "x-photo-caption": "aurora"}, b"\xff\xd8 raw bytes")
    yield "read a payload", request("GET", photo)
    yield "a payload of no bytes", request("PUT", photo, {"content-type": "image/jpeg"})
    yield "a payload too large", request("PUT", photo, {"content-type": "image/jpeg"}, b"x" * 4097)
    yield "a payload of another type", request("PUT", photo, {"content-type": "text/plain"}, b"x")
    yield "a payload without a type", request("PUT", photo, {}, b"x")
    yield "the payload of a missing city", request("GET", "/cities/nope/photo")
    yield "invoke", invoke("GetCity", {"cityId": "c-00000001"})
    yield "invoke an unknown operation", invoke("Nope", {})
    yield "invoke with broken input", invoke("GetCity", {})
    yield "invoke with a GET", request("GET", "/service/Weather/operation/GetCity")
    yield "a version nobody serves", request("GET", "/ping", {"crucible-version": "1999-01-01"})
    yield "a bearer token nobody checks", request("GET", "/ping", {"authorization": "Bearer nope"})
    yield "an expectation", request("POST", "/cities", {**JSON, "expect": "100-continue"}, '{"name":"N8"}')
    yield from mcp("get_city", {"cityId": "c-00000001"}, {"cityId": "nope"})
    mcp_raw = lambda raw_args, tool_name="CreateCity": request(
        "POST",
        "/mcp",
        {**JSON, "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"},
        f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"{tool_name}","arguments":{raw_args}}}}}',
    )
    almost_one = "1." + "0" * 400 + "1"
    for label, raw_args, tool_name in (
        ("expectedRevision 1e309", '{"name":"Paris","expectedRevision":1e309}', "CreateCity"),
        ("expectedRevision -1e309", '{"name":"Paris","expectedRevision":-1e309}', "CreateCity"),
        ("expectedRevision 1e1000000000", '{"name":"Paris","expectedRevision":1e1000000000}', "CreateCity"),
        ("expectedRevision 1e-325", '{"name":"Paris","expectedRevision":1e-325}', "CreateCity"),
        ("expectedRevision 1e-999", '{"name":"Paris","expectedRevision":1e-999}', "CreateCity"),
        ("expectedRevision almost one", f'{{"name":"Paris","expectedRevision":{almost_one}}}', "CreateCity"),
        ("maxResults 1e309", '{"maxResults":1e309}', "ListCities"),
        ("maxResults 1e-325", '{"maxResults":1e-325}', "ListCities"),
        ("expectedRevision 1.0", '{"name":"Rome","expectedRevision":1.0}', "CreateCity"),
        ("expectedRevision 1e2", '{"name":"Oslo","expectedRevision":1e2}', "CreateCity"),
        ("expectedRevision 100e-2", '{"name":"Bern","expectedRevision":100e-2}', "CreateCity"),
        ("latitude 1e309", '{"name":"Oslo","location":{"coordinates":{"latitude":1e309,"longitude":1}}}', "CreateCity"),
    ):
        yield f"mcp number {label}", mcp_raw(raw_args, tool_name)


def mcp(name, arguments, missing):
    start = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "wire", "version": "1"}}
    yield "mcp initialize", rpc("initialize", start)
    yield "mcp initialize with an older protocol", rpc("initialize", {**start, "protocolVersion": "2025-03-26"})
    yield "mcp initialize with an unknown protocol", rpc("initialize", {**start, "protocolVersion": "1999-01-01"})
    yield "mcp initialized", rpc("notifications/initialized", id=None)
    yield "mcp ping", rpc("ping")
    yield "mcp a string id", rpc("ping", id="seven")
    yield "mcp a fractional id", rpc("ping", id=1.5)
    yield "mcp tools", rpc("tools/list", {})
    yield "mcp tools with a cursor", rpc("tools/list", {"cursor": "x"})
    yield "mcp an unknown method", rpc("nope")
    yield "mcp a tool", tool(name, arguments)
    yield "mcp a tool's modelled error", tool(name, missing)
    yield "mcp a tool with broken arguments", tool(name, {})
    yield "mcp a tool without arguments", rpc("tools/call", {"name": name})
    yield "mcp an unknown tool", tool("nope", {})
    yield "mcp a call without a name", rpc("tools/call", {})
    yield "mcp params that are a list", rpc("tools/call", [])
    yield "mcp a batch", request("POST", "/mcp", {}, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    yield "mcp not JSON", request("POST", "/mcp", JSON, "{")
    yield "mcp another version of JSON-RPC", request("POST", "/mcp", {}, {"jsonrpc": "1.0", "id": 1, "method": "ping"})
    yield "mcp a GET", request("GET", "/mcp", {"accept": "text/event-stream"})
    yield "mcp a DELETE", request("DELETE", "/mcp")
    yield "mcp another origin", rpc("ping", origin="https://elsewhere.example")
    yield "mcp a protocol header of nothing known", rpc("ping", mcp_protocol_version="1999-01-01")


def shop():
    yield "no release", request("GET", "/things/big")
    for release in ("v1", "v2", "v3", "v4", "v9", "", "V1"):
        named = {"crucible-version": release}
        said = release or "nothing"
        yield f"{said}: the item as it was", request("GET", "/items/big", named)
        yield f"{said}: the item", request("GET", "/things/big", named)
        yield f"{said}: an error added since", request("GET", "/items/gone", named)
        yield f"{said}: the error", request("GET", "/things/gone", named)
        yield f"{said}: items", request("GET", "/items", named)
        yield f"{said}: items by max", request("GET", "/items?max=1", named)
        yield f"{said}: a failing hook", request("GET", "/items?max=0", named)
        yield f"{said}: items by limit", request("GET", "/items?limit=2&sort=name", named)
        yield f"{said}: labels", request("GET", "/labels", named)
        yield f"{said}: a label", request("GET", "/labels/big", named)
        for size in ("3", 3, "three", 3.5):
            yield f"{said}: put a size of {size!r}", request("PUT", "/labels/a", named, {"label": {"title": "new", "size": size}})
        yield f"{said}: put an unknown member", request("PUT", "/labels/a", named, {"label": {"title": "new", "nope": 1}})
        yield f"{said}: put nothing", request("PUT", "/labels/a", named, {})
        yield f"{said}: delete by word", request("DELETE", "/items/a?force=maybe", named)
        yield f"{said}: delete by boolean", request("DELETE", "/items/a?force=true", named)
        yield f"{said}: delete", request("DELETE", "/items/a", named)
        yield f"{said}: a removed operation", request("GET", "/count", named)
        yield f"{said}: its own error", request("GET", "/count?shelf=closed", named)
        yield f"{said}: invoke", request("POST", "/service/Shop/operation/GetItem", named, {"id": "big"})
        yield f"{said}: invoke a removed operation", request("POST", "/service/Shop/operation/CountItems", named, {})
        yield f"{said}: mcp tools", rpc("tools/list", {}, crucible_version=release)
        yield f"{said}: mcp call", tool("get_item", {"id": "big"}, crucible_version=release)
    yield "a sender that names no release", request("POST", "/payments", {"payment-signature": "t=1,v1=abc"})
    yield "a sender that names one", request("POST", "/payments", {"payment-signature": "t=1,v1=abc", "crucible-version": "v1"})
    yield "a sender without a signature", request("POST", "/payments")
    yield "two releases", request("GET", "/labels", {"crucible-version": "v1, v2"})


def runner():
    socket_path = "/runner/socket"
    known = {"authorization": "Bearer runner-token"}
    said = lambda text: frame(1, json.dumps(text) if not isinstance(text, str) else text)
    closing = frame(8, struct.pack("!H", 1000))
    yield "ping", request("GET", "/ping")
    yield "a plain request to the socket", request("GET", socket_path, known)
    yield "a plain post to the socket", request("POST", socket_path, known, {})
    yield "a HEAD of the socket", request("HEAD", socket_path, known)
    yield "no token", handshake(socket_path)
    yield "an unknown token", handshake(socket_path, authorization="Bearer nope")
    yield "another scheme", handshake(socket_path, authorization="Basic abc")
    yield "a stranger", handshake(socket_path, authorization="Bearer stranger-token")
    yield "a banned runner", handshake(socket_path, authorization="Bearer banned-token")
    yield "an old protocol version", handshake(socket_path, sec_websocket_version="8", **known)
    yield "no key", handshake(socket_path, sec_websocket_key=None, **known)
    yield "a broken key", handshake(socket_path, sec_websocket_key="short", **known)
    yield "a subprotocol", handshake(socket_path, sec_websocket_protocol="chat", **known), [closing]
    yield "an extension", handshake(socket_path, sec_websocket_extensions="permessage-deflate", **known), [closing]
    yield "a socket elsewhere", handshake("/nowhere", **known)
    script = lambda name, *frames: (name, handshake(socket_path, **known), [*frames])
    yield script("hello", said({"hello": {"name": "seven"}}), closing)
    yield script("keepalive", said({"keepalive": "still"}), closing)
    yield script("ping frame", frame(9, "beat"), closing)
    yield script("a close without a code", frame(8))
    yield script("a close with a reason", frame(8, struct.pack("!H", 3000) + b"done"))
    yield script("a close code of one byte", frame(8, b"\x03"))
    yield script("a close code nobody may send", frame(8, struct.pack("!H", 1005)))
    yield script("a message in fragments", frame(1, '{"keepalive"', fin=False), frame(0, ':"parts"}'), closing)
    yield script("a ping between fragments", frame(1, '{"keepalive"', fin=False), frame(9, "x"), frame(0, ':"parts"}'), closing)
    yield script("a continuation of nothing", frame(0, "x"))
    yield script("a message that breaks the model", said({"hello": {"name": ""}}))
    yield script("a message that is not JSON", said("not json"))
    yield script("a member nobody knows", said({"unknown": 1}))
    yield script("two members", said({"keepalive": "a", "hello": {"name": "b"}}))
    yield script("a binary message", frame(2, b"\x00\x01"))
    yield script("a message too large", said({"keepalive": "x" * 131072}))
    yield script("text that is not UTF-8", frame(1, b"\xff\xfe"))
    yield script("an unmasked frame", frame(1, '{"keepalive":"x"}', mask=None))
    yield script("a reserved opcode", frame(3, "x"))
    yield script("a ping too long", frame(9, "x" * 126))
    yield script("a failing handler", said({"keepalive": "boom"}))
    yield script("a reply that breaks the model", said({"keepalive": "invalid-reply"}))
    yield script("a handler that closes", said({"keepalive": "close-me"}))


CASES = {"weather": weather, "shop": shop, "runner": runner}
# The services that remember: their cases are sent in turn. The others' each stand alone.
STORIES = {"mcp-clients", "mcp-oauth", "idempotency", "idempotency-tenants", "weather", "mail", "mail-refusals", "mail-shadow", "mail-story", "roles"}


def both(holds):
    """`holds`, of a part that both answers have: one that is missing is a difference, not a crash."""
    return lambda rust, blood: rust is not None and blood is not None and holds(rust, blood)


# What differs from Rust on purpose or by the limits of Blood 0.0.25, by `service: case: part`,
# and why. A reason that explains nothing any more fails the run.
KNOWN = {
    r".*: content-type": (
        lambda rust, blood: rust is None and blood == "text/plain; charset=utf-8",
        "`pkg/http` writes a content type on every answer that may have a body, even an empty one",
    ),
    r".*: (body|answer)": (
        both(lambda rust, blood: re.sub(r" at line \d+ column \d+", "", rust) == blood),
        "`std.json` does not say where in the text a value was, so a message does not either",
    ),
    r".*: body ": (
        both(lambda rust, blood: '"cannotParse"' in rust and '"message":"invalid JSON"' in blood),
        "`std.json` does not say what is wrong with text that is no JSON",
    ),
    r"weather: a head of 16385 bytes: status": (
        lambda rust, blood: (rust, blood) == ("200", "431"),
        "Blood bounds unfinished request heads at 16 KiB by default, well below Rust's read buffer",
    ),
    r"weather: a head of 16385 bytes: (body|content-type|content-length|crucible-version|vary|x-request-id)": (
        lambda rust, blood: (rust, blood) in {
            ("", "Request Header Fields Too Large\n"), (None, "text/plain"), ("0", "<true>"),
            ("2026-10-01", None), ("crucible-version", None), ("<uuid>", None),
        },
        "the host sends a plain 431 before the service can add version and request headers",
    ),
    r"weather: a broken escape in a label: .*": (
        lambda rust, blood: True,
        "`pkg/http` refuses a path with a broken escape before the service sees it",
    ),
    r"observability: the query '.*%GG.*': .*": (
        lambda rust, blood: True,
        "`pkg/http` refuses a query with a broken escape before the service sees it",
    ),
    r"auth: an ID token whose iat is 9999999999: .*": (
        lambda rust, blood: True,
        "`crucible.auth` refuses a token issued in the future; Rust does not read `iat`",
    ),
    r"weather: an expectation: .*": (
        lambda rust, blood: True,
        "`pkg/http` reads a body it was promised without `100 Continue` when it has arrived already",
    ),
    r"weather: a union (of nothing|of two|that is text): body|clearable-payloads: /union: .*: body": (
        both(lambda rust, blood: '"cannotParse"' in rust and "expected a union object with exactly one member" in blood),
        "a union that is not one member is refused in the runtime's own words; serde's name its derived reader",
    ),
    r"lambda .*: an event .*: answer|lambda .*: invoke: an operation that is no text: answer": (
        both(lambda rust, blood: '"errorMessage"' in rust and '"errorType":"Runtime.UnmarshalError"' in blood),
        "an event of no known source fails the invocation in both; Rust names `lambda_http`'s own types",
    ),
    r"lambda weather: alb: the query .*%.* as received: body|lambda weather: alb: the query .*'(a b|a\+b|a&b=c)'.* as received: body": (
        both(lambda rust, blood: rust.split("?")[0] == blood.split("?")[0]),
        "a load balancer passes a query as it was sent; `lambda_http` decodes the whole of it first, and so splits a value at its `%26`",
    ),
    r"lambda weather: alb: the query .*100%.*": (
        lambda rust, blood: True,
        "a broken escape from a load balancer is refused as it is over HTTP; `lambda_http` lets it through",
    ),
    r"lambda streaming: (Function URL|REST API): ping: headers.content-type": (
        lambda rust, blood: rust == '"application/octet-stream"' and blood is None,
        "`lambda_runtime` names the type of an answer that does not; Lambda gives a streamed one the same",
    ),
    r"lambda streaming: invoke: .*": (
        lambda rust, blood: True,
        "a function that streams still answers a direct invocation, whole; Rust's fails it",
    ),
    r"lambda runner: .*: headers.x-request-id": (
        lambda rust, blood: rust is None and blood == '"event-request"',
        "the tests' own layer about the hub answers before Rust's pipeline, and inside Blood's",
    ),
    r"(auth|auth-headers|auth-keys|auth-modelled|desk|desk-shadow|mail|mail-.*|roles): .*: (crucible-version|vary)": (
        lambda rust, blood: rust is None,
        "the Rust test lists these operations by hand, without the release a generated service names itself",
    ),
    r"streams: HEAD of a stream .*: content-length": (
        lambda rust, blood: rust is None and blood == "0",
        "`pkg/http` writes a length on every answer it sends whole, as it does the one to a HEAD",
    ),
    r"runner: a broken key: .*": (
        lambda rust, blood: True,
        "Rust accepts a `Sec-WebSocket-Key` that is not 16 bytes of base64; RFC 6455 does not",
    ),
    r"runner: (a close code .*|a continuation of nothing|text that is not UTF-8|an unmasked frame|a reserved opcode|a ping too long): body": (
        both(lambda rust, blood: rust.startswith("\\x88") and blood == "\\x88\x10\x03\\xeaprotocol error"),
        "`pkg/http` names every breach of the protocol 1002; tungstenite closes most without a code",
    ),
    r"runner: a close with a reason: body": (
        both(lambda rust, blood: rust == blood.replace("\x02", "\x06") + "done"),
        "`pkg/http` answers a close with its code, and leaves its reason out",
    ),
    r"runner: a message too large: body": (
        both(lambda rust, blood: rust.replace("<ConnectionResetError>", "") == blood),
        "Rust drops the connection with the rest of the message unread",
    ),
    r"mcp-browser: a (ping|broken body) to '': .*": (
        lambda rust, blood: True,
        "`pkg/http` refuses an empty `Host` before the service sees it",
    ),
    r"mcp-oauth: an authorization that is long: .*": (
        lambda rust, blood: True,
        "`pkg/http` refuses a request line this long with a 414 of its own",
    ),
    r"mcp-oauth: (an approval|a denial|a second decision): x-request-id|mcp-clients: .*: (approve|deny) .*: x-request-id|lambda clients: .*, approved: (headers|multiValueHeaders).x-request-id": (
        lambda rust, blood: rust is None,
        "the tests' own console answers outside Rust's pipeline, and inside Blood's",
    ),
    r"weather: mcp number expectedRevision (1\.0|1e2|100e-2): body": (
        both(lambda rust, blood: '"code":-32602' in rust and '"message":"invalid number"' in rust and '"code":-32602' in blood and '"message":"invalid type: floating point, expected i64"' in blood),
        "over MCP, `serde_json::from_value` under `arbitrary_precision` rejects float-spelled integers as `invalid number`; Blood keeps its HTTP decoder's wording (`invalid type: floating point, expected i64`)",
    ),
    r"weather: mcp number latitude 1e309: body": (
        both(lambda rust, blood: '"isError":true' in rust and '"code":-32602' in blood and 'number out of range' in blood),
        "over MCP, a modelled `double` without a maximum refuses `1e309` in Blood (`-32602`, matching plain HTTP); Rust passes `f64::INFINITY` through `serde_json::from_value`",
    ),
}


def differences(name, cases, rust, blood):
    """Sends every one of `cases` of service `name` to both addresses, and compares the answers."""
    workers = 1 if name in STORIES else 16

    def both(case):
        title, raw, frames = (*case, ())[:3]
        # A request that carries what a server sealed for itself is a pair, one for each.
        theirs, ours = raw if isinstance(raw, tuple) else (raw, raw)
        return title, answer(rust, theirs, frames), answer(blood, ours, frames)

    with ThreadPoolExecutor(workers) as pool:
        return compare(name, pool.map(both, list(cases(*(rust, blood)[: cases.__code__.co_argcount]))))


def compare(name, answers):
    """Compares (title, Rust's answer, Blood's answer) part by part. Returns how many agreed, a
    line for each part that did not, and which of `KNOWN` explained the rest."""
    agreed, found, used = 0, [], set()
    for title, theirs, ours in answers:
        unknown = []
        for part in sorted({*ours, *theirs}):
            if ours.get(part) == theirs.get(part):
                continue
            where = f"{name}: {title}: {part}"
            reason = next((key for key, (holds, _) in KNOWN.items() if re.fullmatch(key.rstrip(), where) and holds(theirs.get(part), ours.get(part))), None)
            if reason:
                used.add(reason)
            else:
                unknown.append(f"{title}: {part}\n    Rust  {theirs.get(part)!r:.700}\n    Blood {ours.get(part)!r:.700}")
        agreed += not unknown
        found += unknown
    return agreed, found, used

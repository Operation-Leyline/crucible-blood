"""Requests to the services that Rust's tests drive in process, for `wire.differences`: those the
tests make, and more of the same kind. Each function covers the test file its comment names."""
import base64
import http.client
import json
import os
import random
import re
import urllib.parse

from wire import JSON, exchange, request, rpc, tool

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def released(method, path, release, body=b"", **headers):
    named = {} if release is None else {"crucible-version": release}
    return request(method, path, {**named, **{name.replace("_", "-"): value for name, value in headers.items()}}, body)


def header_named():  # api_versions_header.rs
    for release in ("v1", "v2", "unknown", "", " v1 ", "V1"):
        yield f"the release {release!r}", request("GET", "/read", {"acme-version": release})
    yield "no release", request("GET", "/read")
    yield "the header of another service", request("GET", "/read", {"crucible-version": "v2"})
    yield "both headers", request("GET", "/read", {"crucible-version": "v2", "acme-version": "v1"})
    yield "HEAD", request("HEAD", "/read", {"acme-version": "v1"})
    yield "no such route", request("GET", "/nowhere", {"acme-version": "v1"})
    yield "a method the route has not", request("PUT", "/read", {"acme-version": "v2"})
    for release in ("v1", "v2", "unknown"):
        yield f"MCP at {release}", tool("Read", {}, acme_version=release)
    yield "MCP's tools", rpc("tools/list")


def header_required():  # api_versions_header.rs
    yield "no release", request("GET", "/read")
    for release in ("v1", "v2"):
        yield f"the release {release}", released("GET", "/read", release)
    signed = {"acme-signature": "signature"}
    yield "a sender without a release", request("POST", "/notify", signed)
    yield "a sender with a release", request("POST", "/notify", {**signed, "crucible-version": "v1"})
    yield "a sender with an unknown release", request("POST", "/notify", {**signed, "crucible-version": "v9"})
    yield "a sender without a signature", request("POST", "/notify")
    yield "MCP without a release", tool("Read", {})
    yield "MCP's tools leave the sender's operation out", rpc("tools/list")


def identity():  # version_identity_document.rs
    for release in ("v1", "v2", None):
        yield f"a null document at {release}", released("GET", "/read", release)


def additive():  # api_versions_additive.rs
    for release in ("v1", "v2", "v3", "v4"):
        yield f"the added operation at {release}", released("GET", "/found-labels?title=new", release)
        yield f"the added operation without its input at {release}", released("GET", "/found-labels", release)


def freeze():  # api_versions_freeze.rs
    for release in ("v1", "v2", "v3"):
        yield f"a shelf at {release}", released("GET", "/shelf", release)
        yield f"shelves at {release}", released("GET", "/shelves", release)


def streams():  # api_versions_streaming.rs
    for release, member in (("v1", "mode"), ("v2", "choice"), ("v3", "choice")):
        for choice in ("success", "opening", "late", "invalid"):
            yield f"watch {choice} at {release}", released("POST", "/watch", release, {member: choice})
        yield f"watch without a choice at {release}", released("POST", "/watch", release, {})
        yield f"watch with another release's member at {release}", released("POST", "/watch", release, {"mode" if member == "choice" else "choice": "success"})
        yield f"probe at {release}", released("GET", "/probe", release)
        yield f"HEAD of a stream at {release}", released("HEAD", "/probe", release)
        for failure in ("", "?failure=opening", "?failure=late"):
            yield f"legacy{failure} at {release}", released("GET", f"/legacy{failure}", release)


def clearable():  # clearable.rs
    bodies = (
        {}, {"description": None, "rating": None, "ordinary": None}, {"description": "alpha", "rating": 5}, {"description": None, "rating": None},
        {"description": ""}, {"description": "UPPER"}, {"description": "toolongvalue"}, {"rating": 0}, {"rating": 11}, {"rating": 1.5}, {"rating": 10},
        {"rating": "5"}, {"otherId": None}, {"otherId": "n-2"}, {"otherId": ""}, {"ordinary": "x"}, {"noteId": "n-3"},
    )
    for body in bodies:
        said = json.dumps(body)
        yield f"allowed: {said}", request("PATCH", "/clearable/n-1", None, body)
        yield f"denied: {said}", request("PATCH", "/clearable/n-1", {**JSON, "x-denied": "1"}, said)
    yield "no body", request("PATCH", "/clearable/n-1", {"content-length": "0"})


def clearable_payloads():  # clearable.rs
    for path, value in (("/document", {"any": "value"}), ("/structure", {"name": "value"}), ("/union", {"text": "value"})):
        for body in ("", "null", json.dumps(value), "[]", '"text"', "{}", "{", " null ", "nul"):
            yield f"{path}: {body!r}", request("PUT", path, JSON, body)
        yield f"{path}: without a media type", request("PUT", path, None, "null")


def sparse():  # sparse.rs
    for body in (
        {"params": {"limit": 10, "after": None}, "dense": [1, 2]}, {"params": {}, "dense": [1, None]}, {"params": {}, "dense": []},
        {"params": {"": 1}, "dense": []}, {"params": {"x" * 21: 1}, "dense": []}, {"params": None, "dense": []}, {"params": {}, "dense": list(range(11))},
        {"params": {"b": 1, "a": {"n": None}}, "dense": [{"x": [None]}]}, {"params": {}}, {},
    ):
        yield json.dumps(body), request("POST", "/run", None, body)


def audience():  # audience.rs
    private = {"x-example-caller": "internal", "x-secret": "secret header"}
    for caller in ("external", "internal"):
        for path in ("/public", "/secret"):
            yield f"{path} for {caller}", request("POST", path, {**JSON, **private, "x-example-caller": caller}, '{"privateValue":"private output"}')
    yield "an internal member of a public input", request("POST", "/public", {**JSON, "x-private": "p"}, '{"value":"v","privateValue":"p"}')
    yield "an internal error", request("POST", "/public", None, {"value": "internal-error"})
    yield "a rejection in the service's own words", request("POST", "/public", None, {"value": 5})
    yield "no such route", request("GET", "/nowhere")
    yield "the explorer's description", request("GET", "/explorer/describe.json")
    yield "MCP's tools", rpc("tools/list")
    for name, arguments in (
        ("Secret", {}), ("Public", {"value": "force-private", "privateValue": "must not enter"}), ("Public", {"value": "internal-error"}),
        ("Public", {"value": "v"}), ("Public", {"value": 5}), ("Public", {"privateHeader": "p"}),
    ):
        yield f"MCP calls {name} with {arguments}", tool(name, arguments)
    for origin in ("https://evil.example", "https://example.com", "null"):
        yield f"MCP from {origin}", request("POST", "/mcp", {**JSON, "origin": origin}, "bad JSON")
        yield f"MCP preflight from {origin}", request("OPTIONS", "/mcp", {"origin": origin, "access-control-request-method": "POST"})


def minted(issuer, kind="id", without=(), kid=None, **claims):
    """A bearer token of the runner's issuer, over HTTP from the program that holds its keys."""
    link = http.client.HTTPConnection(os.environ["E2E_ISSUER"].removeprefix("http://"), timeout=20)
    link.request("POST", f"/{issuer}/mint", json.dumps({"kind": kind, "with": claims, "without": list(without), **({"kid": kid} if kid else {})}), JSON)
    answer = link.getresponse()
    token = answer.read().decode()
    link.close()
    assert answer.status == 200, token
    return token


def tokens():
    """What each token is called, and the token."""
    url = os.environ["E2E_ISSUER"]
    for issuer in ("rsa", "ec"):
        yield f"an ID token of {issuer}", minted(issuer)
        yield f"an access token of {issuer}", minted(issuer, "access")
        yield f"a token of {issuer} for several audiences", minted(issuer, aud=["other", "client"])
        yield f"a token of {issuer} with groups", minted(issuer, **{"cognito:groups": ["operators", "users"]})
    for name, value in (
        ("iss", "https://wrong.example"), ("iss", None), ("iss", 1), ("aud", "wrong"), ("aud", ["client", 1]), ("aud", []), ("token_use", "access"), ("token_use", None),
        ("exp", 1), ("exp", "9999999999"), ("exp", 1.5), ("exp", -1), ("nbf", 9999999999), ("nbf", "1"), ("nbf", 1), ("iat", 9999999999), ("sub", ""), ("sub", 7), ("scope", 7),
    ):
        yield f"an ID token whose {name} is {json.dumps(value)}", minted("rsa", **{name: value})
    for name in ("iss", "sub", "aud", "exp", "token_use"):
        yield f"an ID token without {name}", minted("rsa", without=[name])
    for name, value in (("client_id", "wrong"), ("client_id", ["client"]), ("token_use", "id"), ("scope", "read write")):
        yield f"an access token whose {name} is {json.dumps(value)}", minted("rsa", "access", **{name: value})
    yield "a token of an issuer whose keys cannot be read", minted("down")
    yield "a token under a key nobody published", minted("rsa", kid="rsa-2")
    yield "a token one issuer signed for another", minted("ec", iss=f"{url}/rsa", kid="rsa-1")
    head, claims, signature = minted("rsa").split(".")
    unsigned = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
    for name, token in (
        ("without its signature", f"{head}.{claims}."), ("of two parts", f"{head}.{claims}"), ("of four parts", f"{head}.{claims}.{signature}.x"), ("with a broken head", f"!.{claims}.{signature}"),
        ("with broken claims", f"{head}.eyJpc3MiOiI.{signature}"), ("with another's signature", f"{head}.{claims}.{minted('rsa', sub='other').split('.')[2]}"), ("that says it is unsigned", f"{unsigned}.{claims}."),
        ("of no kind", "garbage"), ("too long", "a" * 9000),
    ):
        yield f"a token {name}", token


def auth():  # auth.rs
    known = dict(tokens())
    for name, token in known.items():
        yield name, request("GET", "/protected", {"authorization": f"Bearer {token}"})
    token = known["an ID token of rsa"]
    for path in ("/protected", "/public", "/bearer"):
        yield f"{path} without a credential", request("GET", path)
        for credential in ("Bearer garbage", "Bearer", "Bearer ", "", f"bEaReR {token}", f"Bearer  {token}", f"Bearer {token} ", token, f"Basic {token}", "Basic dXNlcjpwYXNz", f"Bearer {token},Bearer {token}"):
            yield f"{path} with {credential.replace(token, 'TOKEN')!r}", request("GET", path, {"authorization": credential})
        yield f"{path} with two credentials", request("GET", path, {"authorization": f"Bearer {token}\r\nauthorization: Bearer {token}"})
    yield "HEAD without a credential", request("HEAD", "/protected")
    yield "no such route", request("GET", "/nowhere", {"authorization": "Bearer garbage"})
    yield "a method the route has not", request("DELETE", "/protected")
    for name in ("BearerOnly", "Protected", "Public"):
        yield f"MCP calls {name} without a credential", tool(name, {})
        yield f"MCP calls {name} with garbage", tool(name, {}, authorization="Bearer garbage")
        yield f"MCP calls {name} with a token", tool(name, {}, authorization=f"Bearer {token}")
        yield f"MCP calls {name} while the keys cannot be read", tool(name, {}, authorization=f"Bearer {known['a token of an issuer whose keys cannot be read']}")
    yield "MCP's tools without a credential", rpc("tools/list")


def auth_modelled():  # auth.rs
    token = minted("rsa")
    for name, credential in (("no credential", None), ("garbage", "Bearer garbage"), ("a token", f"Bearer {token}")):
        for path in ("/protected", "/public", "/bearer"):
            yield f"{path} with {name}", request("GET", path, {"authorization": credential})
        yield f"MCP with {name}", tool("BearerOnly", {}, authorization=credential)


def auth_headers():  # auth.rs
    token, other = minted("rsa"), minted("rsa", sub="other")
    signed = "AWS4-HMAC-SHA256 oac"
    for name, routed, plain in (
        ("the first header wins", f"Bearer {token}", signed), ("the first header alone", f"Bearer {token}", None), ("the second header alone", None, f"Bearer {token}"), ("a refused first header", "Bearer not.a.token", f"Bearer {token}"),
        ("a bare token first", token, None), ("a bare token first, and a good one", token, f"Bearer {other}"), ("an empty first header", "", f"Bearer {token}"), ("two callers", f"Bearer {token}", f"Bearer {other}"), ("neither", None, None), ("another scheme", None, signed),
    ):
        yield name, request("GET", "/protected", {"x-leyline-authorization": routed, "authorization": plain})


def auth_keys():  # auth_api_keys.rs
    token = minted("ec", tenant="claimed-workspace")
    for name, credential in (
        ("a key", "pgn_e2e_0123456789"), ("a token", token), ("a forged key", "pgn_e2e_forged"), ("a revoked key", "pgn_e2e_revoked"), ("the prefix alone", "pgn_"), ("another prefix", "pgx_e2e_0123456789"), ("garbage", "garbage"),
        ("a key the store cannot tell of", "pgn_e2e_store_down"), ("a key too long", "pgn_" + "a" * 2000), ("a key with a space", "pgn_e2e 0123456789"),
    ):
        for path in ("/bearer", "/protected", "/public"):
            yield f"{path} with {name}", request("GET", path, {"authorization": f"Bearer {credential}"})
        yield f"{name} without a scheme", request("GET", "/bearer", {"authorization": credential})
    yield "no credential", request("GET", "/bearer")


def auth_versions():  # auth_versions.rs
    for path in ("/tickets/a", "/tickets", "/ping", "/health"):
        for release in ("v1", "v2", "v3", None):
            yield f"{path} at {release}", released("GET", path, release)
            yield f"{path} at {release} with a token", released("GET", path, release, authorization="Bearer t")


CALLERS = ("admin", "reader", "every", "sender", "writer", "manager", "granter", "searcher", "grapher", "plain", "suspended", "quiet", "stranger", "", None, "down", "short")


def mail():  # permissions.rs, one story: some answers count what was done
    for caller in CALLERS:
        by = {"x-caller": caller}
        for path in ("/w/w1/inboxes/i1", "/w/w1/inboxes/i3", "/w/w1/inboxes/i9", "/w/w2/inboxes/i1", "/w/w1/inboxes", "/w/w2/inboxes", "/w/w1/search", "/w/w1/usage", "/graphs/g1", "/graphs/g2", "/me", "/health"):
            yield f"GET {path} by {caller}", request("GET", path, by)
        for path in ("/w/w1/inboxes", "/w/w1/inboxes/i1/rename"):
            yield f"POST {path} by {caller}", request("POST", path, by, {})
        for body in ({}, {"templateId": "t1"}, {"templateId": "t2"}, {"templateId": ""}):
            yield f"send {body} by {caller}", request("POST", "/w/w1/inboxes/i1/messages", by, {**body, "clientToken": f"send-{caller}-{len(body)}"})
        for mode in ("", "unread"):
            yield f"archive {mode} by {caller}", request("POST", "/w/w1/archive", by, {"mode": mode, "clientToken": f"archive-{caller}-{mode}"})
        yield f"archive without a token by {caller}", request("POST", "/w/w1/archive", by, {})
        for permissions in ([], ["inbox:read"], ["inbox:read", "inbox:manage", "email:send"], ["mail:read"]):
            yield f"delegate {permissions} by {caller}", request("POST", "/w/w1/delegate", by, {"permissions": permissions})
    yield "a broken body from a caller who may not", request("POST", "/w/w1/delegate", {"x-caller": "plain"}, {"permissions": 5})
    yield "a broken body from a stranger", request("POST", "/w/w1/delegate", {"x-caller": "stranger"}, {"permissions": 5})


def mail_story():  # permissions.rs: what a replay may still see
    send = lambda token, caller, keyed=None, **body: request("POST", "/w/w1/inboxes/i1/messages", {"x-caller": caller, "x-keyed-by": keyed}, {**body, "clientToken": token})
    grant = lambda token, caller, mode, keyed=None, grant="g1": request("POST", f"/w/w1/grants/{grant}", {"x-caller": caller, "x-keyed-by": keyed}, {"mode": mode, "clientToken": token})
    yield "a refused send never claims", send("t-1", "plain", "bob")
    yield "so the same token runs once it may", send("t-1", "sender", "bob")
    yield "its replay", send("t-1", "sender", "bob")
    yield "its replay once revoked", send("t-1", "plain", "bob")
    yield "its replay once hidden", send("t-1", "stranger", "bob")
    yield "its replay once granted again", send("t-1", "sender", "bob")
    yield "its token with another input", send("t-1", "writer", "bob", templateId="t1")
    yield "its token from another caller", send("t-1", "writer")
    yield "a send that needs the template too", send("t-2", "writer", templateId="t1")
    yield "a send without a token", request("POST", "/w/w1/inboxes/i1/messages", {"x-caller": "sender"}, {})
    for mode in ("admin", "plain", "commit-first", "swallow", "swallow-quietly", "overwrite", "forget", "other"):
        for caller in ("admin", "granter", "plain"):
            yield f"{mode} by {caller}", grant(f"{mode}-{caller}", caller, mode)
            yield f"{mode} by {caller} again", grant(f"{mode}-{caller}", caller, mode)
    yield "a delete the handler had checked", grant("z-1", "admin", "admin", "alice")
    yield "its replay without that grant", grant("z-1", "granter", "admin", "alice")
    yield "its replay by a stranger", grant("z-1", "stranger", "admin", "alice")
    yield "its replay with it again", grant("z-1", "admin", "admin", "alice")
    yield "a delete whose check did not apply", grant("z-2", "admin", "plain", "alice")
    yield "its replay with fewer grants", grant("z-2", "granter", "plain", "alice")
    yield "a listing that changes state", request("POST", "/w/w1/archive", {"x-caller": "every", "x-keyed-by": "eve"}, {"clientToken": "a-1"})
    yield "its replay to one who sees less", request("POST", "/w/w1/archive", {"x-caller": "reader", "x-keyed-by": "eve"}, {"clientToken": "a-1"})
    yield "its replay to one who sees as much", request("POST", "/w/w1/archive", {"x-caller": "every", "x-keyed-by": "eve"}, {"clientToken": "a-1"})
    yield "a replay while the grants cannot be read", grant("z-1", "down", "admin", "alice")


def conditions():  # permissions_conditions.rs
    everything = {
        "color": "red-wire", "level": 2, "urgent": True, "count": 3, "label": "a", "ratio": 0.1, "seatId": "s1", "otherRoom": "r2", "otherSeat": "s9", "target": {"seat": {"seatId": "s2"}},
    }
    bodies = [
        {}, {"note": "n"}, {"note": ""}, everything, {"note": "n", "count": 3}, {"note": "n", "otherRoom": "r2"}, {"note": "n", "otherSeat": "s9"}, {"note": "n", "otherRoom": "r2", "otherSeat": "s9"},
        {"note": "n", "target": {"current": {}}}, {"note": "n", "target": {"seat": {"seatId": "s2"}}},
        *({"note": "n", "count": count, "label": label} for count, label in ((3, "a"), (3, "b"), (3, "c"), (4, "a"))),
        *({"note": "n", name: value} for name, value in (
            ("color", "red-wire"), ("color", "blue-wire"), ("color", "RED"), ("level", 2), ("level", 1), ("urgent", True), ("urgent", False), ("ratio", 0.1), ("ratio", 0.2), ("ratio", 0.10000000001),
            ("exact", 2.5), ("exact", 2.50000000001), ("seatId", "s1"), ("seatId", ""),
        )),
    ]
    for body in bodies:
        for place in range(11 if body is everything else 4):
            yield f"{json.dumps(body)} with check {place} denied", request("POST", "/rooms/r1/configure", {"x-deny": str(place)}, body)
    for check in ("seat:sit on seat(r1, s1)", "seat:swap on seat(r2, s9)", "seat:reserve on seat(r1, s2)", "room:enter on room(r1)", "seat:swap on seat(r1, s9)"):
        yield f"everything with {check} denied", request("POST", "/rooms/r1/configure", {"x-deny": check}, everything)
    for check in ("", "room:enter on room(r1)", "room:lock-on on room(r1)", "annex:lock on onRoom(r1, a1)"):
        yield f"wire with {check!r} denied", request("POST", "/rooms/r1/wire", {"x-deny": check}, {"annexId": "a1"})


def desk():  # permissions_not_found.rs
    for caller in ("member", "reader", "suspended", "stranger", None):
        by = {"x-caller": caller}
        for path in ("/w/w1", "/w/w7", "/w/w8", "/w/w9", "/w/w1/rooms", "/w/w9/rooms", "/w/w1/rooms/r1", "/w/w1/rooms/r9", "/me?home=w1", "/me?home=w8", "/me?home=w9", "/me"):
            # Rust's `w7` answers without naming an instance, which no helper of Blood's can.
            if path != "/w/w7":
                yield f"GET {path} by {caller}", request("GET", path, by)
        yield f"rename by {caller}", request("POST", "/w/w1/rooms/r1/rename", by, {})
        yield f"MCP by {caller}", tool("GetRoom", {"workspaceId": "w1", "roomId": "r9"}, x_caller=caller)
        yield f"MCP lists by {caller}", tool("ListRooms", {"workspaceId": "w1"}, x_caller=caller)


def permissions_versions():  # permissions_versions.rs
    for release in ("v1", "v2"):
        for grant in ("", "shelf:count", "note:read", "note:read,shelf:count"):
            for path in ("/shelves/s1/notes/n1", "/shelves/s1/count"):
                yield f"{path} at {release} with {grant!r}", released("GET", path, release, x_grant=grant)


def every_tool(**headers):
    """The endpoint's answers whatever it exposes."""
    yield "initialize", rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}, **headers)
    yield "tools/list", rpc("tools/list", {}, **headers)
    for name in ("Ping", "Status", "GetCity", "ListCities", "CreateCity", "PutCityPhoto", "put_city_photo", "Lookup", "describe", "nothing"):
        yield f"call {name}", tool(name, {}, **headers)
    yield "a city that is not there", tool("GetCity", {"cityId": "c-00000099"}, **headers)
    yield "a city that is not there, looked up", tool("Lookup", {"cityId": "c-00000099"}, **headers)


def mcp_tools():  # mcp.rs
    yield from every_tool()


def mcp_limits():  # mcp.rs
    yield from every_tool()
    for size in (0, 250, 300, 301, 5000):
        ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        yield f"{size} bytes", request("POST", "/mcp", JSON, ping.ljust(size))
    for city in ("a", "SecretCity" * 9):
        yield f"an output for {city}", tool("CreateCity", {"name": city, "expectedRevision": 12})
    yield "a page of nothing", tool("ListCities", {"maxResults": 1, "tags": ["none"]})


def mcp_origins():  # mcp.rs
    at = lambda method, body="", path="/agents/mcp", **headers: request(method, path, {**JSON, **{name.replace("_", "-"): value for name, value in headers.items()}}, body)
    say = lambda method, params=None, id=1, **more: json.dumps({"jsonrpc": "2.0", "id": id, "method": method, **({} if params is None else {"params": params}), **more})
    for method in ("GET", "DELETE", "PUT", "HEAD", "OPTIONS"):
        yield method, at(method, "invalid" if method == "PUT" else "")
    yield "the usual path", at("POST", say("ping"), path="/mcp")
    for origin in ("https://agent.example", "https://AGENT.example", "https://agent.example/", "https://agent.example:443", "http://agent.example", "https://other.example", "null", ""):
        yield f"the origin {origin!r}", at("POST", say("ping"), origin=origin)
    for kind in ("application/json; charset=utf-8", "APPLICATION/JSON", "text/plain", "application/json-rpc", "", None):
        yield f"the content type {kind!r}", at("POST", say("ping"), content_type=kind)
    for version in ("2025-03-26", "2025-06-18", "2025-11-25", "2024-11-05", "unsupported", ""):
        yield f"the protocol version {version!r}", at("POST", say("ping"), mcp_protocol_version=version)
        yield f"initialize with {version!r}", at("POST", say("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}))
    for title, body in (
        ("an unknown method", say("unknown", {})), ("an unknown tool", say("tools/call", {"name": "unknown"})), ("the operation of a renamed tool", say("tools/call", {"name": "PutCityPhoto"})), ("arguments in a list", say("tools/call", {"name": "Ping", "arguments": []})),
        ("a cursor", say("tools/list", {"cursor": "x"})), ("initialize with nothing", say("initialize", {})), ("a list of params", say("tools/list", [])), ("text params", say("ping", "x")), ("a notification", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})),
        ("an unknown notification", json.dumps({"jsonrpc": "2.0", "method": "notifications/other"})), ("a null id", say("ping", id=None)), ("an id that is an object", say("ping", id={})), ("a big id", say("ping", id=12345678901234567890)), ("an id that is text", say("ping", id="a")),
        ("a response", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})), ("no method", json.dumps({"jsonrpc": "2.0", "id": 1})), ("a method that is a number", json.dumps({"jsonrpc": "2.0", "id": 1, "method": 1})), ("no version", json.dumps({"id": 1, "method": "ping"})),
        ("a batch", "[" + say("ping") + "]"), ("text", "invalid"), ("nothing", ""), ("a member given twice", '{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}'), ("a tool's name given twice", '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"Ping","name":"Status"}}'),
        ("a call with metadata", say("tools/call", {"name": "Ping", "arguments": {}, "_meta": {"progressToken": 1}})), ("a call of no name", say("tools/call", {"arguments": {}})), ("a call with null arguments", say("tools/call", {"name": "Ping", "arguments": None})),
    ):
        yield title, at("POST", body)


AGENT = {"host": "API.example:443", "origin": "https://agent.example"}


def mcp_browser():  # mcp_browser.rs
    asked = lambda *more, **headers: request("OPTIONS", "/mcp", {**AGENT, "access-control-request-method": "POST", **{name.replace("_", "-"): value for name, value in headers.items()}}).replace(b"\r\n\r\n", "".join(f"\r\n{line}" for line in more).encode() + b"\r\n\r\n")
    yield "a preflight", asked()
    yield "a preflight with every header", asked(access_control_request_headers="content-type, AUTHORIZATION, MCP-Protocol-Version, X-Extra")
    yield "a preflight with an unknown header", asked(access_control_request_headers="authorization, x-unknown")
    yield "a preflight with an unknown header on a line of its own", asked("access-control-request-headers: x-unknown", access_control_request_headers="authorization")
    yield "a preflight with an empty header", asked(access_control_request_headers="authorization,,x-extra")
    yield "a preflight for a private network", asked(access_control_request_private_network="true")
    for title, headers in (
        ("without an origin", {"origin": None}), ("from another origin", {"origin": "https://other.example"}), ("for a GET", {"access_control_request_method": "GET"}), ("for post in small letters", {"access_control_request_method": "post"}), ("without a method", {"access_control_request_method": None}),
        ("to another host", {"host": "api.example"}), ("to a bad host", {"host": "bad.example:443"}),
    ):
        yield f"a preflight {title}", asked(**headers)
    for line in ("origin: https://agent.example", "access-control-request-method: GET"):
        yield f"a preflight with another {line}", asked(line)
    ping = lambda **headers: rpc("ping", **{**AGENT, **headers})
    for host in ("API.example:443", "api.example", "bad.example:443", ""):
        yield f"a ping to {host!r}", ping(host=host, authorization="Bearer good")
        yield f"a broken body to {host!r}", request("POST", "/mcp", {**AGENT, "host": host}, "invalid")
    for credentials in (None, "Bearer bad", "Bearer limited", "Bearer offline", "Bearer good", "bEaReR good", "Bearer  good", "Bearer", "Bearer ", "Basic good", "good", "Bearer good, Bearer good", "Bearer g\u00f6\u00f6d"):
        yield f"the credential {credentials!r}", ping(authorization=credentials)
    yield "two credentials", ping(authorization="Bearer good").replace(b"authorization: Bearer good", b"authorization: Bearer good\r\nauthorization: Bearer good")
    yield "another origin with a credential", ping(origin="https://other.example", authorization="Bearer good")
    yield "no origin with a credential", ping(origin=None, authorization="Bearer good")
    yield "a credential in the query", request("POST", "/mcp?access_token=good", {**AGENT}, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
    yield "an operation of the service", request("GET", "/ping", AGENT)
    for method in ("GET", "HEAD", "POST", "OPTIONS"):
        yield f"{method} of the discovery document", request(method, "/.well-known/oauth-protected-resource/mcp", {"origin": "https://any.example"})
    yield "a discovery document at the root", request("GET", "/.well-known/oauth-protected-resource")


def mcp_scopes():  # mcp_browser.rs
    yield "the discovery document", request("GET", "/.well-known/oauth-protected-resource/mcp")
    for token in ("good", "limited"):
        for title, raw in every_tool(authorization=f"Bearer {token}"):
            yield f"{title} with {token}", raw


def mcp_custom():  # mcp_custom_tools.rs
    call = lambda args: tool("describe", args)
    yield "the tools", rpc("tools/list")
    for args in ({}, {"graph": "private graph"}, {"graph": {"a": [1, 2.5, None]}}, {"labels": {"private key": "private value"}}, {"labels": {"a": 1, "b": 2}}, {"labels": []}, {"labels": {"a": 1.0}}, {"labels": {"a": 1.5}}, {"more": 1}, *({"mode": mode} for mode in ("internal", "invalid", "tool", "invalid-refusal", "401", "403", "bad", "other", 5))):
        yield f"describe {json.dumps(args)}", call(args)
    yield "describe with a list", tool("describe", [])
    yield "describe without arguments", rpc("tools/call", {"name": "describe"})
    yield "an operation beside it", tool("GetCity", {"cityId": "c-00000099"})
    yield "an operation that is not exposed", tool("Ping", {})


def mcp_custom_numbers():  # mcp_custom_tools.rs
    raw_call = lambda raw_args: request(
        "POST",
        "/mcp",
        {**JSON, "host": "api.example", "origin": "https://agent.example", "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"},
        f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"numbers","arguments":{raw_args}}}}}',
    )
    almost_one = "1." + "0" * 400 + "1"
    yield "the tools", rpc("tools/list")
    for label, args in (
        ("int 1e309", '{"int": 1e309}'),
        ("int -1e309", '{"int": -1e309}'),
        ("int 1e1000000000", '{"int": 1e1000000000}'),
        ("int 1e-325", '{"int": 1e-325}'),
        ("int 1e-999", '{"int": 1e-999}'),
        ("int almost one", f'{{"int": {almost_one}}}'),
        ("step 1e-325", '{"step": 1e-325}'),
        ("exact 1e309", '{"exact": 1e309}'),
        ("choice 1e309", '{"choice": 1e309}'),
        ("map 1e-325", '{"map": {"k": 1e-325}}'),
        ("list duplicate 1e309", '{"list": [1e309, 10e308]}'),
        ("valid spellings", '{"int": 1.0, "step": 0.3, "exact": 100e-2, "choice": 1e2}'),
        ("free 1e309", '{"free": 1e309}'),
        ("free 1e-325", '{"free": 1e-325}'),
        ("free 1e1000000000", '{"free": 1e1000000000}'),
        ("emitBadOutput", '{"emitBadOutput": true}'),
        ("emitTinyOutput", '{"emitTinyOutput": true}'),
    ):
        yield label, raw_call(args)


# Each side of every size where Rust changes notation, for a `float` and a `double`, and values whose
# `f64` spelling is longer than their own.
AWKWARD = (
    "0", "-0", "-0.0", "1", "-1", "0.1", "0.333333333333", "16777216", "16777217", "3.4028235e38", "-3.4028235e38",
    "1.1754944e-38", "1.1754942e-38", "1e-45", "1e-7", "9.999999e-7", "1e-6", "0.000009999999", "0.00001", "999999900000",
    "1000000000000", "9999999000000", "1e13", "1e14", "1e15", "1e16", "1e17", "25000000000000", "1e38", "123456789e-30",
)
# The same of a `double`.
AWKWARD_DOUBLE = ("-0.0", "1", "0.1", "1e-6", "0.00001", "1e15", "1e16", "1e300", "5e-324", "1.7976931348623157e308")


def floats():  # e2e/floats: what both write of a `float`, and numbers too large for one (Rust mcp_numbers.rs)
    def call(arguments, tool="Measure"):
        return request(
            "POST",
            "/mcp",
            {**JSON, "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"},
            f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"{tool}","arguments":{arguments}}}}}',
        )

    def echo(label="1", query="", headers=None, body="{}"):
        return request("POST", f"/echo/{label}{query}", {**JSON, **(headers or {})}, body)

    def body(number, extra=""):
        nested = f'{{"value":{number},"named":{{"b":{number},"a":{number}}},"next":{{"value":{number}}}}}'
        return (f'{{"single":{number},"singles":[{number},{number}],"gaps":[null,{number}],"distinct":[{number}],"named":{{"z":{number},"a":{number}}},'
                f'"choice":{{"singles":[{number}]}},"nested":{nested},"assumed":{number},"huge":{number},"negativeZero":{number},"whole":{number}{extra}}}')

    yield from unique_lists()
    yield "the tools", rpc("tools/list")
    powers = [f"1e{exponent}" for exponent in range(-45, 39)]
    every = ",".join(powers + [f"-{number}" for number in powers])
    yield "every power of ten in a body", echo(body=f'{{"singles":[{every}],"gaps":[{every}]}}')
    yield "every power of ten in the query and a header", echo(query="?" + "&".join(f"qs={number}" for number in powers), headers={"x-singles": ", ".join(powers)})
    yield "every power of ten over MCP", call(f'{{"label":1,"singles":[{every}]}}', "Echo")
    yield "nothing sent but what is required", echo()
    for number in AWKWARD:
        yield f"{number} in a body", echo(body=body(number))
        yield f"{number} in a union", echo(body=f'{{"choice":{{"single":{number}}}}}')
        yield f"{number} in the path, query and headers", echo(number, f"?q={number}&qs={number}&qs={number}", {"x-single": number, "x-singles": f"{number}, {number}"})
        yield f"{number} in an error", echo(headers={"x-single": number, "x-singles": f"{number}, {number}"}, body=f'{{"refuse":true,"single":{number},"singles":[{number}]}}')
        yield f"{number} over MCP", call(f'{{"label":{number},"query":{number},"header":{number},"headers":[{number}],"single":{number},"named":{{"a":{number}}}}}', "Echo")
    for number in AWKWARD_DOUBLE:
        yield f"double {number}", echo(query=f"?d={number}", headers={"x-double": number}, body=f'{{"choice":{{"double":{number}}},"precise":{number}}}')
        yield f"double {number} over MCP", call(f'{{"needed":{number},"double":{number},"doubles":[{number}],"gaps":[{number}]}}')
    for number in ("1e39", "-1e39", "3.4028236e38", "NaN", "inf", "x"):
        yield f"{number} in the path", echo(number)
        yield f"{number} in the query", echo(query=f"?q={number}")
        yield f"{number} in a header", echo(headers={"x-single": number})
    for member, number in (("ranged", "1e20"), ("ranged", "1.0000001e20"), ("ranged", "-1e38"), ("small", "0.1"), ("small", "0.5"), ("small", "0.7"), ("small", "0.099999994"), ("small", "1e-45")):
        yield f"{member} {number}", echo(body=f'{{"{member}":{number}}}')
    for items in ("[0.1,0.1]", "[0,-0.0]", "[1,1.0]", "[1e38,100000000000000000000000000000000000000]", "[1,2]"):
        yield f"distinct {items}", echo(body=f'{{"distinct":{items}}}')
    members = {
        "needed": "{}", "single": "{}", "double": "{}", "cleared": "{}",
        "doubles": "[1,{}]", "singles": "[1,{}]", "gaps": "[null,{}]",
    }
    numbers = (
        "1e309", "-1e309", "1e1000000000", "1.7976931348623159e308", "1.7976931348623157e308", "-1e308", "1e39", "-1e39",
        "3.4028235e38", "3.4028236e38", "1e38", "1e-50", "1e-400", "0e999999999999", "null", '"1"', "1",
    )
    for member, shape in members.items():
        for number in numbers:
            needed = "" if member == "needed" else '"needed":1,'
            yield f"{member} {number}", call(f'{{{needed}"{member}":{shape.format(number)}}}')


# Unique lists whose items are written two ways, or differ only as text: each is one list of `Lists`.
# `items must be unique` compares what was read, and over MCP the schema compares what was sent first.
TWICE = {
    "floats": ("[0.1,0.1000000001]", "[16777216,16777217]", "[1e-46,0]", "[0,-0.0]", "[0.0,-0.0]", "[1,1.0]", "[1,1e0]", "[0.1,0.2]", "[0.1,0.1,\"x\"]", '["x",0.1,0.1]', '[0.1,"x",0.1]', "[0.1,0.1000000001,1e39]", "[1e39,0.1,0.1]", "[0.1,0.2,0.1000000001]"),
    "doubles": ("[0.1,0.1000000000000000000001]", "[9007199254740992,9007199254740993]", "[0,-0.0]", "[1,1.0]", "[1e-400,0]", "[0.1,0.1000000001]"),
    "times": (
        '["2026-01-02T03:04:05Z","2026-01-02T03:04:05+00:00"]', '["2026-01-02T03:04:05Z","2026-01-02T03:04:05.000Z"]',
        '["2026-01-02T03:04:05.5Z","2026-01-02T03:04:05.500Z"]', '["2026-01-02T03:04:05Z","2026-01-02T04:04:05+01:00"]',
        '["2026-01-02T03:04:05Z","2026-01-02t03:04:05z"]', '["2026-01-02T03:04:05Z","2026-01-02T03:04:05.000000000001Z"]',
        '["2026-01-02T03:04:05Z","2026-01-02T03:04:06Z"]',
    ),
    "epochs": ("[1,1.0]", "[1.5,1.500]", "[1,1.0000000001]", "[10,1e1]", "[1,1.0000000000001]", "[1,2]"),
    "dates": ('["Fri, 02 Jan 2026 03:04:05 GMT","Fri, 02 Jan 2026 03:04:05 GMT"]', '["Fri, 02 Jan 2026 03:04:05 GMT","Fri, 2 Jan 2026 03:04:05 GMT"]'),
    "blobs": ('["AQ==","AQ=="]', '["AQ==","AR=="]', '["AQ==","AQ"]', '["AQI=","AQI"]', '["AQ==","Ag=="]'),
    # Not `-0`, which Rust refuses as floating point and Blood reads as the integer 0.
    "integers": ("[1,1]", "[1,1.0]", "[1,1e0]", "[0,-0.0]", "[1,2]"),
    "longs": ("[1,1]", "[1,1.0]", "[9007199254740992,9007199254740993]"),
    "booleans": ("[true,true]", "[true,false]"),
    "strings": ('["a","\\u0061"]', '["a","A"]'),
    "levels": ("[1,1]", "[1,1.0]", "[1,2]"),
    "bigIntegers": ("[1,1.0]", "[100,1e2]", "[0,-0]", "[9007199254740992,9007199254740993]", "[123456789012345678901234567890,123456789012345678901234567891]"),
    "decimals": ("[1.0,1.00]", "[100,1e2]", "[0,-0.0]", "[0.1,0.1000000000000000000001]", "[9007199254740992,9007199254740993]"),
    "documents": ("[1,1.0]", "[0.1,0.1000000001]", "[0.1,0.1000000000000000000001]", '[{"a":1,"b":2},{"b":2,"a":1.0}]', '[{"a":1,"a":2},{"a":2}]', '["2026-01-02T03:04:05Z","2026-01-02T03:04:05+00:00"]', "[null,null]", "[{},{\"a\":null}]"),
    "items": (
        '[{"value":0.1},{"value":0.1000000001}]', '[{"amount":0.1},{"amount":0.1000000000000000000001}]',
        '[{"at":"2026-01-02T03:04:05Z"},{"at":"2026-01-02T03:04:05+00:00"}]', '[{"data":"AQ=="},{"data":"AQ=="}]',
        '[{},{"other":1}]', '[{"value":1},{"value":1.0,"other":true}]', '[{},{"value":null}]', '[{},{"cleared":null}]', '[{},{"title":null}]',
        '[{},{"extra":null}]', '[{},{"list":[]}]', '[{"list":[0.1]},{"list":[0.1000000001]}]', '[{"title":"a","value":1},{"value":1,"title":"a"}]',
        '[{"value":1},{"value":2}]',
    ),
    "lists": ("[[0.1],[0.1000000001]]", "[[],[]]", "[[0,1],[-0.0,1]]", "[[1,2],[2,1]]"),
    "maps": ('[{"a":0.1},{"a":0.1000000001}]', '[{"a":1,"b":2},{"b":2,"a":1}]', '[{"a":1,"a":2},{"a":2}]', '[{"a":1},{"b":1}]'),
    "choices": ('[{"single":0.1},{"single":0.1000000001}]', '[{"double":0.1},{"double":0.1000000000000000000001}]', '[{"singles":[0.1]},{"singles":[0.1000000001]}]', '[{"single":1},{"double":1}]'),
    "gaps": ("[null,null]", "[0.1,null,0.1000000001]", "[null,0,-0.0]", "[null,1]"),
}


def unique_lists():
    def body(path, lists):
        return request("POST", path, JSON, f'{{"lists":{lists}}}')

    def call(tool_name, arguments):
        return request(
            "POST",
            "/mcp",
            {**JSON, "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-06-18"},
            f'{{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{{"name":"{tool_name}","arguments":{arguments}}}}}',
        )

    for member, lists in TWICE.items():
        for items in lists:
            one = f'{{"{member}":{items}}}'
            yield f"echo {member} {items}", body("/unique", one)
            yield f"count {member} {items}", body("/count", one)
            yield f"MCP echo {member} {items}", call("Unique", f'{{"lists":{one}}}')
            yield f"MCP count {member} {items}", call("Count", f'{{"lists":{one}}}')
    for values in (("0.1", "0.1000000001"), ("16777216", "16777217"), ("1", "1.0"), ("0", "-0.0"), ("1", "2")):
        yield f"query {values}", request("POST", "/count?" + "&".join(f"f={value}" for value in values), JSON, "{}")
        yield f"header {values}", request("POST", "/count", {**JSON, "x-floats": ", ".join(values)}, "{}")
    for values in (("2026-01-02T03:04:05Z", "2026-01-02T03:04:05.000Z"), ("2026-01-02T03:04:05Z", "2026-01-02T03:04:06Z")):
        yield f"query times {values}", request("POST", "/count?" + "&".join(f"t={value}" for value in values), JSON, "{}")


def mcp_custom_secured():  # mcp_custom_tools.rs
    at = {"host": "api.example", "origin": "https://agent.example"}
    for token in ("full", "limited", "bad", None):
        # Each file has its own `limited`: here the Blood service calls it `base`.
        sent = lambda raw: raw if token != "limited" else (raw, raw.replace(b"Bearer limited", b"Bearer base"))
        who = {**at, "authorization": token and f"Bearer {token}"}
        yield f"the tools for {token}", sent(rpc("tools/list", **who))
        for args in ({}, {"labels": {"s": "bad"}}, {"mode": "401"}, {"mode": "403"}, {"mode": "tool"}, {"mode": "internal"}):
            yield f"describe {json.dumps(args)} for {token}", sent(tool("describe", args, **who))
        yield f"an unknown tool for {token}", sent(tool("other", {}, **who))
    for host, origin in (("other", "https://agent.example"), ("api.example", "https://other")):
        yield f"{host} from {origin}", tool("describe", {}, host=host, origin=origin, authorization="Bearer full")
    yield "the discovery document", request("GET", "/.well-known/oauth-protected-resource/mcp")


def mcp_tokens():  # mcp_auth.rs, mcp_authorization_server_metadata.rs
    resource = "https://api.example.com/mcp"
    ping = lambda *tokens: rpc("ping", authorization="@").replace(b"authorization: @\r\n", "".join(f"authorization: Bearer {token}\r\n" for token in tokens).encode())
    good = lambda issuer="ec", without=(), **claims: minted(issuer, "access", without, **{"aud": resource, "scope": "weather/mcp", **claims})
    yield "no token", ping()
    yield "a token", ping(good())
    yield "a token twice", ping(*[good()] * 2)
    yield "a malformed token", ping("malformed")
    yield "a token for no resource", ping(good(without=("aud",)))
    for claim, values in {
        "aud": ([resource], "https://other.example", [resource, "https://other.example"], [], None, f"{resource}/"), "scope": ("openid", "openid weather/mcp", "", "weather/mcpx", ["weather/mcp"], None), "exp": (1,), "client_id": ("other",), "token_use": ("id",),
        "iss": ("https://wrong.example",), "nbf": (9999999999,),
    }.items():
        for value in values:
            yield f"a token whose {claim} is {json.dumps(value)}", ping(good(**{claim: value}))
    yield "a token of an issuer out of reach", ping(good("down"))
    yield "an ID token", ping(minted("ec", "id", aud=resource, scope="weather/mcp"))
    yield "the tools", rpc("tools/list", authorization=f"Bearer {good()}")
    yield "a tool", tool("Ping", {}, authorization=f"Bearer {good()}")
    yield "a tool that asks for more", tool("put_city_photo", {}, authorization=f"Bearer {good()}")
    yield "a tool whose scope the token has", tool("put_city_photo", {"cityId": "c-00000099", "photo": "YWJj"}, authorization=f"Bearer {good(scope='weather/mcp weather/photos:write')}")
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/mcp", "/.well-known/openid-configuration"):
        for method in ("GET", "HEAD", "POST", "OPTIONS"):
            yield f"{method} {path}", request(method, path, {"origin": "https://any.example"})


OAUTH_API, OAUTH_CALLBACK, OAUTH_FORM = "https://api.example.com", "https://client.example/callback", "application/x-www-form-urlencoded"
OAUTH_AT = {"host": "api.example.com", "origin": "https://client.example"}
OAUTH_DOCUMENTS = ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server")
CURSOR_APP, CURSOR_WEB = "cursor://anysphere.cursor-mcp/oauth/callback", "https://www.cursor.com/agents/mcp/oauth/callback"


def oauth_authorization(client, drop=(), more="", **changed):
    fields = {
        "client_id": client, "redirect_uri": OAUTH_CALLBACK, "resource": f"{OAUTH_API}/mcp", "scope": "weather/mcp weather/photos:write", "response_type": "code", "code_challenge_method": "S256",
        "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", "state": "one & two", **changed,
    }
    return "/oauth/authorize?" + urllib.parse.urlencode({name: value for name, value in fields.items() if name not in drop}) + more


def oauth_queried(query):
    return dict(urllib.parse.parse_qsl(query))


def oauth_query(url):
    return oauth_queried(urllib.parse.urlsplit(url).query)


def oauth_exchange(client, code, **changed):
    return urllib.parse.urlencode({"grant_type": "authorization_code", "client_id": client, "code": code, "code_verifier": "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk", "redirect_uri": OAUTH_CALLBACK, "resource": f"{OAUTH_API}/mcp", **changed})


def oauth_get(path, **headers):
    return request("GET", path, {"host": "API.example.com", **headers})


def oauth_post(path, body, kind=OAUTH_FORM, **headers):
    return request("POST", path, {**OAUTH_AT, "content-type": kind, **{name.replace("_", "-"): value for name, value in headers.items()}}, body)


def oauth_located(address, path):
    return re.search(r"(?im)^location: (\S+)", exchange(address, oauth_get(path))[0]).group(1)


def oauth_decide(address, how, tx, subject="service-account"):
    return exchange(address, request("POST", f"/console/{how}?tx={tx}&subject={subject}"))[1].decode()


def mcp_oauth(rust, blood):  # mcp_oauth_server.rs, one story
    API, CALLBACK, FORM, at = OAUTH_API, OAUTH_CALLBACK, OAUTH_FORM, OAUTH_AT
    get, post, authorization, located, query, decide = oauth_get, oauth_post, oauth_authorization, oauth_located, oauth_query, oauth_decide
    # Clients that refresh ask for it by name: an omitted list means codes alone.
    register = lambda **more: post("/oauth/register", json.dumps({"redirect_uris": [CALLBACK], "grant_types": ["authorization_code", "refresh_token"], **more}), "application/json")
    say = lambda method, params, token: request("POST", "/mcp", {"host": "api.example.com", "authorization": f"Bearer {token}"}, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    # What a sign-in needs of each server is asked for here, as the answers of one are of no use to the other.
    both = lambda ask: tuple(ask(address, clients[address]) for address in (rust, blood))

    def exchanged(address, client, subject="service-account", **changed):
        tx = query(located(address, authorization(client)))["tx"]
        code = query(decide(address, "approve", tx, subject))["code"]
        return urllib.parse.urlencode({**dict(urllib.parse.parse_qsl(oauth_exchange(client, code))), **changed})

    tokens = lambda address, client, subject="service-account": json.loads(exchange(address, post("/oauth/token", exchanged(address, client, subject)))[1])
    clients = {address: json.loads(exchange(address, register(token_endpoint_auth_method="none"))[1])["client_id"] for address in (rust, blood)}

    for path in OAUTH_DOCUMENTS:
        for method in ("GET", "HEAD", "POST", "OPTIONS"):
            yield f"{method} {path}", request(method, path, at)
    for path in ("/oauth/register", "/oauth/token", "/oauth/revoke"):
        for method, headers, origin in (("POST", "Content-Type", at["origin"]), ("POST", "content-type", at["origin"]), ("PUT", "Content-Type", at["origin"]), ("POST", "Content-Type, X-Example", at["origin"]), ("POST", None, at["origin"]), ("POST", "Content-Type", "https://other.example"), ("POST", "Content-Type", None)):
            yield f"a preflight of {path} for {method} with {headers} from {origin}", request("OPTIONS", path, {"host": "api.example.com", "origin": origin, "access-control-request-method": method, "access-control-request-headers": headers})
        yield f"{path} at another host", post(path, "bad", host="api.example.com:443")
        yield f"{path} from another origin", post(path, "bad", origin="https://other.example")
        yield f"{path} from no origin", post(path, "bad", origin=None)
        yield f"{path} as text", post(path, "bad", "text/plain")
        yield f"{path} with a charset", post(path, "bad", "application/json; charset=utf-8" if path.endswith("register") else f"{FORM}; charset=utf-8")
        yield f"{path} too long", post(path, "token=unknown&grant_type=password&pad=" + "x" * 16385, "application/json" if path.endswith("register") else FORM)
        yield f"GET {path}", get(path)
    for form in (
        "grant_type=password", "grant_type=refresh_token&grant%5ftype=password", "", "grant_type=", "grant_type=authorization_code", "grant_type=refresh_token", "grant_type=refresh_token&refresh_token=ort_none", "grant_type=refresh_token&refresh_token=ort_none&client_id=dcr_none", "grant_type=authorization_code&code=%FF",
        "grant_type=authorization_code&code=oac_none&client_id=dcr_none&redirect_uri=x&code_verifier=y&resource=z", "=",
    ):
        yield f"the token request {form!r}", post("/oauth/token", form)
    for form in ("token=a&token=b", "token=a&extra=%FF", "token=unknown", "token=", "", "token=a&token_type_hint=access_token", "token=a&client_id=dcr_none"):
        yield f"the revocation {form!r}", post("/oauth/revoke", form)
    for title, body in (("not JSON", "bad"), ("a list", "[]"), ("nothing", "{}"), ("a null method", json.dumps({"redirect_uris": [CALLBACK], "token_endpoint_auth_method": None})), ("a secret", json.dumps({"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "client_secret_basic"})),
                        ("no callback", json.dumps({"redirect_uris": []})), ("a callback that is text", json.dumps({"redirect_uris": CALLBACK}))):
        yield f"a registration of {title}", post("/oauth/register", body, "application/json")
    yield "a registration with a name", register(client_name="Example client")
    yield "one registration too many", register()
    for title, ask in (
        ("", {}), (" of an unknown client", {"client_id": "dcr_unknown"}), (" of a client URL that is not allowed", {"client_id": "https://other.example/id"}), (" of a known client URL", {"client_id": "https://client.example/metadata"}), (" of a known client URL with a native callback", {"client_id": "https://client.example/native", "redirect_uri": CURSOR_APP}), (" to another callback", {"redirect_uri": "https://other.example/callback"}),
        (" with another scope", {"scope": "forbidden weather/mcp"}), (" with no scope", {"drop": ("scope",)}), (" with an empty scope", {"scope": ""}), (" without a response type", {"drop": ("response_type",)}), (" for a token", {"response_type": "token"}), (" for another resource", {"resource": f"{API}/other"}),
        (" for no resource", {"drop": ("resource",)}), (" without a challenge", {"drop": ("code_challenge",)}), (" with a plain challenge", {"code_challenge_method": "plain"}), (" with a short challenge", {"code_challenge": "short"}), (" without a state", {"drop": ("state",)}), (" with a long state", {"state": "x" * 1025}),
        (" with two states", {"more": "&state=second"}), (" with an empty second state", {"more": "&state="}), (" in a fragment", {"more": "&response_mode=fragment"}), (" in the query", {"more": "&response_mode=query"}), (" with a broken escape", {"more": "&extra=%FF"}), (" with more", {"more": "&extra=1"}), (" that is long", {"more": "&pad=" + "x" * 16384}),
    ):
        yield f"an authorization{title}", both(lambda address, client: get(authorization(ask.get("client_id", client), ask.get("drop", ()), ask.get("more", ""), **{name: value for name, value in ask.items() if name not in ("client_id", "drop", "more")})))
    yield "POST to the authorization page", both(lambda address, client: post(authorization(client), ""))
    yield "an approval", both(lambda address, client: request("POST", f"/console/approve?subject=ada&tx={query(located(address, authorization(client)))['tx']}"))
    yield "a denial", both(lambda address, client: request("POST", f"/console/deny?tx={query(located(address, authorization(client)))['tx']}"))
    yield "a second decision", both(lambda address, client: request("POST", f"/console/deny?tx={[tx for tx in [query(located(address, authorization(client)))['tx']] if decide(address, 'deny', tx)][0]}"))
    yield "a code", both(lambda address, client: post("/oauth/token", exchanged(address, client)))
    yield "a code without the resource", both(lambda address, client: post("/oauth/token", re.sub("&resource=.*", "", exchanged(address, client))))
    for name, value in (("code_verifier", "x" * 43), ("code_verifier", "short"), ("redirect_uri", "https://client.example/other"), ("client_id", "dcr_other"), ("resource", f"{API}/other"), ("code", "oac_other"), ("client_secret", "s"), ("client_assertion", "a"), ("scope", "weather/mcp")):
        yield f"a code with the {name} {value:.12}", both(lambda address, client: post("/oauth/token", exchanged(address, client, **{name: value})))
    yield "a code twice", both(lambda address, client: post("/oauth/token", [form for form in [exchanged(address, client)] if exchange(address, post("/oauth/token", form))][0]))
    for credential in ("Basic dGVzdA==", "Bearer dGVzdA==", "malformed", ""):
        yield f"a code with the credential {credential!r}", both(lambda address, client: post("/oauth/token", exchanged(address, client), authorization=credential))
    yield "a code with a credential and a secret", both(lambda address, client: post("/oauth/token", exchanged(address, client, client_secret="s"), authorization="Basic dGVzdA=="))
    for subject in ("service-account", "banned"):
        access = {address: tokens(address, clients[address], subject)["access_token"] for address in (rust, blood)}
        yield f"the tools for {subject}", tuple(say("tools/list", {}, access[address]) for address in (rust, blood))
        yield f"who for {subject}", tuple(say("tools/call", {"name": "who", "arguments": {}}, access[address]) for address in (rust, blood))
        yield f"a photo for {subject}", tuple(say("tools/call", {"name": "put_city_photo", "arguments": {"cityId": "c-00000099", "photo": "YWJj"}}, access[address]) for address in (rust, blood))
    refresh = lambda token, client, more="": f"grant_type=refresh_token&client_id={client}&refresh_token={token['refresh_token']}{more}"
    for title, more in (("", ""), (" for less", "&scope=weather/mcp"), (" for more", "&scope=weather/mcp+weather/other"), (" for no scope", "&scope=&resource"), (" with two scopes", "&scope=&scope=weather/mcp"), (" for another resource", f"&resource={API}/other")):
        yield f"a refresh{title}", both(lambda address, client: post("/oauth/token", refresh(tokens(address, client), client, more)))
    yield "a refresh by another client", both(lambda address, client: post("/oauth/token", refresh(tokens(address, client), "dcr_other")))
    used = {address: tokens(address, clients[address]) for address in (rust, blood)}
    renewed = {address: json.loads(exchange(address, post("/oauth/token", refresh(used[address], clients[address])))[1]) for address in (rust, blood)}
    for address in (rust, blood):
        exchange(address, post("/oauth/token", refresh(used[address], clients[address])))
    yield "a refresh token used twice", both(lambda address, client: post("/oauth/token", refresh(used[address], client)))
    yield "the one that replaced it", both(lambda address, client: post("/oauth/token", refresh(renewed[address], client)))
    yield "the access token it came with", both(lambda address, _: say("ping", {}, renewed[address]["access_token"]))
    for title, client in (("another client", "dcr_other"), ("its client", None)):
        live = {address: tokens(address, clients[address])["access_token"] for address in (rust, blood)}
        yield f"a revocation by {title}", both(lambda address, own: post("/oauth/revoke", f"token={live[address]}&client_id={client or own}"))
        yield f"the token after a revocation by {title}", both(lambda address, _: say("ping", {}, live[address]))
    yield "no token", request("POST", "/mcp", {"host": "api.example.com"}, {"jsonrpc": "2.0", "id": 1, "method": "ping"})


def client_metadata():
    """What the clients of `runtime/oauth/testdata/clients` publish and send, by name, and Cursor's
    registration with a member changed."""
    folder = os.path.join(REPO, "runtime/oauth/testdata/clients")
    for file in sorted(os.listdir(folder)):
        if file.endswith(".json"):
            yield file.removesuffix(".json"), open(os.path.join(folder, file)).read()
    known = json.load(open(os.path.join(folder, "cursor-registration.json")))
    jwt, method, methods = "urn:ietf:params:oauth:grant-type:jwt-bearer", "token_endpoint_auth_method", "token_endpoint_auth_methods_supported"
    for changes in (
        *({"grant_types": value} for value in (["authorization_code"], ["authorization_code", jwt], [jwt, "refresh_token", "authorization_code"], ["authorization_code", "Refresh_Token"], ["authorization_code"] * 2, None, [], ["refresh_token"], ["implicit", "password"], ["AUTHORIZATION_CODE"], ["authorization_code "], "authorization_code", ["authorization_code", 1], {})),
        *({"response_types": value} for value in (["code", "none", "code token"], None, [], ["token"], ["code token"], "code")),
        *({method: value} for value in ("private_key_jwt", "client_secret_basic", "NONE", "", None, 1)),
        *({methods: value} for value in (["none"], None, [], ["private_key_jwt"], ["None"], "none", ["none", 1])),
        *({method: value, methods: ["private_key_jwt", "none"]} for value in ("private_key_jwt", "client_secret_post", "client_secret_basic", "anything", None)),
        {"scope": "unknown other", "contacts": ["a@b.example"], "client_name#fr": "Exemple", "jwks_uri": "https://client.example/keys", "made_up": {"nested": [1, None]}},
        *({"redirect_uris": [CURSOR_WEB] * count} for count in (1, 5, 6, 10, 11)), {"redirect_uris": [CURSOR_APP, "https://evil.example"]}, {"redirect_uris": [CURSOR_APP] * 2},
    ):
        yield f"cursor-registration with {json.dumps(changes):.160}", json.dumps({**known, **changes})
    yield "cursor-registration without grants", json.dumps({name: value for name, value in known.items() if name != "grant_types"})


def callbacks():
    """Spellings near Cursor's address and near those of the other rules, the same in every run."""
    draw, folded = random.Random(566), "\u0430\u0435\u200b\u3002\uff0f\u0130\u212a"
    yield from (
        "cursor:", "cursor://", "cursor:/x", "cursor:///x", "cursor://anysphere.cursor-mcp", f"{CURSOR_APP}/", f"{CURSOR_APP}?", f"{CURSOR_APP}?x=1", f"{CURSOR_APP}#", f"{CURSOR_APP}2", f" {CURSOR_APP}", f"{CURSOR_APP} ", f"{CURSOR_APP}\n",
        "CURSOR://anysphere.cursor-mcp/oauth/callback", "cursor://Anysphere.cursor-mcp/oauth/callback", "cursor://anysphere%2ecursor-mcp/oauth/callback", "cursor://anysphere.cursor-mcp:8787/oauth/callback", "cursor://user@anysphere.cursor-mcp/oauth/callback",
        "cursor://anysphere.cursor-mcp/x/../oauth/callback", "cursor://anysphere.cursor-mcp//oauth/callback", "cursor:/anysphere.cursor-mcp/oauth/callback", "cursors://anysphere.cursor-mcp/oauth/callback", "http://anysphere.cursor-mcp/oauth/callback", "vscode://anysphere.cursor-mcp/oauth/callback",
        "javascript://anysphere.cursor-mcp/oauth/callback", "example-app://sign-in/callback", "example-app://sign-in/other", "http://localhost:1/x", "http://127.0.0.1", "http://[::1]:80/", "https://localhost/", "https://127.1/", "https://example.com:443/", "https://example.com/?code=1",
        "https://xn--bcher-kva.example/", "https://xn--dca.example/", "https://xn--0va.example/", "https://xn--igb4h.example/", "https://xn--mgba3gch31f060k.example/", "https://xn--ab-j1t.example/", "https://xn--mgbb8i611i.example/", "https://xn--mgbb8i511i.example/", "https://xn--ngb073k.example/", "https://1.xn--5dbqzzl/", "https://a.xn--5dbqzzl/",
    )
    for number in range(400):
        text = draw.choice((CURSOR_APP, CURSOR_APP, CURSOR_WEB, "http://localhost:8787/callback", "https://xn--bcher-kva.example/cb"))
        for _ in range(draw.choice((1, 1, 2))):
            at, add = draw.randrange(len(text) + 1), draw.choice((chr(draw.randrange(1, 128)), draw.choice("./:?#%@\\[]"), draw.choice(folded), draw.choice(("%2e", "%2F", "//", "/../", "/./", "%61"))))
            text = draw.choice((text[:at] + add + text[at:], text[:at] + text[at + 1:], text[:at] + add + text[at + 1:], text[:at] + text[at:at + 1].swapcase() + text[at + 1:]))
        # The one address the URL standard changed since Rust's parser: see `redirect_tests`.
        if "^" not in text:
            yield text


def mcp_clients(rust, blood):  # real_client_tests.rs and clients/mod.rs of crucible-oauth, mcp_oauth_server.rs
    register = lambda metadata: oauth_post("/oauth/register", metadata, "application/json")
    enrolled = lambda metadata: {address: json.loads(exchange(address, register(metadata))[1])["client_id"] for address in (rust, blood)}
    both = lambda ask, clients: tuple(ask(address, clients[address]) for address in (rust, blood))
    for path in OAUTH_DOCUMENTS:
        for method in ("GET", "HEAD", "POST", "PUT", "OPTIONS"):
            yield f"{method} {path}", request(method, path, {"host": "api.example.com"})
        asked = {"host": "api.example.com", "origin": "https://unlisted.example", "access-control-request-method": "GET", "access-control-request-headers": "mcp-protocol-version"}
        yield f"a preflight of {path} by an unlisted page", request("OPTIONS", path, asked)
        yield f"a preflight of {path} for a POST", request("OPTIONS", path, {**asked, "access-control-request-method": "POST", "access-control-request-headers": "x-other"})
        yield f"a preflight of {path} at another host", request("OPTIONS", path, {**asked, "host": "evil.example"})
        yield f"{path} with a slash", request("GET", f"{path}/", {"host": "api.example.com"})
        yield f"a preflight of {path} with a slash", request("OPTIONS", f"{path}/", asked)
    for title, metadata in client_metadata():
        yield f"the registration {title}", register(metadata)

    def code(address, client, callback):
        tx = oauth_query(oauth_located(address, oauth_authorization(client, redirect_uri=callback)))["tx"]
        return oauth_query(oauth_decide(address, "approve", tx))["code"]

    # Each client signs in with each of its callbacks, and refreshes.
    known = dict(client_metadata())
    signed = [(name, known[name], json.loads(known[name])["redirect_uris"]) for name in ("chatgpt", "claude", "claude-code", "cursor", "cursor-registration", "vscode", "vscode-registration")]
    signed.append(("code-only", json.dumps({"redirect_uris": [CURSOR_APP, "example-app://sign-in/callback"], "grant_types": ["authorization_code"]}), [CURSOR_APP, "example-app://sign-in/callback"]))
    signed.append(("without grants", json.dumps({"redirect_uris": [OAUTH_CALLBACK]}), [OAUTH_CALLBACK]))
    for name, metadata, uris in signed:
        clients = enrolled(metadata)
        # `http://localhost/x` may be asked for at any port.
        for uri in [*uris, *(re.sub(r"^(http://[^/:]+)(:\d+)?", r"\1:51234", uri) for uri in uris if uri.startswith("http:"))]:
            yield f"{name}: an authorization for {uri}", both(lambda _, client: oauth_get(oauth_authorization(client, redirect_uri=uri)), clients)
            for how in ("approve", "deny"):
                yield f"{name}: {how} {uri}", both(lambda address, client: request("POST", f"/console/{how}?subject=ada&tx={oauth_query(oauth_located(address, oauth_authorization(client, redirect_uri=uri)))['tx']}"), clients)
            yield f"{name}: a code for {uri}", both(lambda address, client: oauth_post("/oauth/token", oauth_exchange(client, code(address, client, uri), redirect_uri=uri)), clients)
            tokens = {address: json.loads(exchange(address, oauth_post("/oauth/token", oauth_exchange(clients[address], code(address, clients[address], uri), redirect_uri=uri)))[1]) for address in (rust, blood)}
            yield f"{name}: a refresh for {uri}", both(lambda address, client: oauth_post("/oauth/token", f"grant_type=refresh_token&client_id={client}&refresh_token={tokens[address].get('refresh_token', 'ort_' + 'A' * 43)}"), clients)
            yield f"{name}: a ping for {uri}", both(lambda address, _: request("POST", "/mcp", {"host": "api.example.com", "authorization": f"Bearer {tokens[address]['access_token']}"}, {"jsonrpc": "2.0", "id": 1, "method": "ping"}), clients)
        yield f"{name}: another callback", both(lambda _, client: oauth_get(oauth_authorization(client, redirect_uri="https://evil.example/")), clients)

    app = enrolled(json.dumps({"redirect_uris": [CURSOR_APP]}))
    for title, changed in (("another scope", {"scope": "forbidden"}), ("no scope", {"drop": ("scope",)}), ("no response type", {"drop": ("response_type",)}), ("a plain challenge", {"code_challenge_method": "plain"}), ("a hostile state", {"scope": "x", "state": "x&code=fake#\r\nLocation: https://evil.example/\"><script>"})):
        yield f"a native callback with {title}", both(lambda _, client: oauth_get(oauth_authorization(client, **{"redirect_uri": CURSOR_APP, **changed})), app)
    for uri in callbacks():
        yield f"a registration for {uri!r}", register(json.dumps({"redirect_uris": [uri]}))
        yield f"an authorization for {uri!r}", both(lambda _, client: oauth_get(oauth_authorization(client, redirect_uri=uri)), app)
    for uri in (CURSOR_WEB, "", "CURSOR://anysphere.cursor-mcp/oauth/callback", f"{CURSOR_APP}/", f"{CURSOR_APP}?"):
        yield f"a native code redeemed for {uri!r}", both(lambda address, client: oauth_post("/oauth/token", oauth_exchange(client, code(address, client, CURSOR_APP), redirect_uri=uri)), app)
    for uri in (CURSOR_APP, OAUTH_CALLBACK, "javascript://host/callback", "example-app://sign-in/callback"):
        yield f"a cached client URL for {uri}", oauth_get(oauth_authorization("https://client.example/native", redirect_uri=uri))
    cached = {address: "https://client.example/native" for address in (rust, blood)}
    yield "a code of the cached client", both(lambda address, client: oauth_post("/oauth/token", oauth_exchange(client, code(address, client, CURSOR_APP), redirect_uri=CURSOR_APP)), cached)


def pages(rust, blood):  # page_tokens.rs
    for address in (rust, blood):
        for name in ("Lisbon", "Oslo", "Porto", "Quito", "Riga"):
            exchange(address, request("POST", "/cities", {"x-expected-revision": "7"}, {"name": name}))
    listed = lambda query="", caller="alice", tenant=None: request("GET", f"/cities?{query}", {"x-caller": caller, "x-tenant": tenant})
    token = lambda address, query, **who: json.loads(exchange(address, listed(query, **who))[1])["nextToken"]
    for query in ("", "maxResults=1", "maxResults=2", "maxResults=5", "maxResults=6", "maxResults=0", "maxResults=2&tag=Oslo&tag=Riga", "maxResults=1&tag=Oslo&tag=Riga", "nextToken=", "nextToken=c-00000002", "nextToken=p1.k9.AAAA", "nextToken=p1.k1.AAAA"):
        yield f"the listing {query!r}", listed(query)
    yield "a listing for no caller", listed("maxResults=1", caller=None)
    for title, query, who, then, whose in (
        ("the second page", "maxResults=2", {}, "maxResults=2", {}), ("a second page of another size", "maxResults=1&tag=Oslo&tag=Riga", {}, "maxResults=5&tag=Oslo&tag=Riga", {}), ("the last page", "maxResults=4", {}, "maxResults=4", {}),
        ("another caller", "maxResults=1", {}, "maxResults=1", {"caller": "bob"}), ("no caller", "maxResults=1", {}, "maxResults=1", {"caller": None}), ("fewer filters", "maxResults=1&tag=Oslo&tag=Riga", {}, "maxResults=1&tag=Oslo", {}),
        ("no filters", "maxResults=1&tag=Oslo&tag=Riga", {}, "maxResults=1", {}), ("filters in another order", "maxResults=1&tag=Oslo&tag=Riga", {}, "maxResults=1&tag=Riga&tag=Oslo", {}), ("the same tenant", "maxResults=1", {"tenant": "t-a"}, "maxResults=1", {"tenant": "t-a"}),
        ("another tenant", "maxResults=1", {"tenant": "t-a"}, "maxResults=1", {"tenant": "t-b"}), ("no tenant", "maxResults=1", {"tenant": "t-a"}, "maxResults=1", {}), ("a new tenant", "maxResults=1", {}, "maxResults=1", {"tenant": "t-a"}),
    ):
        yield f"a token, then {title}", tuple(listed(f"{then}&nextToken={token(address, query, **who)}", **whose) for address in (rust, blood))
    yield "a token and more", tuple(listed(f"nextToken={token(address, 'maxResults=1')}A") for address in (rust, blood))
    yield "a token twice", tuple(listed(f"nextToken={sealed}&nextToken={sealed}") for sealed in (token(address, "maxResults=1") for address in (rust, blood)))


def idempotency():  # idempotency.rs, one story
    create = lambda token, name="Oslo", caller="alice", tenant=None, revision="7", **more: request("POST", "/cities", {"x-expected-revision": revision, "x-caller": caller, "x-tenant": tenant}, {"name": name, **({} if token is None else {"clientToken": token}), **more})
    yield "a create", create("t-1")
    yield "its replay", create("t-1")
    yield "its replay with the members in another order", request("POST", "/cities", {"x-expected-revision": "7", "x-caller": "alice"}, {"clientToken": "t-1", "name": "Oslo"})
    yield "its replay with another revision", create("t-1", revision="8")
    yield "its token with another name", create("t-1", name="Bergen")
    yield "its token from another caller", create("t-1", caller="bob")
    yield "its token from no caller", create("t-1", caller=None)
    yield "that one's replay", create("t-1", caller=None)
    yield "its token by an invocation", request("POST", "/service/Weather/operation/CreateCity", {"x-caller": "alice"}, {"name": "Oslo", "clientToken": "t-1", "expectedRevision": 7})
    for tenant in ("t-a", "t-b", "t-a", "t-b"):
        yield f"a token in the tenant {tenant}", create("t-2", tenant=tenant)
    for token in (None, "", "a" * 65, "a" * 300, "a token", "\u00e9", "a\n", 5):
        yield f"the token {token!r:.20}", create(token)
    for step in ("fail-before", "name-taken", "fail-after", "abandon", "abandon-uncommitted", "abandon-and-succeed", "recommit", "abandon-the-second"):
        yield step, create(f"s-{step}", name=step)
        yield f"{step} again", create(f"s-{step}", name=step)
        yield f"{step} with another input", create(f"s-{step}", name=f"{step}-2")
    yield "MCP creates", tool("CreateCity", {"name": "Riga", "clientToken": "t-3"})
    yield "MCP replays", tool("CreateCity", {"name": "Riga", "clientToken": "t-3"})
    yield "MCP reuses the token", tool("CreateCity", {"name": "Quito", "clientToken": "t-3"})
    yield "MCP without a token", tool("CreateCity", {"name": "Quito"})


def observability():  # logging.rs
    echo = lambda body, query="mode=echo&flag": request("POST", f"/echo?{query}", {}, body)
    profile = {"name": "public", "password": "secret", "child": {"name": "child", "password": "secret"}}
    yield "every member", echo({
        "profile": profile, "profiles": [profile], "byName": {"one": profile}, "choice": {"profile": profile}, "hiddenKeys": {"secret": "value"}, "whole": {"value": "secret"}, "secretTarget": "secret",
    })
    yield "an error with members", echo({"profile": {"name": "fail", "password": "secret"}})
    yield "a sensitive arm", echo({"choice": {"secret": "secret"}})
    for query in ("", "mode=wrong&flag", "mode=echo", "mode=echo&flag", "mode=other", "flag&mode=echo", "mode=echo&flag=", "mode=echo&flag=1", "mode=oth%65r", "mode=other&mode=echo&flag", "mode=wrong&mode=other", "mode=other&ignored=%FF",
                  "mode=other&%GG=flag", "mode=echo&flag&ignored=%FF", "mode=echo&ignored=%FF", "mode=wrong&ignored=%FF", "mode=%FF&flag", "mode=echo&flag=%FF", "mode=other&flag=%FF"):
        yield f"the query {query!r}", echo({}, query)
    out_of_range = {
        "secretScores": {"hunter2": 99}, "privateScores": {"hunter3": 99}, "scores": {"visible": 99}, "scoreMaps": {"outer": {"hunter4": 99}}, "scoreMapList": [{"hunter5": 99}],
        "tierScores": {"gold": 99}, "privateTierScores": {"gold": 99}, "secretTierScores": {"gold": 99},
    }
    yield "scores out of range", echo(out_of_range)
    for member, scores in out_of_range.items():
        yield f"{member} out of range", echo({member: scores})
        yield f"{member} that are text", echo(json.loads(json.dumps({member: scores}).replace("99", '"hunter6"')))
        yield f"{member} that is text", echo({member: "hunter7"})
        yield f"{member} by an invocation", request("POST", "/service/Observability/operation/Echo", {}, {member: scores})
    for body in ({"whole": "hunter2"}, {"whole": {"value": 5}}, {"secretTarget": 5}, {"hiddenKeys": {"hunter2": 5}}, {"choice": {"secret": 5}}, {"choice": {"hunter2": "x"}}, {"profile": {"password": 5}}, {"tierScores": {"silver": 1}}, {"secretTierScores": {"silver": 1}}, {"hunter2": 1}):
        yield f"the body {json.dumps(body)}", echo(body)


def pages_versions(rust, blood):  # page_tokens_versions.rs, page_tokens.rs
    for path, item in (("/things", "things"), ("/tags", "tags")):
        for release in ("v1", "v2"):
            name = "token" if path == "/tags" else {"v1": "nextToken", "v2": "pageToken"}[release]
            yield f"the first page of {path} at {release}", released("GET", path, release)
            for size in ("0", "1", "4", "5", "9", "-1", "x"):
                yield f"{size} of {path} at {release}", released("GET", f"{path}?{'maxResults' if path == '/things' else 'limit'}={size}", release)
            # A server opens its own tokens alone: the two runtimes seal with different ciphers.
            tokens = [json.loads(exchange(address, released("GET", path, release))[1])[name] for address in (rust, blood)]
            other = "/tags?token" if path == "/things" else "/things?" + {"v1": "nextToken", "v2": "pageToken"}[release]
            for case, asked in (
                ("the second page of", lambda token: f"{path}?{name}={token}"), ("another prefix of", lambda token: f"{path}?{name}={token}&prefix=b"), ("a token cut short for", lambda token: f"{path}?{name}={token[:-1]}"),
                ("a token altered for", lambda token: f"{path}?{name}={token[:20]}{'B' if token[20] == 'A' else 'A'}{token[21:]}"), ("a token of the other listing than", lambda token: f"{other}={token}"),
            ):
                yield f"{case} {path} at {release}", tuple(released("GET", asked(token), release) for token in tokens)
            yield f"the other server's token for {path} at {release}", tuple(released("GET", f"{path}?{name}={token}", release) for token in reversed(tokens))
            for token in ("", "garbage", "k2.AAAA", "!!"):
                yield f"the token {token!r} for {path} at {release}", released("GET", f"{path}?{name}={token}", release)


def roles():  # roles_assigns.rs, one story
    put = lambda caller, principal, role, at="o-1", scope="organization", **more: request("PUT", f"/v1/organizations/{at}/role-bindings/{principal}", {"x-caller": caller}, {"role": role, "scope": scope, **more})
    revoke = lambda caller, principal, at="o-1", scope="organization", **more: request("POST", f"/v1/organizations/{at}/role-bindings/{principal}/revoke", {"x-caller": caller}, {"scope": scope, **more})
    for caller in ("ada", "olga", "key-1", "bob", "carol", "gina", "hank", "uma", "nobody", None):
        yield f"histories for {caller}", request("GET", "/v1/organizations/o-1/histories", {"x-caller": caller})
        yield f"another organization's histories for {caller}", request("GET", "/v1/organizations/o-2/histories", {"x-caller": caller})
    yield "an access admin may not make an owner", put("ada", "dora", "owner")
    yield "an access admin may give other roles", put("ada", "dora", "graphCreator")
    yield "an owner makes an owner", put("olga", "dora", "owner")
    yield "who then sees histories", request("GET", "/v1/organizations/o-1/histories", {"x-caller": "dora"})
    yield "ownership counts for nothing elsewhere", put("olga", "dora", "owner", at="o-2")
    yield "a key that holds an owner's role is no owner", put("key-1", "dora", "auditViewer")
    yield "an owner may not be replaced by an access admin", put("ada", "bob", "auditViewer")
    yield "nor may an owner replace another role", put("ada", "carol", "owner")
    yield "a replacement of one plain role by another", put("ada", "carol", "auditViewer")
    yield "an access admin may not revoke an owner", revoke("ada", "bob")
    yield "an access admin revokes a plain role", revoke("ada", "carol")
    yield "and again, with nothing left", revoke("ada", "carol")
    yield "an owner revokes an owner", revoke("olga", "bob")
    yield "a handler that forgets to ask", put("ada", "forget", "owner")
    yield "a role on a graph", put("olga", "eve", "graphAdmin", scope="graph", scopeId="g-2")
    yield "shows its history", request("GET", "/v1/organizations/o-1/histories", {"x-caller": "eve"})
    yield "a role nobody declared", put("olga", "eve", "nonsense")
    yield "a role at a scope it is not for", put("olga", "eve", "owner", scope="graph", scopeId="g-2")
    for caller in ("nobody", "uma", None):
        yield f"a binding by {caller}", put(caller, "dora", "auditViewer")
    yield "an operation not under test", request("GET", "/v1/organizations/o-1/usage", {"x-caller": "olga"})
    yield "an input that is no JSON object", request("PUT", "/v1/organizations/o-1/role-bindings/dora", {**JSON, "x-caller": "olga"}, "[]")


CASES = {
    "header-named": header_named, "header-required": header_required, "identity": identity, "additive": additive,
    "freeze-before": freeze, "freeze-after": freeze, "streams": streams, "clearable": clearable,
    "clearable-payloads": clearable_payloads, "sparse": sparse, "audience": audience, "auth": auth, "auth-modelled": auth_modelled,
    "auth-headers": auth_headers, "auth-keys": auth_keys, "auth-versions": auth_versions, "mail": mail, "mail-story": mail_story,
    "mail-shadow": mail, "mail-refusals": mail, "conditions": conditions, "desk": desk, "desk-shadow": desk,
    "permissions-versions": permissions_versions, "pages": pages, "pages-refusals": pages, "pages-versions": pages_versions, "idempotency": idempotency, "idempotency-tenants": idempotency, "observability": observability, "mcp-empty": mcp_tools, "mcp-chosen": mcp_tools, "mcp-visible": mcp_tools, "mcp-limits": mcp_limits,
    "mcp-origins": mcp_origins, "mcp-browser": mcp_browser, "mcp-scopes": mcp_scopes, "mcp-custom": mcp_custom, "mcp-custom-limits": mcp_custom, "mcp-custom-numbers": mcp_custom_numbers, "mcp-custom-plain": mcp_custom,
    "floats": floats, "mcp-custom-secured": mcp_custom_secured, "mcp-custom-hidden": mcp_custom_secured, "mcp-tokens": mcp_tokens, "mcp-oauth": mcp_oauth, "mcp-clients": mcp_clients, "roles": roles,
}

"""Requests to the services that Rust's tests drive in process, for `wire.differences`: those the
tests make, and more of the same kind. Each function covers the test file its comment names."""
import base64
import http.client
import json
import os

from wire import JSON, exchange, request, rpc, tool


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
    "permissions-versions": permissions_versions, "pages": pages, "pages-refusals": pages, "pages-versions": pages_versions, "idempotency": idempotency, "idempotency-tenants": idempotency, "observability": observability, "roles": roles,
}

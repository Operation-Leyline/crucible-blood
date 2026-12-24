"""Requests to the services that Rust's tests drive in process, for `wire.differences`: those the
tests make, and more of the same kind. Each function covers the test file its comment names."""
import json

from wire import JSON, request, rpc, tool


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


CASES = {
    "header-named": header_named, "header-required": header_required, "identity": identity, "additive": additive,
    "freeze-before": freeze, "freeze-after": freeze, "streams": streams, "clearable": clearable,
    "clearable-payloads": clearable_payloads, "sparse": sparse, "audience": audience,
}

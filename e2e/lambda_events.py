"""Lambda events given to the Rust and the Blood service by a Runtime API of our own, whose
answers must agree: status, headers, cookies, body, and how the answer was sent.

The events are those of the Rust tests that hand them to a service in process
(`e2e/weather-service/tests/lambda_*.rs`, `runner_lambda.rs`, `mcp_lambda.rs`, `framework.rs`, `request_meta.rs`)."""
import base64
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_cases import CURSOR_APP, OAUTH_DOCUMENTS, OAUTH_FORM, client_metadata, minted, oauth_authorization, oauth_exchange, oauth_query, oauth_queried
from wire import settled

# How long a service may take over one event.
PATIENCE = 20
PREFIX = "/2018-06-01/runtime"


class RuntimeApi:
    """The Lambda Runtime API: hands out one event at a time and keeps what is answered."""

    def __init__(self):
        self.events, self.answers, self.count = queue.Queue(), queue.Queue(), 0
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            # Else a client that waits to acknowledge the headers holds up the body.
            disable_nagle_algorithm = True

            def log_message(self, *_):
                pass

            def say(self, status, headers, body=b""):
                self.send_response(status)
                for name, value in {**headers, "Content-Length": str(len(body))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                event = api.events.get()
                if event is None:
                    self.close_connection = True
                    return
                name, body = event
                self.say(200, {
                    "Content-Type": "application/json",
                    "Lambda-Runtime-Aws-Request-Id": name,
                    "Lambda-Runtime-Deadline-Ms": str(int(time.time() * 1000) + 15000),
                    "Lambda-Runtime-Invoked-Function-Arn": "arn:aws:lambda:us-east-1:123456789012:function:e2e",
                }, body)

            def do_POST(self):
                body = self.body()
                self.say(202, {"Content-Type": "application/json"}, b'{"status":"OK"}')
                api.answers.put((self.path.removeprefix(PREFIX), {name.lower(): value for name, value in self.headers.items()}, body))

            def body(self):
                if self.headers.get("transfer-encoding", "").lower() != "chunked":
                    return self.rfile.read(int(self.headers.get("content-length", 0)))
                got = b""
                while size := int(self.rfile.readline().split(b";")[0], 16):
                    got += self.rfile.read(size)
                    self.rfile.readline()
                while self.rfile.readline().strip():
                    pass
                return got

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = f"127.0.0.1:{self.server.server_port}"

    def environment(self, streaming):
        return {
            "AWS_LAMBDA_RUNTIME_API": self.address,
            "AWS_LAMBDA_FUNCTION_NAME": "e2e",
            "AWS_LAMBDA_FUNCTION_VERSION": "1",
            "AWS_LAMBDA_FUNCTION_MEMORY_SIZE": "512",
            "AWS_LAMBDA_LOG_GROUP_NAME": "e2e",
            "AWS_LAMBDA_LOG_STREAM_NAME": "e2e",
            "AWS_REGION": "us-east-1",
            "CRUCIBLE_LAMBDA_RESPONSE_MODE": "streaming" if streaming else "buffered",
        }

    def invoke(self, event):
        """The answer to one event: where it was posted, and its parts."""
        self.count += 1
        self.said = b"{}"
        name = f"invocation-{self.count}"
        self.events.put((name, event if isinstance(event, bytes) else json.dumps(event).encode()))
        try:
            path, headers, body = self.answers.get(timeout=PATIENCE)
        except queue.Empty:
            return {"posted": "nothing"}
        self.said = body
        return {"posted": path.replace(name, "ID"), **parts(headers, body)}

    def stop(self):
        self.events.put(None)
        self.server.shutdown()
        self.server.server_close()


def parts(headers, body):
    """An answer taken apart, so that a difference names the part that has it."""
    if headers.get("lambda-runtime-function-response-mode") == "streaming":
        prelude, _, rest = body.partition(bytes(8))
        return {
            "mode": f"streaming {headers.get('content-type')}",
            **fields(json.loads(prelude)),
            "body": settled(rest.decode("utf-8", "backslashreplace")),
        }
    try:
        answer = json.loads(body)
    except ValueError:
        return {"body": body[:2000].decode("utf-8", "backslashreplace")}
    if not isinstance(answer, dict) or "statusCode" not in answer:
        return {"answer": shortened(settled(json.dumps(answer, sort_keys=True, separators=(",", ":"))))}
    return fields(answer)


def fields(answer):
    found = {}
    for name, value in answer.items():
        if name in ("headers", "multiValueHeaders"):
            for header, said in (value or {}).items():
                found[f"{name}.{header.lower()}"] = settled(json.dumps(said))
            found[name] = "null" if value is None else "an object"
        else:
            found[name] = shortened(settled(value if isinstance(value, str) else json.dumps(value)))
    for length in ("headers.content-length", "multiValueHeaders.content-length"):
        if length in found and "<" in found.get("body", ""):
            found[length] = "<varies>"
    return found


def shortened(text):
    return text if len(text) < 4000 else f"{text[:40]}... {len(text)} characters"


def v2(method="GET", path="/ping", query="", headers=None, body=None, encoded=False, stage="$default", **context):
    event = {
        "version": "2.0", "routeKey": "$default", "rawPath": path, "rawQueryString": query, "headers": headers or {},
        "requestContext": {
            "accountId": "123456789012", "apiId": "api", "domainName": "example.test", "domainPrefix": "example",
            "http": {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "192.0.2.1", "userAgent": "test"},
            "requestId": "event-request", "routeKey": "$default", "stage": stage,
            "time": "04/Oct/2026:12:00:00 +0000", "timeEpoch": 1790000000000, **context,
        },
        "isBase64Encoded": encoded,
    }
    if body is not None:
        event["body"] = body
    return event


def function_url(*args, **more):
    return v2(*args, **more, domainName="abc123.lambda-url.us-east-1.on.aws")


def rest(method="GET", path="/ping", headers=None, body=None, encoded=False, query=None, **more):
    event = {
        "httpMethod": method, "path": path, "headers": headers or {}, "isBase64Encoded": encoded,
        "requestContext": {"stage": "prod", "requestId": "rest-request", "httpMethod": method}, **more,
    }
    if query is not None:
        event["queryStringParameters"] = query
    if body is not None:
        event["body"] = body
    return event


def alb(method="GET", path="/ping", headers=None, body=None, encoded=False, query=None):
    group = "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/weather/0123456789abcdef"
    event = {
        "requestContext": {"elb": {"targetGroupArn": group}}, "httpMethod": method, "path": path,
        "queryStringParameters": query or {}, "headers": headers or {}, "isBase64Encoded": encoded,
    }
    if body is not None:
        event["body"] = body
    return event


JSON = {"content-type": "application/json"}
SOURCES = {"HTTP API": v2, "Function URL": function_url, "REST API": rest, "load balancer": alb}


def weather():
    encoded = lambda text: base64.b64encode(text.encode()).decode()
    for source, event in SOURCES.items():
        yield f"{source}: ping", event()
        yield f"{source}: ping of a named host", event(headers={"host": "api.example.com"})
        yield f"{source}: no such route", event(path="/nowhere")
        yield f"{source}: no such city", event(path="/cities/c-99999999")
        yield f"{source}: a city id that breaks its pattern", event(path="/cities/nope")
        yield f"{source}: a city", event("POST", "/cities", headers=JSON, body='{"name":"Oslo"}')
        yield f"{source}: a city in base64", event("POST", "/cities", headers=JSON, body=encoded('{"name":"Oslo"}'), encoded=True)
        yield f"{source}: base64 of an input without its members", event("POST", "/cities", headers=JSON, body="e30=", encoded=True)
        yield f"{source}: a body that is not base64", event("POST", "/cities", body="!!! not base64", encoded=True)
        yield f"{source}: a body that is no JSON", event("POST", "/cities", headers=JSON, body="{")
        yield f"{source}: a request id of the client's", event(headers={"x-request-id": "client-id"})
        yield f"{source}: gzip", event(path="/cities", headers={"accept-encoding": "gzip"})
        for raw in ("/cities/a b", "/cities/<b>", "/cities/a?b", "/cities/a#b", "/cities/caf\u00e9", "/pi ng", "/cities/50%", "/cities/%41", "/cities/50%25", "/cities//x"):
            yield f"{source}: the path {raw}", event(path=raw)
            for host in ({}, {"host": "api.example.com"}):
                yield f"{source}: the path {raw} as received{' with a host' if host else ''}", event(path=raw, headers={"x-probe": "target", **host})
        for host in ({"host": "exa mple.com"}, {"host": "example.com:port"}, {"host": "example.com", "x-forwarded-proto": "ht tp"}, {"host": "example.com", "x-forwarded-proto": "https"}):
            yield f"{source}: {host}", event("POST", "/cities", headers=host)
        for size in ("text:1000000", "text:1048560", "text:2097152", "text:6000000", "text:6291440", "text:7340032", "bytes:3000", "bytes:5242880"):
            yield f"{source}: {size}", event(headers={"x-probe": size})
    # Malformed or authority-splitting Host headers must be refused (lambda_malformed.rs).
    for host in (
        {"host": ""},
        {"host": ["", "example.com"]},
        {"host": "\t"},
        {"host": " "},
        {"host": "/"},
        {"host": "example.com@other"},
        {"host": "a?b"},
        {"host": "a#b"},
        {"host": "a\\b"},
    ):
        yield f"load balancer: bad host {host['host']!r}", alb("GET", "/prefix/ping", headers=host)
    yield "load balancer: multiValueHeaders empty host /prefix/ping", {
        "requestContext": {"elb": {"targetGroupArn": "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/weather/0123456789abcdef"}},
        "httpMethod": "GET", "path": "/prefix/ping", "queryStringParameters": {},
        "multiValueHeaders": {"host": [""]}, "isBase64Encoded": False,
    }
    yield "load balancer: multiValueHeaders empty host /ping", {
        "requestContext": {"elb": {"targetGroupArn": "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/weather/0123456789abcdef"}},
        "httpMethod": "GET", "path": "/ping", "queryStringParameters": {},
        "multiValueHeaders": {"host": [""]}, "isBase64Encoded": False,
    }
    for host in ({"host": ""}, {"host": ["", "example.com"]}, {"host": "\t"}):
        yield f"REST API: bad host {host['host']!r}", {
            "httpMethod": "GET", "path": "/prefix/ping", "headers": host,
            "requestContext": {"stage": "$default", "requestId": "rest-empty-host", "httpMethod": "GET"},
            "isBase64Encoded": False,
        }
        yield f"HTTP API: bad host {host['host']!r}", {
            "version": "2.0", "routeKey": "$default", "rawPath": "/prefix/ping", "rawQueryString": "",
            "headers": host,
            "requestContext": {
                "http": {"method": "GET", "path": "/prefix/ping", "protocol": "HTTP/1.1", "sourceIp": "192.0.2.1"},
                "requestId": "v2-empty-host", "stage": "$default",
            },
            "isBase64Encoded": False,
        }
    yield "REST API: multiValueHeaders empty host /prefix/ping", {
        "httpMethod": "GET", "path": "/prefix/ping",
        "multiValueHeaders": {"host": [""]},
        "requestContext": {"stage": "$default", "requestId": "rest-mv-host", "httpMethod": "GET"},
        "isBase64Encoded": False,
    }
    for source in (v2, function_url):
        for query in ('q="x"', "q=a b", "q=<b>", "q=a\\b^`{|}", "maxResults=100%", "maxResults=%zz", 'maxResults="5"', "maxResults=many", "maxResults=1&maxResults=2", "maxResults=%31"):
            yield f"{source.__name__}: the query {query}", source(path="/cities", query=query)
            yield f"{source.__name__}: the query {query} as received", source(path="/cities", query=query, headers={"x-probe": "target"})
        yield f"{source.__name__}: a named stage", source(stage="prod")
        yield f"{source.__name__}: a query in a named stage", source(path="/cities", query="maxResults=many", stage="prod")
        yield f"{source.__name__}: cookies", {**source(headers={"x-probe": "target"}), "cookies": ["a=1", "b=2"]}
    for source in (rest, alb):
        for query in ({"maxResults": "many"}, {"maxResults": "1"}, {"q": "a b"}, {"q": "a&b=c"}, {"q": "100%"}, {"q": "%41"}, {"q": "a+b"}, {"q": "a%26b"}, {"q": ""}):
            yield f"{source.__name__}: the query {query}", source(path="/cities", query=query)
            yield f"{source.__name__}: the query {query} as received", source(path="/cities", query=query, headers={"x-probe": "target"})
    many = {**rest(path="/cities", headers={"x-probe": "target"}), "multiValueQueryStringParameters": {"q": ["1", "2"]}}
    yield "REST API: a repeated parameter", many
    yield "HTTP API at format 1.0: a percent", {**rest(path="/cities/50%", headers={"x-probe": "target"}), "version": "1.0"}
    yield "HTTP API at format 1.0: a named stage", {**rest(path="/prod/ping"), "version": "1.0"}
    invoke = lambda operation, **input: {"operation": operation, "input": input}
    yield "invoke: ping", invoke("Ping")
    yield "invoke: ping without an input", {"operation": "Ping"}
    yield "invoke: a city", invoke("CreateCity", name="Oslo")
    yield "invoke: an input that breaks the model", invoke("CreateCity", name="")
    yield "invoke: no such city", invoke("GetCity", cityId="c-99999999")
    yield "invoke: a city id that breaks its pattern", invoke("GetCity", cityId="nope")
    yield "invoke: an operation that is not there", invoke("Teleport")
    yield "invoke: an operation that is no text", {"operation": 5}
    yield "invoke: an input that is no object", {"operation": "Ping", "input": []}
    yield "invoke: an input that is null", {"operation": "Ping", "input": None}
    yield "invoke: an input where none belongs", invoke("Ping", cityId="c-00000001")
    yield "an event that is empty", {}
    yield "an event that is a list", []
    yield "an event that is text", "ping"
    yield "an event of no known source", {"Records": [{"eventSource": "aws:sqs"}]}
    yield "an event that is no JSON", b"{"


def runner():
    kinds = {"CONNECT": "$connect", "DISCONNECT": "$disconnect"}

    def event(kind, connection, body=None, encoded=False, **headers):
        made = {
            "requestContext": {
                "eventType": kind, "routeKey": kinds.get(kind, "$default"), "connectionId": connection,
                "requestId": "request-1", "domainName": "abc.execute-api.us-east-1.amazonaws.com", "stage": "prod",
            },
            "isBase64Encoded": encoded,
        }
        if body is not None:
            made["body"] = body
        if headers:
            made["headers"] = {name.replace("_", "-"): value for name, value in headers.items()}
        return made

    asked = lambda what: v2(path=f"/hub/{what}")
    connect = lambda connection, token: event("CONNECT", connection, Authorization=f"Bearer {token}")
    yield "a refused connect without a credential", event("CONNECT", "refused=")
    for token in ("unknown", "stranger-token", "banned-token"):
        yield f"a refused connect: {token}", connect("refused=", token)
    yield "the log after refusals", asked("log")
    yield "a connect", connect("abc=", "runner-token")
    yield "open connections", asked("open")
    yield "a message", event("MESSAGE", "abc=", '{"hello":{"name":"runner-7"}}')
    yield "a push from outside", v2("POST", "/hub/offer/abc=", body="job-1")
    yield "a push to one that is gone", v2("POST", "/hub/offer/gone=", body="job-1")
    for body in ('{"unknown":1}', "not json", '{"hello":{"name":""}}', "{}", '{"hello":{"name":"a"},"keepalive":"b"}', "[]", ""):
        yield f"a message refused: {body}", event("MESSAGE", "abc=", body)
    yield "a message too large", event("MESSAGE", "abc=", json.dumps({"keepalive": "x" * 131072}))
    yield "a binary message", event("MESSAGE", "abc=", "AAEC", encoded=True)
    yield "a message without a body", event("MESSAGE", "abc=")
    for text in ("boom", "invalid-reply", "close-me", "hello"):
        yield f"a keepalive: {text}", event("MESSAGE", "abc=", json.dumps({"keepalive": text}))
    yield "a message of a connection that is gone", event("MESSAGE", "gone=", '{"keepalive":"hello"}')
    yield "an event of no known type", event("PING", "abc=")
    yield "a request over HTTP", v2()
    yield "the log before the end", asked("log")
    yield "a disconnect", event("DISCONNECT", "abc=")
    yield "a second disconnect", event("DISCONNECT", "abc=")
    yield "open connections at the end", asked("open")
    yield "the log at the end", asked("log")


def streamed():
    for source, event in SOURCES.items():
        yield f"{source}: ping", event()
        yield f"{source}: a city", event("POST", "/cities", headers=JSON, body='{"name":"Oslo"}')
        yield f"{source}: no such city", event(path="/cities/c-99999999")
        yield f"{source}: a body that is not base64", event("POST", "/cities", body="!!! not base64", encoded=True)
        yield f"{source}: a large answer", event(headers={"x-probe": "text:7340032"})
        yield f"{source}: bytes", event(headers={"x-probe": "bytes:3000"})
    yield "invoke: ping", {"operation": "Ping", "input": {}}
    yield "invoke: an operation that is not there", {"operation": "Teleport", "input": {}}
    yield "an event that is empty", {}


def mcp():
    metadata = ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server")
    token = lambda scope="weather/mcp": f"Bearer {minted('ec', 'access', aud='https://api.example.com/mcp', scope=scope)}"
    good, unprivileged = token(), token("openid")
    message = lambda method, params=None: json.dumps({"jsonrpc": "2.0", "id": 7, "method": method, **({} if params is None else {"params": params})})
    start = message("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
    ping = message("tools/call", {"name": "Ping", "arguments": {}})
    for source, event in SOURCES.items():
        def say(body, named="McP-Protocol-VeRsIoN", version="2025-11-25", **more):
            return event("POST", "/mcp", headers={"Authorization": good, "Content-Type": "application/json", named: version}, body=body, **more)

        yield f"{source}: initialize", event("POST", "/mcp", headers={"Authorization": good, **JSON}, body=start)
        yield f"{source}: the tools", say(message("tools/list", {}))
        yield f"{source}: a tool", say(ping)
        yield f"{source}: a tool in base64", say(base64.b64encode(ping.encode()).decode(), encoded=True)
        yield f"{source}: a version that is not known", say(message("ping"), version="unsupported")
        yield f"{source}: a notification", say(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        yield f"{source}: a body that is no JSON", say("{")
        yield f"{source}: GET", event(path="/mcp", headers={"Authorization": good})
        yield f"{source}: another origin", event("POST", "/mcp", headers={"Authorization": good, "Origin": "https://other.example", **JSON}, body=ping)
        yield f"{source}: no token", event("POST", "/mcp", headers=JSON, body=ping)
        yield f"{source}: a token without the scope", event("POST", "/mcp", headers={"Authorization": unprivileged, **JSON}, body=ping)
        yield f"{source}: a malformed token", event("POST", "/mcp", headers={"Authorization": "Bearer malformed", **JSON}, body=ping)
        for path in metadata:
            yield f"{source}: {path}", event(path=path)
            yield f"{source}: POST {path}", event("POST", path)


def clients(api):
    """The MCP clients of `runtime/oauth/testdata/clients`. `api.said` is the service's answer to the
    event before, as it was posted: what one program issued is of no use to the other."""
    at = {"host": "api.example.com"}
    said = lambda: json.loads(api.said)
    issued = lambda: json.loads(said().get("body") or "{}")
    for source, event in SOURCES.items():
        # An HTTP API and a Function URL give the query whole, a load balancer each value as it was
        # sent, and a REST API each value decoded.
        queried = {rest: oauth_queried, alb: lambda query: dict(pair.split("=", 1) for pair in query.split("&") if pair)}.get(event, str)
        ask = lambda path, method="GET", kind=None, body=None, **headers: event(method, path.partition("?")[0], query=queried(path.partition("?")[2]), headers={**at, **({"content-type": kind} if kind else {}), **headers}, body=body)
        for path in OAUTH_DOCUMENTS:
            yield f"{source}: {path}", ask(path)
            yield f"{source}: POST {path}", ask(path, "POST")
            yield f"{source}: a preflight of {path}", ask(path, "OPTIONS", origin="https://unlisted.example", **{"access-control-request-method": "GET", "access-control-request-headers": "mcp-protocol-version"})
        for title, metadata in client_metadata():
            yield f"{source}: the registration {title}", ask("/oauth/register", "POST", "application/json", metadata)
        for grants in (["authorization_code", "refresh_token"], ["authorization_code"]):
            who = f"{source}: a client for {' and '.join(grants)}"
            yield who, ask("/oauth/register", "POST", "application/json", json.dumps({"redirect_uris": [CURSOR_APP], "grant_types": grants}))
            client = issued().get("client_id", "")
            yield f"{who}, authorized", ask(oauth_authorization(client, redirect_uri=CURSOR_APP, state="given"))
            sent = {name.lower(): value for name, value in (said().get("headers") or {}).items()}
            sent.update({name.lower(): value[0] for name, value in (said().get("multiValueHeaders") or {}).items()})
            yield f"{who}, approved", ask(f"/console/approve?subject=ada&tx={oauth_query(sent.get('location', '')).get('tx')}", "POST")
            yield f"{who}, with its code", ask("/oauth/token", "POST", OAUTH_FORM, oauth_exchange(client, oauth_query(said().get("body", "")).get("code"), redirect_uri=CURSOR_APP))
            yield f"{who}, refreshed", ask("/oauth/token", "POST", OAUTH_FORM, f"grant_type=refresh_token&client_id={client}&refresh_token={issued().get('refresh_token', 'ort_none')}")
            yield f"{who}, at another callback", ask(oauth_authorization(client, redirect_uri=f"{CURSOR_APP}/", state="given"))


# Name: (program, service, whether its answers are streamed, events).
SUITES = {
    "lambda weather": ("weather_service", "weather", False, weather),
    "lambda streaming": ("weather_service", "weather", True, streamed),
    "lambda runner": ("weather_service", "runner", False, runner),
    "lambda mcp": ("test_services", "mcp-tokens", False, mcp),
    "lambda clients": ("test_services", "mcp-clients", False, clients),
}


def answers(servers, program, name):
    """Runs one suite's events, in order, through `program`."""
    _, service, streaming, events = SUITES[name]
    api = RuntimeApi()
    try:
        process = servers.start(program, service, **api.environment(streaming))
        found = []
        for title, event in events(*[api][: events.__code__.co_argcount]):
            found.append((title, api.invoke(event)))
            if process.poll() is not None:
                found.append((title, {"posted": f"the service ended with {process.returncode}"}))
                break
        return found
    finally:
        api.stop()

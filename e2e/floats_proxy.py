"""An HTTP proxy on 127.0.0.1 that keeps what passes through it, so that the requests of two clients
and the answers of two servers can be compared byte for byte."""
import http.client
import http.server
import threading

# What a client or a server says of the values; the rest differs from one HTTP library to another.
KEPT = ("content-type", "x-")


def kept(headers):
    return sorted((name.lower(), value) for name, value in headers if name.lower().startswith(KEPT) and name.lower() != "x-request-id")


class Proxy:
    def __init__(self, upstream):
        self.upstream = upstream
        self.requests = []
        self.answers = []
        proxy = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length", "0")))
                link = http.client.HTTPConnection(proxy.upstream, timeout=30)
                try:
                    link.request("POST", self.path, body, dict(self.headers))
                    answer = link.getresponse()
                    said = answer.read()
                    headers = answer.getheaders()
                finally:
                    link.close()
                proxy.requests.append((self.path, kept(self.headers.items()), body))
                proxy.answers.append((answer.status, kept(headers), said))
                self.send_response(answer.status)
                for name, value in headers:
                    if name.lower() not in ("content-length", "transfer-encoding", "connection", "date", "server"):
                        self.send_header(name, value)
                self.send_header("content-length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

            def log_message(self, *_):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = "127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def differences(kind, rust, blood):
    """How many of the paired entries agree, and a line for each that does not."""
    found = []
    for i in range(max(len(rust), len(blood))):
        theirs = rust[i] if i < len(rust) else None
        ours = blood[i] if i < len(blood) else None
        if theirs != ours:
            found.append(f"{kind} {i + 1}:\n  Rust:  {theirs}\n  Blood: {ours}")
    return max(len(rust), len(blood)) - len(found), found

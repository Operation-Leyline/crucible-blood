# Deployment

`blood build` makes one file. It needs nothing at run time but the system's C library and, for outbound HTTPS, its root certificates. A binary runs on the glibc it was built with or a newer one; for any Linux, [build it with musl](lambda.md#build-for-amazon-linux).

## Several processes

**One thread of one process accepts connections and runs every handler.** To use more cores, and to keep one slow handler from holding up everyone, run several processes on one port:

```blood
        crucible.server.host_from_env(crucible.server.HostConfig { reuseport: true })?
```

```sh
for i in 1 2 3; do CRUCIBLE_ADDR=127.0.0.1:8080 ./hello & done
```

Linux spreads new connections over them. Start one per core, more if handlers wait on other systems. Processes share no memory, so keep these outside:

- API key and token caches are one per process. That is safe; it only means more lookups.
- Idempotency records and OAuth grants need a shared store.
- Pages of a list need the same page token key in each process.
- [A push to a channel](streaming.md#channels) reaches only connections of its own process.

Without `reuseport`, the second process fails with `cannot listen on 127.0.0.1:8080`.

## A supervisor

**A trap ends the process**, and nothing in the program can catch it. Let something start it again: systemd, a container platform, or Lambda. This systemd template runs one process per instance:

`/etc/systemd/system/hello@.service`:

```ini
[Unit]
Description=Greeting service, process %i
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/hello
Environment=CRUCIBLE_ADDR=127.0.0.1:8080
Restart=always
RestartSec=1
DynamicUser=yes
TimeoutStopSec=35

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl enable --now hello@1 hello@2 hello@3
```

On SIGTERM a process stops accepting, finishes the requests it has, and exits with status 0. It waits up to 30 seconds (`HostConfig.drain_ms`), so give the supervisor a little longer.

## A proxy for TLS

**The server speaks HTTP/1.1 without TLS.** Keep it on a private address and put a load balancer or a proxy in front. With Caddy, which gets a certificate by itself:

`Caddyfile`:

```text
api.example.com {
	reverse_proxy 127.0.0.1:8080
}
```

[Streams and channels](streaming.md) pass through it as they are. With another proxy, turn off response buffering for streams, and let WebSocket upgrades through.

The host does not know who is at the other end of a connection, and takes no address from a header. Limit rates and block addresses at the proxy.

**Keep forwarded request heads within 8 KiB and 32 headers.** `pkg/http` `0.0.23` caps each accepted HTTP/1.1 connection at 8,192 bytes for the entire request head (request line, all headers and the trailing blank line) and 32 header lines, and neither limit is configurable yet. Larger heads or more headers are refused before reaching the service with `431 Request Header Fields Too Large` (or `414 URI Too Long` when the request target itself runs past 8,192 bytes). Strip unneeded proxy headers and avoid forwarding oversized cookies or bearer tokens to the service.

## A container

`Dockerfile`:

```dockerfile
FROM scratch
COPY ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY hello /hello
ENTRYPOINT ["/hello"]
```

```sh
blood build hello.main -o hello --target x86_64-unknown-linux-musl
cp /etc/ssl/certs/ca-certificates.crt .
docker build -t hello .
docker run --rm -p 127.0.0.1:8080:8080 hello
```

The certificates are for outbound HTTPS, such as an issuer's keys. A service that makes no calls can leave them out.

## Limits and logs

| Setting | Default |
|---|---|
| `HostConfig.max_connections` | 10000 |
| `HostConfig.request_read_ms`, `read_progress_ms` | 60 seconds including keep-alive idle time, 30 between reads |
| `HostConfig.write_ms` | 30 seconds |
| `AppConfig.body_limit` | 10 MiB |
| `AppConfig.request_timeout_ms` | None |

On a reused connection, `HostConfig.request_read_ms` starts when the previous response goes out. The first byte of the next request does not restart it. With the default 60 seconds, a request that starts after 59.5 seconds of silence and takes a second to arrive can get [`408 Request Timeout`](https://github.com/anomalyco/blood/issues/3806). Set the proxy's upstream idle timeout low enough to leave time for a whole request, or raise `request_read_ms`. Raising it also lets idle connections occupy a slot longer. `read_progress_ms` limits gaps after the first byte and cannot extend the deadline.

`pkg/http` `0.0.23` also fixes two HTTP/1.1 request-head limits on every accepted connection that `HostConfig` cannot raise: **8,192 bytes (8 KiB)** for the entire request head (request line, all headers and the trailing blank line) and **32 header lines**. Past either limit the host closes the connection with `431 Request Header Fields Too Large` (`414 URI Too Long` when the request target itself runs past 8,192 bytes).

`log.Stderr` writes a line per record to standard error. `Middleware.ServiceLog`, `Middleware.Health` and `Middleware.Metrics` are in [Writing a service](services.md#the-layers-of-main).

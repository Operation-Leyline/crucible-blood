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

Keep the request line, forwarded headers and final blank line together within [the host's limits](#limits-and-logs). By default that means **16 KiB and 100 header lines**. Count the headers the proxy adds. Strip unneeded cookies and forwarding headers before raising the limits.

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
| `HostConfig.max_head` | 16,384 bytes, including the request line and final blank line |
| `HostConfig.max_headers` | 100 lines, including `Host` and each occurrence of a repeated field |
| `HostConfig.request_read_ms`, `read_progress_ms` | 60 seconds including keep-alive idle time, 30 between reads |
| `HostConfig.write_ms` | 30 seconds |
| `AppConfig.body_limit` | 10 MiB |
| `AppConfig.request_timeout_ms` | None |

On a reused connection, `HostConfig.request_read_ms` starts when the previous response goes out. The first byte of the next request does not restart it. With the default 60 seconds, a request that starts after 59.5 seconds of silence and takes a second to arrive can get [`408 Request Timeout`](https://github.com/anomalyco/blood/issues/3806). Set the proxy's upstream idle timeout low enough to leave time for a whole request, or raise `request_read_ms`. Raising it also lets idle connections occupy a slot longer. `read_progress_ms` limits gaps after the first byte and cannot extend the deadline.

Both standalone hosts serve HTTP/1.1. For HTTP/2, terminate the connection at a proxy. On the HTTP/2 connection preface Rust closes without a response and Blood sends HTTP/1.1 `501 Not Implemented`.

Blood counts bytes across the whole request head. A single field can use whatever space remains. Past either limit Blood closes with `431 Request Header Fields Too Large`, or `414 URI Too Long` if the request target reaches the byte limit before its terminating space. The body is the reason phrase followed by a newline. For example, with just `Host: a`, a GET target can occupy 16,358 bytes. A longer target that still fits on the request line can leave too little room for headers and get 431.

Rust also accepts 100 lines. It returns 431 for a 101st line and 414 for targets longer than 65,534 bytes, both with empty bodies. With one large field or 16 smaller ones, the reference host returned an empty 431 on reaching 417,792 bytes **without** the final line feed. It accepted complete heads of that size. A larger head can also pass if the last socket read completes it before the buffer check. Do not rely on that extra space.

Size `max_head` together with `max_connections`. Buffers grow as bytes arrive. Across 128 open connections on Linux, a head one byte short of the limit added about 17 KiB of resident memory per connection at 16 KiB, versus 8 KiB at the previous 8 KiB limit and 495 KiB at 417,792 bytes. At 10,000 such connections the last setting would cost about 4.7 GiB for partial heads alone. This is why the default stays below Rust's buffer threshold. You can change both limits at startup.

```blood
crucible.server.host_from_env(crucible.server.HostConfig { max_head: 32768u64, max_headers: 100u64 })?
```

`log.Stderr` writes a line per record to standard error. `Middleware.ServiceLog`, `Middleware.Health` and `Middleware.Metrics` are in [Writing a service](services.md#the-layers-of-main).

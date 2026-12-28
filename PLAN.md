# Design

Why this repository is laid out as it is, and what decided it. Read it before you change the architecture. [AGENTS.md](AGENTS.md) has the rules that follow from it, and [README.md](README.md) says how to use what is built.

Two decisions of the owner come first:

1. **A repository of its own**, beside Rust's `Operation-Leyline/crucible`, which stays as it is.
2. **Blood's own cryptography and TLS**, kept in two packages so that an audit, or a change of library, touches only those.

The aim is parity: the same models accepted, the same files generated, the same bytes on the wire as Rust Crucible at the commit in `tools/parity/reference.py`. The [README](README.md#differences-from-rust-crucible) lists where Blood differs.

## 1. Layout

| Folder | Holds | Used by |
|---|---|---|
| `compiler/*` | The model: IR, language, API policy | The tools |
| `codegen/*` | One package per target, over `codegen/core` and `codegen/common`. `codegen/fixtures` is for tests only | The CLI |
| `runtime/*` | What generated Blood servers and clients run on | Services, by Git dependency |
| `apps/cli`, `apps/lsp` | The programs `crucible` and `crucible-lsp` | Users |
| `tools/host_support` | Reading model packages and policies from disk | The CLI, the language server, `crucible sdk` |
| `tools/sdk_release` | `crucible sdk`: packing and publishing SDKs | The CLI |
| `tools/parity` | Python programs that compare this with Rust Crucible | CI and contributors |
| `e2e` | Servers and clients of both, run against each other. Not a member of the workspace | Contributors |
| `docs` | Guides for users | |

[AGENTS.md](AGENTS.md#5-package-boundaries--parallel-worker-ownership) has every package. The runtime is apart from the compiler so that a service does not fetch or build the compiler.

Three Rust crates have no package here:

- **`crucible-api`** only re-exports others. A Blood service names the runtime packages it uses, and bundles such as `crucible.server.Core` keep `provide` short.
- **`crucible-build`** generates code from Cargo's `build.rs`. Blood has no build scripts. A service runs `crucible generate` and commits the result.
- **`crucible-explorer-assets`** is a file of `runtime/server`.

## 2. Capabilities

A Blood package declares what it may touch: files, network, clock. Two rules of `0.0.25` shaped the packages:

- **A package must declare every capability of the packages it depends on.** `compiler/*` and `codegen/*` declare none, so nothing they depend on may have any. That is why there are two compatibility packages: `runtime/compat_pure` without capabilities, and `runtime/compat` with them.
- **A program must grant what its indirect dependencies need**, in its root `workspace.blood`. A package that is a direct dependency takes its rights from the `Dep` line and must not have a grant too.

Pure packages have a second advantage: their tests are deterministic, so Blood caches the results.

No package uses one that needs FFI, such as `pkg/diff`, `pkg/walk` and `pkg/watch`. A service would have to allow FFI for the whole tree. Directories are read with `std.sys.Fs.list`.

## 3. Generated code and the runtime

**Generated code is thin.** It has types, codecs, checks and descriptions. What happens at run time is in `runtime/*`, so a fix there needs no regeneration.

**A Blood `service` replaces a Rust trait, and a `layer` replaces an implementation.** An operation is a service the application implements; the generated `Dispatcher` layer joins them. Where Rust passes a closure or a boxed trait object, such as an API key store, there is a service here. The reason is the language: Blood can store only functions and closures without captures, `needs` or `fails`.

**`crucible.server.App` is not `pkg/http`'s router.** One service must answer over HTTP, from Lambda events and in a test without a socket. It must serve several releases of its API at once, and wrap requests in three kinds of middleware. `pkg/http` gives the connections, framing, SSE and WebSockets.

**Middleware is a layer that wraps the one before it.** `Middleware` sees every request, `OperationAwareMiddleware` one whose operation is known, `TypedInterceptor` one whose input is decoded.

## 4. Cryptography and TLS

None of Blood's cryptography is audited. Only two packages may import it, and each of their modules that does says so with `/// AUDIT-SURFACE:`. Everything else calls them.

| Module | Used for | Over |
|---|---|---|
| `compat_pure/crypto_hash` | Digests of keys and tokens, comparison in constant time | `std.crypto` |
| `compat_pure/crypto_aead` | Page tokens: ChaCha20-Poly1305 under a key from HKDF | `std.crypto` |
| `compat_pure/crypto_jwt` | JWTs with HMAC and EdDSA | `pkg/jwt` |
| `compat_pure/secret` | Secrets that are wiped and never printed | `std.crypto` |
| `compat/crypto_jws_asym` | JWTs with RS256, RS384, RS512 and ES256, which `pkg/jwt` lacks | `pkg/tls` |
| `compat/http_tls` | Outbound HTTPS: key sets, client metadata, SDK releases | `pkg/http`, `pkg/http.tls` |

The server has no TLS. It would put `pkg/tls` on the internet, so a proxy or a load balancer ends TLS in front of it.

## 5. What Blood `0.0.25` imposes

- **A trap ends the process.** An index out of range, an overflow or a division by zero runs no `defer` and answers no request. So nothing a caller sends may reach an unchecked operation: [AGENTS.md](AGENTS.md#3-trap-safety--security-rules-hard-gates) has the rules.
- **One thread serves everything.** `pkg/http` runs handlers on the thread that reads the sockets. Several processes share a port with `HostConfig.reuseport`.
- **A task ends with its scope.** Nothing runs in the background after a request, so caches refresh through queues that the host drains.
- **Outbound TLS requires TLS 1.3.** The HTTP/1.1 reactor can dial IPv4 and IPv6. HTTP/2, WebSockets and `http.ClientFetch` still require IPv4.
- **`std.Map` has no seed.** Maps keyed by what a caller sends are `std.SecureMap`.
- **Recursion has no tail calls.** Parsers and walkers stop at a depth of 128.
- **`pkg/decimal` holds 96 bits.** `bigDecimal` is `compat_pure`'s `BigDecimal`, of any size.
- **There is no package registry.** Services depend on a commit of this repository.

Pin the toolchain in `workspace.blood`, and move to a new Blood in a pull request of its own.

## 6. How parity is checked

| Check | Compares |
|---|---|
| `tools/parity/run_parity.py` | What both CLIs print and write, over the 202 model packages and golden directories of the Rust repository |
| `tools/parity/consumers.py` | Packages the Blood CLI generated, built and used by the Rust repository's own suites for each language |
| `e2e/run.py` | Both runtimes over HTTP, WebSocket and Lambda events, byte for byte, with Blood, Rust and TypeScript clients |

[`tools/parity/README.md`](tools/parity/README.md) and [`e2e/README.md`](e2e/README.md) say how to run them. A difference that is meant is listed with its reason in the check that meets it. Any other fails.

To follow Rust Crucible to a newer commit, change `COMMIT` in `tools/parity/reference.py`, run the checks, and port what they report.

## 7. Moving a service from Rust

There is no need to move everything at once:

- **The CLI and language server** read the same models and write the same files, so a Rust repository can use Blood's for `check`, `diff`, `fmt` and `generate`. It keeps `crucible-build` and the Rust runtime.
- **Clients do not notice** which runtime a service runs on, with one exception: page tokens of one runtime are refused by the other.
- **A service moves whole.** Its handlers are rewritten; the model stays. Good first candidates are small, and need nothing of an AWS SDK, which Blood does not have.

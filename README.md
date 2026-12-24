# crucible-blood

Full-parity Blood (`0.0.20`) implementation of [Crucible](https://github.com/Operation-Leyline/crucible): compiler frontend, canonical IR, API policy & compatibility checker, all-language code generators (including native Blood server & client codegen), CLI, LSP, and downstream-importable Blood runtime packages (`runtime/*`).

## Architecture & Migration Plan

See [PLAN.md](./PLAN.md) for the complete workspace layout, Rust-to-Blood crate mapping, native Blood crypto/TLS isolation seam (`runtime/compat`), differential parity harness, and phased build roadmap.

## Authentication

A service whose model declares authentication refuses to start when nothing checks it, and names the operations. There are two ways to start it:

- List `OperationAwareMiddleware.Authenticate(chain)` in the same `provide` as `Core`, after it. This is the one to use.
- Set `AppConfig { authenticated_upstream: true }` when something else authenticates every caller first: a gateway or its authorizer, or a middleware of your own. The runtime then reads no credential and refuses no one, so whoever gets past the gateway is served.

Services without `auth`, and operations declared `anonymous`, need neither. A service that is only its MCP endpoint (`json` and `invoke` off) may rely on an `EndpointGuard` for `mcp` instead.

## Deliberate Differences from Rust

- **Unchecked authentication:** Rust Crucible starts a service whose declared authentication nothing checks, and serves its operations to anyone. Here it does not start, as above.

Each runtime package lists its other differences at the top of its main file, such as `runtime/server/server.blood`.

## Quickstart

Requires Blood `0.0.20` (`~/.blood/bin/blood`):

```sh
blood check
blood test
```

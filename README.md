# crucible-blood

Full-parity Blood (`0.0.20`) implementation of [Crucible](https://github.com/Operation-Leyline/crucible): compiler frontend, canonical IR, API policy & compatibility checker, all-language code generators (including native Blood server & client codegen), CLI, LSP, and downstream-importable Blood runtime packages (`runtime/*`).

## Architecture & Migration Plan

See [PLAN.md](./PLAN.md) for the complete workspace layout, Rust-to-Blood crate mapping, native Blood crypto/TLS isolation seam (`runtime/compat`), differential parity harness, and phased build roadmap.

## Quickstart

Requires Blood `0.0.20` (`~/.blood/bin/blood`):

```sh
blood check
blood test
```

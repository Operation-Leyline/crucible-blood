# Crucible Blood Clone — Architecture & Phased Migration Plan

**Status:** Design & Migration Plan (No repository created; no tracked Rust `crucible` files modified)  
**Target Repository:** `Operation-Leyline/crucible-blood` (new sibling repository alongside `Operation-Leyline/crucible`)  
**Pinned Blood Toolchain:** `0.0.20` (`#46d1449e`, store vintage `#c0ae8ad1`)  
**Confirmed Owner Decisions:**
1. **Separate Sibling Repository:** New Blood workspace repository under `Operation-Leyline` alongside Rust `Operation-Leyline/crucible`.
2. **Native Blood Crypto/TLS:** Server, client, auth, and OAuth runtimes use Blood's native `std.crypto`, `pkg/tls`, `pkg/http.tls`, and `pkg/jwt` directly — with every unaudited crypto/TLS surface explicitly isolated behind a single internal seam (`runtime/compat`) so future audits or native-library swaps require changing one package, not the fleet.

---

## 1. Blood Workspace & Package Layout

### 1.1 Repository Structure

Blood workspaces are declared in a root `workspace.blood` (`members: [...]`, `toolchain: "0.0.20"`, `grants: [...]`), and each package has its own `package.blood`. Because Blood has **no central registry**, downstream Blood services import library packages via `.Git { url, tag, path }` pointing at subdirectories of `Operation-Leyline/crucible-blood` (e.g., `path: "runtime/server"`).

Separating **downstream-importable runtime packages** (`runtime/*`) from **compiler/codegen/CLI/LSP packages** (`compiler/*`, `codegen/*`, `apps/*`, `tools/*`) keeps downstream dependency graphs tiny and enforces clean capability ceilings:

```text
Operation-Leyline/crucible-blood/
├── workspace.blood                 # toolchain: "0.0.20", members, workspace-level grants
├── package.lock                    # pinned SHA-256 hashes for all .Blood & .Git deps
├── AGENTS.md                       # Blood + Crucible invariants (referencing blood SKILL.md)
├── docs/                           # mirrors/adapts crucible docs + crypto-audit-boundaries.md
│
├── runtime/                        # PUBLISHED / IMPORTABLE by downstream Blood services
│   ├── compat_pure/                # crucible.compat_pure — `caps: []` pre-1.0 shim + pure crypto/JWT seam
│   ├── compat/                     # crucible.compat      — host/net/TLS shim + asymmetric JWS (`pkg/tls`) seam
│   ├── wire/                       # crucible.wire    — op descriptors, codecs, validation, bigdec, MCP
│   ├── server/                     # crucible.server  — phased pipeline, HTTP, SSE/WS, middleware, auth/roles/idempotency
│   ├── lambda/                     # crucible.lambda  — AWS Lambda Runtime API (buffered, streaming, APIGW/ALB/FURL)
│   ├── auth/                       # crucible.auth    — bearer chain, JWT/JWKS, API-key cache/verifier
│   ├── oauth/                      # crucible.oauth   — OAuth 2.1, PKCE, CIMD, metadata, server & store
│   ├── client/                     # crucible.client  — HTTP/2+1.1 transport, retries, pagination, streaming
│   ├── cli_runtime/                # crucible.cli_rt  — generated service CLI runtime, profiles, completion
│   ├── explorer_assets/            # crucible.explorer_assets — embedded static HTML/JS/CSS API explorer
│   └── test/                       # crucible.test    — conformance, auth fixtures, parity matrix, contracts
│
├── compiler/                       # INTERNAL compiler frontend & analysis
│   ├── revision/                   # crucible.revision — generated Git rev & dirty flag leaf package
│   ├── ir/                         # crucible.ir       — canonical IR, format-5 JSON snapshot reader/writer, validation
│   ├── lang/                       # crucible.lang     — lossless .cru lexer, parser, AST, resolver, lowering, fmt, guard
│   └── policy/                     # crucible.policy   — crucible.toml API policy & directional compatibility checks
│
├── codegen/                        # INTERNAL generators (read ONLY crucible.ir, never AST)
│   ├── common/                     # crucible.codegen.common — shared wire descriptions, docs, escaping, snippets
│   ├── core/                       # crucible.codegen        — target selection, ownership manifests, atomic output
│   ├── blood/                      # crucible.codegen.blood  — NEW: Blood server bindings + Blood client SDK
│   ├── rust/                       # crucible.codegen.rust   — Rust server/client bindings & Cargo SDK
│   ├── ts/                         # crucible.codegen.ts
│   ├── python/                     # crucible.codegen.python
│   ├── go/                         # crucible.codegen.go
│   ├── java/                       # crucible.codegen.java
│   ├── csharp/                     # crucible.codegen.csharp
│   ├── kotlin/                     # crucible.codegen.kotlin
│   ├── swift/                      # crucible.codegen.swift
│   ├── dart/                       # crucible.codegen.dart
│   ├── php/                        # crucible.codegen.php
│   ├── ruby/                       # crucible.codegen.ruby
│   ├── cpp/                        # crucible.codegen.cpp
│   ├── c/                          # crucible.codegen.c
│   ├── r/                          # crucible.codegen.r
│   ├── openapi/                    # crucible.codegen.openapi
│   ├── jsonschema/                 # crucible.codegen.jsonschema
│   ├── docs/                       # crucible.codegen.docs
│   ├── infra/                      # crucible.codegen.infra
│   ├── cdk/                        # crucible.codegen.cdk
│   ├── terraform/                  # crucible.codegen.terraform
│   └── cli/                        # crucible.codegen.cli
│
├── tools/
│   ├── sdk_release/                # crucible.sdk.release — npm/PyPI/Cargo/git release & resumable publication.json
│   └── parity/                     # differential parity harness vs Rust crucible (not shipped to users)
│
├── apps/                           # EXECUTABLES
│   ├── cli/                        # crucible.cli -> binary `crucible`
│   └── lsp/                        # crucible.lsp -> binary `crucible-lsp`
│
└── e2e/                            # End-to-end weather service (Blood server + Blood/Rust/TS clients)
    ├── weather_service/            # Blood implementation of e2e/weather-service
    └── weather_client/             # Generated Blood client + live HTTP conformance suite
```

> **Why no `crucible-api` or `crucible-build` Blood package?**
> - Rust `crucible-api` (19 LOC) exists solely as a Cargo feature-alias facade (`server`, `client`, `auth`). Blood has no crate re-export aliasing; downstream Blood services import `runtime/server`, `runtime/client`, `runtime/auth`, `runtime/lambda` explicitly in `package.blood` and use a `bundle` in `crucible.server` for convenient `provide` wiring.
> - Blood has no Cargo `build.rs` compile-time Rust script mechanism. Downstream Blood services regenerate bindings explicitly via `crucible generate blood model/ --out gen/` (checked in or invoked in CI/pre-build, with generated-file ownership tracking and a `--check` drift gate so stale generated files fail CI immediately).

### 1.2 Root `workspace.blood` (Exact Blood `0.0.20` Manifest)

Blood `0.0.20` enforces strict capability propagation: external packages receive **zero** capabilities by default; every direct `Dep` lists its `caps`, and every purely transitive `.Blood` package that needs capabilities requires a workspace-level `Grant` (`via` starting at the direct dependency). Crucially:
1. **Verified `0.0.20` grant rule:** A transitive package may only be named once in `grants`, and packages already listed as a direct `Dep` in workspace members (e.g., `http`, `http.tls`, `tls`, `schedule`) are authorized by their `Dep.caps` rather than duplicate `Grant` entries — so in Phase 0 only `tls.io` requires a root `Grant`.
2. **Verified `0.0.20` capability-ceiling rule:** `blood check` requires a package's declared `caps` to cover every capability declared by its workspace dependencies (rejecting `compiler/ir` with `caps: []` if it depends on `crucible.compat` with `.Net`/`.Fs`). Therefore `runtime/compat` is cleanly split into **`runtime/compat_pure` (`caps: []`)** — depended on by pure `compiler/*`, `codegen/*`, and `runtime/wire` — and **`runtime/compat` (`caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler]`)** for `pkg/tls`, `pkg/http`, `pkg/http.tls`, and random-seeded `SecureMap`.
3. **Zero FFI in core libraries:** We avoid Blood packages that declare `ffi:` blocks (`pkg/diff`, `pkg/walk`, `pkg/watch`) in our core libraries so downstream Blood services never have to grant `allow_ffi: true`.

```blood
Workspace {
    toolchain: "0.0.20"
    members: [
        "compiler/*"
        "runtime/*"
        "apps/*"
    ]
    grants: [
        Grant { via: ["http", "tls.io"], caps: [.Fs, .Net] }
    ]
}
```

### 1.3 Representative `package.blood` Manifests (Pure vs Runtime vs Downstream Consumer)

**Pure compiler package (`compiler/ir/package.blood`) — zero host capabilities, zero FFI:**
```blood
Package {
    name: "crucible.ir"
    version: "0.10.1"
    caps: []
    deps: [
        Dep { name: "crucible.revision" }
        Dep { name: "crucible.compat_pure" }
        Dep { name: "regex", source: .Blood }
        Dep { name: "md", source: .Blood }
    ]
    test_deps: [Dep { name: "verify", source: .Blood }]
}
```

**Pure shim & pure crypto seam (`runtime/compat_pure/package.blood`, `caps: []`):**
```blood
Package {
    name: "crucible.compat_pure"
    version: "0.10.1"
    caps: []
    deps: [
        Dep { name: "jwt", source: .Blood }
    ]
}
```

**Host/TLS shim & asymmetric JWS seam (`runtime/compat/package.blood`):**
```blood
Package {
    name: "crucible.compat"
    version: "0.10.1"
    caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler]
    deps: [
        Dep { name: "crucible.compat_pure" }
        Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Dep { name: "http.tls", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Dep { name: "tls", source: .Blood, caps: [.Fs] }
        Dep { name: "jwt", source: .Blood }
        Dep { name: "schedule", source: .Blood, caps: [.Clock] }
    ]
}
```
*Design rule:* Only `runtime/compat_pure` (for pure `std.crypto.*` + `pkg/jwt`) and `runtime/compat` (for `pkg/tls`, `pkg/http.tls`, and `pkg/http` client defaults) import unaudited crypto/TLS primitives and volatile `std` APIs. Every other package calls `crucible.compat_pure.*` or `crucible.compat.*`. When Blood `0.0.21+` breaks an API or when a future security audit swaps `std.crypto`/`pkg/tls` for an audited FFI library (AWS-LC / OpenSSL), **only the compat layer changes**.

**Downstream Blood service manifest (how e.g. a future `pigeon-blood` consumes Crucible):**
```blood
Package {
    name: "weather_service"
    version: "0.1.0"
    entry: "weather_service.main"
    toolchain: "0.0.20"
    deps: [
        Dep {
            name: "crucible.wire"
            source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", tag: "v0.10.1", path: "runtime/wire" }
        }
        Dep {
            name: "crucible.server"
            source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", tag: "v0.10.1", path: "runtime/server" }
            caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]
        }
        Dep {
            name: "crucible.auth"
            source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", tag: "v0.10.1", path: "runtime/auth" }
            caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler]
        }
        Dep {
            name: "crucible.lambda"
            source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", tag: "v0.10.1", path: "runtime/lambda" }
            caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler]
        }
    ]
    test_deps: [
        Dep {
            name: "crucible.test"
            source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", tag: "v0.10.1", path: "runtime/test" }
        }
    ]
}
```
*(Downstream `workspace.blood` pastes the `Grant` lines printed by `blood pkg add` for `crucible.server`'s transitive `.Blood` packages — zero `allow_ffi` required anywhere in the runtime graph.)*

### 1.4 First-Party Blood `0.0.20` Packages Used vs Avoided

Verified directly against `/home/orca/tools/blood/pkg/*/package.blood`:

| Blood `0.0.20` Package | Caps | FFI? | Used By | Notes / Maturity |
|---|---|---:|---|---|
| `pkg/regex` | `[]` | No | `ir`, `lang`, `policy`, `wire`, `codegen.rust` | Pure Blood Mealy/DFA matcher (`Matcher.compile`, captures, Unicode) |
| `pkg/toml` | `[]` | No | `lang`, `policy`, `codegen`, `cli`, `lsp` | Strict TOML 1.1/1.0 parser + comment-preserving editor |
| `pkg/semver` | `[]` | No | `codegen.rust`, `codegen.cli`, `sdk_release` | Early; SemVer 2.0.0 + Cargo `VersionReq` |
| `pkg/md` | `[]` | No | `ir`, `codegen.common`, `codegen.docs`, `codegen.r` | Pure Blood GFM parser + HTML5 renderer (replaces `pulldown-cmark`) |
| `pkg/jsonrpc` | `[]` | No | `apps/lsp`, `runtime/server` (MCP) | Pure Blood JSON-RPC 2.0 codec (`Id`, `RpcError`, `Message`); matches Blood's own `compiler/lsp` |
| `pkg/tar`, `pkg/zip` | `[]` | No | `tools/sdk_release` | Pure Blood USTAR/PAX/GNU tar & bounded ZIP (+ `std.compress.{gzip,deflate}` for `.tgz`) |
| `pkg/http`, `pkg/http.tls`, `pkg/tls`, `pkg/tls.io`, `pkg/schedule` | `[.Clock, .Fs, .Net, .Process, .Random, .Scheduler]` | No | `runtime/compat`, `runtime/server`, `runtime/client`, `runtime/lambda`, `runtime/auth`, `runtime/oauth`, `tools/sdk_release` | HTTP/1.1 + HTTP/2 + SSE + WS + TLS 1.3 + X.509 + RSA/P-256 primitives. **UNAUDITED TLS/crypto; IPv4-only dialer.** |
| `pkg/jwt` | `[]` | No | `runtime/compat` -> `runtime/auth`, `runtime/test` | Early, **UNAUDITED**. Supports `HS256/384/512` & `EdDSA` only (**missing `RS256`/`ES256`** — see Gap #1 below) |
| `pkg/cache` | `[]` | No | `runtime/auth` (`jwks_cache`, `api_key_cache`) | Early; O(1) LRU + TTL/TTI eviction (replaces custom `lru_map.rs`) |
| `pkg/log` | `[.Clock, .Env, .Fs, .Stdio]` | No | `runtime/server` (`service_log`) | Structured `std.Log` sinks (`Ring`, `Stderr`, `File`, `Filter`) |
| `pkg/metrics` | `[]` | No | `runtime/server` (`middlewares/metrics`) | Early; Prometheus counters/gauges/histograms |
| `pkg/verify` | `[]` | No | `test_deps` across `ir`, `lang`, `wire`, `server` | Property testing, shrinking, model checking (replaces `proptest`) |
| `pkg/time` | `[.Fs]` | No | `runtime/compat` (optional TZif) | Pure `std.time` covers RFC 3339/epoch UTC; `pkg/time` only if named TZ needed |
| `pkg/decimal` | `[]` | No | **NOT used for `bigDecimal`** | **96-bit fixed limit (`max scale 28`)** — cannot represent arbitrary-precision Crucible `bigDecimal`; implement `BigDecimal` over `std.bigint.BigInt` instead |
| `pkg/diff`, `pkg/walk`, `pkg/watch` | varies | **YES** | **Avoided** | Declare `ffi:` blocks (`blood_diff_*`, `getattrlistbulk`, `inotify`/`renameat2`). Use pure `std.sys.Fs.list` recursion (no FFI) and pure Blood Myers diff for `crucible diff` / golden diffs. |

---

## 2. Complete Crate-to-Package Inventory (All 40 Rust Crates + New Blood Target)

Every crate in `crates/*` (176,784 src LOC total in Rust) mapped to its Blood package counterpart, estimated Blood LOC (empirically ~0.70–0.85x of Rust LOC due to terser syntax, no lifetime annotations, `@derive(std.Json)`, and built-in `std.bytes.Bytes`), and verified Blood `0.0.20` gaps/workarounds:

### 2.1 Compiler Frontend, IR, Policy & Release Tooling (53,484 Rust LOC -> 5 Blood Packages)

| Rust Crate | Rust LOC | Blood Package | Est. Blood LOC | Blood `0.0.20` Gaps & Concrete Workarounds |
|---|---:|---|---:|---|
| `crucible-revision` | 56 | `compiler/revision` | ~40 | Blood has no `build.rs` env injection (`CARGO_PKG_VERSION`/git rev). Generate `compiler/revision/rev.blood` via a 15-line build script / CI step (committed default `"dev"` + stamped on release builds). |
| `crucible-ir` | 14,706 | `compiler/ir` | ~11,500 | 1. **Arbitrary-precision `bigDecimal`:** `pkg/decimal` caps at 96-bit/scale 28; implement `BigDecimal { digits: std.bigint.BigInt, scale: i64 }` (~350 LOC) with canonical JSON & constraint comparison.<br>2. **Format 1–5 snapshot compat (`snapshot.rs`):** Implement exact JSON serializer/deserializer over `std.json.Cursor`/`Value` preserving `serde` field names and `FORMAT = 5` compatibility.<br>3. **Insertion-ordered maps:** `std.Map` preserves insertion order unless `.remove()` is called; use `std.OrderedMap` or `.shift_remove()` whenever keys are mutated (`indexmap` parity). |
| `crucible-lang` | 20,659 | `compiler/lang` | ~16,500 | 1. **Lossless CST/AST & recursive enums:** Blood supports recursive enums (uniquely owned cells, stackless `.clone()`); avoid self-referential structs (`Box`/`Vec` breaks cycles).<br>2. **Directory walking (`package.rs`):** Use pure `std.sys.Fs.list` (zero FFI) instead of `pkg/walk`.<br>3. **Git backfill (`freeze --at`):** Invoke `git` via `std.sys.Process` (same as Rust CLI) or `pkg/git` (early). |
| `crucible-policy` | 3,992 | `compiler/policy` | ~3,200 | Pure over `crucible.ir` + `pkg/toml` + `pkg/regex`. Zero gaps. |
| `crucible-sdk-release` | 8,071 | `tools/sdk_release` | ~6,800 | 1. **HTML parsing for PyPI simple index (`scraper`):** Blood has no HTML5 DOM parser; write a strict ~150 LOC `<a href="...">` link extractor for PEP 503 simple HTML (or query PyPI's PEP 691 JSON API `application/vnd.pypi.simple.v1+json` directly with `std.json`!).<br>2. **HTTPS downloads (`ureq`):** Use `crucible.compat.http` (`http.ClientFetch` + `http.tls.Live`, enforcing HTTPS-only + origin-bound auth stripping on redirect). Note IPv4-only dialer caveat.<br>3. **Archives (`tar`/`flate2`/`zip`):** Covered natively by `pkg/tar` + `std.compress.gzip` + `pkg/zip`. |

### 2.2 Code Generation Targets (57,178 Rust LOC -> 24 Blood Packages, Including New `codegen/blood`)

All generators are pure functions `IR -> Vec<GeneratedFile>` with **`caps: []`** (zero host access, zero FFI, 100% deterministic, fully cacheable under `blood test`):

| Rust Crate | Rust LOC | Blood Package | Est. Blood LOC | Notes / Gaps |
|---|---:|---|---:|---|
| `crucible-codegen-common` | 9,896 | `codegen/common` | ~7,800 | Uses `pkg/md` (replaces `pulldown-cmark`), `pkg/toml`, `pkg/regex`, `std.crypto.sha256`, `std.enc.base64`, `std.json`. URL parsing via `http.Url` (or pure ~150 LOC RFC 3986 parser in `crucible.compat.url` so `codegen/common` stays `caps: []`!). |
| `crucible-codegen` | 5,772 | `codegen/core` | ~4,600 | Target registry, generated-file ownership ledger (`.crucible-manifest`), atomic publication via `std.sys.Fs.write_atomic` (in CLI/host layer so core stays pure). |
| ***(New Target)*** | — | **`codegen/blood`** | **~4,500** | **Emits idiomatic Blood server bindings (`service`, typed op traits/layers, validation, `http.App` router, explorer/MCP metadata) + standalone Blood client SDK (`<Service>Client`).** |
| `crucible-codegen-rust` | 10,134 | `codegen/rust` | ~8,500 | Highest-complexity existing target (server + client + Cargo SDK + 33k LOC test suite). Uses `pkg/regex` + `pkg/semver`. |
| `crucible-codegen-ts` | 3,619 | `codegen/ts` | ~3,000 | Bundles `runtime.ts` via `const` raw string / embedded file; zero Blood gaps. |
| `crucible-codegen-docs` | 3,298 | `codegen/docs` | ~2,600 | Uses `pkg/md` + `crucible.explorer_assets`. |
| `crucible-codegen-java` | 2,698 | `codegen/java` | ~2,200 | Pure string/Bytes emission + `std.crypto.sha256` for provenance hashes. |
| `crucible-codegen-kotlin` | 2,662 | `codegen/kotlin` | ~2,200 | Pure emission. |
| `crucible-codegen-c` | 2,515 | `codegen/c` | ~2,100 | Pure emission. |
| `crucible-codegen-cpp` | 2,399 | `codegen/cpp` | ~2,000 | Pure emission. |
| `crucible-codegen-csharp` | 2,393 | `codegen/csharp` | ~2,000 | Pure emission. |
| `crucible-codegen-php` | 2,370 | `codegen/php` | ~2,000 | Pure emission. |
| `crucible-codegen-swift` | 2,367 | `codegen/swift` | ~2,000 | Pure emission. |
| `crucible-codegen-go` | 2,326 | `codegen/go` | ~1,950 | Pure emission. |
| `crucible-codegen-ruby` | 2,119 | `codegen/ruby` | ~1,800 | Pure emission. |
| `crucible-codegen-r` | 2,078 | `codegen/r` | ~1,750 | Pure emission + `pkg/md`. |
| `crucible-codegen-dart` | 2,055 | `codegen/dart` | ~1,750 | Pure emission. |
| `crucible-codegen-python` | 1,981 | `codegen/python` | ~1,650 | Pure emission. |
| `crucible-codegen-openapi` | 849 | `codegen/openapi` | ~700 | Pure emission (already validated in Prototype 1!). |
| `crucible-codegen-cdk` | 682 | `codegen/cdk` | ~550 | Pure emission over `codegen/infra`. |
| `crucible-codegen-terraform` | 529 | `codegen/terraform` | ~450 | Pure emission over `codegen/infra` + `codegen/go`. |
| `crucible-codegen-cli` | 489 | `codegen/cli` | ~400 | Emits standalone Rust **and/or Blood** service CLI packages (`pkg/semver`). |
| `crucible-codegen-infra` | 427 | `codegen/infra` | ~350 | Pure binding resolution against `crucible.ir`. |
| `crucible-codegen-jsonschema` | 93 | `codegen/jsonschema` | ~90 | Thin wrapper over `codegen/common` schema builder. |
| `crucible-build` | 3,802 | *(replaced by CLI + optional `tools/build_helper`)* | ~600 | Blood services invoke `crucible generate blood`; Rust services during transition see Section 5.2. |

### 2.3 CLI & LSP Applications (16,117 Rust LOC -> 2 Blood Executables)

| Rust Crate | Rust LOC | Blood Package | Est. Blood LOC | Notes / Gaps |
|---|---:|---|---:|---|
| `crucible-cli` | 5,510 | `apps/cli` (`crucible`) | ~4,500 | Implements all 11 subcommands (`new`, `check`, `diff`, `capabilities`, `generate`, `freeze`, `compile`, `sdk`, `scaffold`, `upgrade-guide`, `export-artifact`) using Blood's built-in `cli` / `@derive(cli.Command)`. Single binary expected ~3–5 MiB (vs 35.1 MiB Rust). |
| `crucible-lsp` | 10,607 | `apps/lsp` (`crucible-lsp`) | ~8,500 | Uses `pkg/jsonrpc` (pure Blood JSON-RPC 2.0) + ~200 LOC `Content-Length` stdio framer (exact architecture of Blood's own `compiler/lsp`!). Needs ~600 LOC LSP protocol struct definitions (`InitializeParams`, `Diagnostic`, `CompletionItem`, `SemanticTokens`, `TextEdit`, `WorkspaceEdit`) with `@derive(std.Json)` (replacing `lsp-types` + `lsp-server`). Supports diagnostics, completion, semantic tokens, go-to-def, rename, folding, formatting, quick fixes. |

### 2.4 Runtime, Wire, Auth, OAuth, Lambda, Client & Test Packages (48,554 Rust LOC -> 10 Blood Packages)

| Rust Crate | Rust LOC | Blood Package | Est. Blood LOC | Blood `0.0.20` Gaps & Concrete Workarounds |
|---|---:|---|---:|---|
| `crucible-api` | 19 | *(absorbed into explicit `runtime/*` deps + `bundle`)* | 0 | No crate-alias facade needed in Blood. |
| `crucible-explorer-assets` | 13 (+assets) | `runtime/explorer_assets` | ~50 (+assets) | Static HTML/JS/CSS embedded via `const` string/byte arrays (verify Blood's large-`const` `.rodata` GEP path works cleanly for ~100 KiB explorer bundle). |
| `crucible-wire` | 6,837 | `runtime/wire` | ~5,500 | 1. **`serde_path_to_error` parity:** Build a path-tracking cursor wrapper (`PathCursor` over `std.json.Cursor`) recording field/index stack (`$.city.location.latitude`) on every decode/validation error (~300 LOC).<br>2. **`jsonschema` (MCP feature):** Blood has no JSON Schema Draft 2020-12 validator; write a focused ~600 LOC Draft 2020-12 validator (`type`, `required`, `properties`, `additionalProperties`, `items`, `enum`, `min/maxLength`, `minimum/maximum`, `pattern`, `oneOf`/`anyOf`) covering Crucible's MCP tool input schemas.<br>3. **`BigDecimal` / `BigInt`:** Shared from `crucible.compat` (`std.bigint.BigInt`). |
| `crucible-server-runtime-rust` | 24,038 | `runtime/server` + `runtime/lambda` | ~17,500 + ~2,200 | 1. **HTTP/SSE/WS:** Native `pkg/http` (`http.App`, `Router`, `serve_on_signals_handler`, `serve_sharded_until`, `sse_writer`, WS upgrade).<br>2. **Page tokens:** Native `std.crypto` `chacha20_poly1305` + `hkdf_sha256` + `std.enc.base64` via `runtime/compat`.<br>3. **Idempotency:** `std.crypto.sha256` + pluggable `service IdempotencyStore`.<br>4. **AWS Lambda host (`runtime/lambda`):** Pure Blood HTTP/1.1 client loop polling `http://$AWS_LAMBDA_RUNTIME_API/2018-06-01/runtime/invocation/next` (loopback cleartext HTTP -> no TLS needed!), decoding APIGW REST/HTTP v1/v2, ALB, Function URL, and direct JSON invoke events + chunked streaming responses.<br>5. **Trap isolation & shutdown:** See Section 3.3! |
| `crucible-auth` | 2,893 | `runtime/auth` | ~2,400 | **CRITICAL GAP — `RS256` / `ES256` JWT verification:** `pkg/jwt` in Blood `0.0.20` only supports `HS256/384/512` and `EdDSA`, whereas Cognito/OIDC JWKS tokens use `RS256` (RSA-PKCS1v1.5 SHA-256) and `ES256` (P-256 ECDSA). **Workaround:** `pkg/tls` already contains pure-Blood `rsa.blood`, `p256.blood`, `ecdsa.blood`, and `sha2.blood`! Expose/wrap JWK (`n`/`e`, `x`/`y`) -> RS256 & ES256 verification inside `runtime/compat/crypto_jws.blood` (~450 LOC) alongside `pkg/jwt` for HS/EdDSA, plus `pkg/cache` for JWKS/API-key LRU+TTL caching and `std.sync.Shared<Mutex<...>>` for single-flight JWKS refresh. |
| `crucible-oauth` | 3,201 | `runtime/oauth` | ~2,600 | Pure Blood over `std.crypto` (`sha256`, `ct_eq`), `std.sys.Random`, `std.enc.base64` (base64url), and `crucible.compat.http` (CIMD metadata fetch over `http.tls.Live`). |
| `crucible-client-runtime-rust` | 3,535 | `runtime/client` | ~2,800 | Built on `pkg/http` (`http.Client.Reactor` + `http.tls.Live`), `pkg/schedule` (jittered retries), `std.tasks.CancelToken`, `http.HttpStream` (SSE), and WS client. **Caveat:** `pkg/http` dialer is IPv4-only until upstream Blood adds IPv6. |
| `crucible-cli-runtime` | 1,055 | `runtime/cli_runtime` | ~900 | Uses Blood `cli` (`@derive(cli.Command)`), `pkg/toml` profiles, `runtime/client`, and `pkg/jsonrpc` for MCP stdio bridge. |
| `crucible-test` | 3,898 | `runtime/test` | ~3,000 | Response conformance against `crucible.ir`, credential fixtures (signed via `runtime/compat` HS256/EdDSA/RS256/ES256 test keys), authorization parity matrix, pagination/idempotency contracts, and `http.Call.Loopback` + `pkg/verify` helpers. |

---

## 3. Blood Server Runtime & Blood Target Design

### 3.1 What Generated Blood Server & Client Code Looks Like

Keeping `AGENTS.md`'s core invariant (**"Generated code is thin: types, `'static` descriptions, traits/services. Behavior belongs in the framework"**), `crucible generate blood` emits idiomatic Blood that leverages Blood's effect system (`service` / `layer` / `provide`) instead of Rust's `async-trait` + `Arc<dyn ...>` boxing:

#### Generated Contract (`gen/weather_api.blood`)
```blood
namespace weather.api

/// Generated from tests/models/weather (crucible-blood 0.10.1). Do not edit.
@derive(std.Json, Eq, Show)
pub struct CitySummary {
    pub id: str
    pub name: str
    pub population: i64 = 0
    pub updatedAt: Option<crucible.wire.Timestamp> = .None
    pub createdAt: Option<i64> = .None
}

@derive(std.Json, Eq, Show)
pub struct GetCityInput {
    pub cityId: str
    pub at: Option<crucible.wire.Timestamp> = .None
}

@derive(std.Json, Eq, Show)
pub struct GetCityOutput {
    pub city: CitySummary
    pub forecast: Option<Map<str, std.json.Value>> = .None
    pub requestId: Option<str> = .None
}

@derive(std.Json, Eq, Show)
pub struct NotFoundError {
    pub message: str
    pub resourceId: str
}

/// Typed operation service implemented by the service author's layer(s).
pub service GetCityOp {
    fn get_city(ctx: crucible.server.RequestContext, input: GetCityInput)
        -> GetCityOutput
        fails { NotFoundError, crucible.wire.ServiceError }
}

/// Static compiled description table for validation, OpenAPI explorer, MCP, and permissions.
pub const SERVICE_DESC: crucible.wire.ServiceDesc = ...

/// Generated dispatcher layer wiring all operations into `crucible.server.Dispatcher`.
pub layer WeatherDispatcher: crucible.server.Dispatcher needs { GetCityOp, CreateCityOp, ListCitiesOp, PingOp } {
    fn routes(mut b: crucible.server.RouteTable) fails { crucible.server.RouteConflict } {
        b.add(.Get, "/ping", 0, PING_OP_DESC)?
        b.add(.Get, "/cities/{cityId}", 1, GET_CITY_OP_DESC)?
        b.add(.Get, "/cities", 2, LIST_CITIES_OP_DESC)?
        b.add(.Post, "/cities", 3, CREATE_CITY_OP_DESC)?
    }

    fn dispatch(route_id: u32, ctx: crucible.server.RequestContext, req: crucible.server.WireInput)
        -> crucible.server.WireOutput
    {
        match route_id {
            1 => crucible.server.run_op(
                GET_CITY_OP_DESC, ctx, req,
                { raw => decode_and_validate_get_city(raw)? },
                { c, inp => GetCityOp.get_city(c, inp)? },
                { out => encode_get_city(out) },
                { err => encode_not_found(err) },
            )
            // ...
            _ => crucible.server.WireOutput.not_found()
        }
    }
}
```

#### Service Author's Handler & Host (`src/operations/city/get_city.blood` & `src/main.blood`)
```blood
namespace weather_service

pub layer GetCityOp.Live: weather.api.GetCityOp needs { CityStore } {
    fn get_city(ctx: crucible.server.RequestContext, input: weather.api.GetCityInput)
        -> weather.api.GetCityOutput
        fails { weather.api.NotFoundError, crucible.wire.ServiceError }
    {
        let .Some(city) = CityStore.get(input.cityId) else {
            fail weather.api.NotFoundError { message: "No such city", resourceId: input.cityId }
        }
        weather.api.GetCityOutput { city, requestId: .Some(ctx.request_id.clone()) }
    }
}

pub fn main() -> u8 {
    provide {
        std.sys.Host
        CityStore.Memory
        GetCityOp.Live
        weather.api.WeatherDispatcher
        crucible.server.Middleware.ServiceLog
        crucible.server.Middleware.Metrics
        crucible.server.App.JsonProtocol
    } {
        try {
            crucible.server.host_from_env()? // HTTP (pkg/http) or AWS Lambda (runtime/lambda)
            0u8
        } catch {
            err => { std.sys.Stdio.eprintln("fatal: $err"); 1u8 }
        }
    }
}
```

#### Why Custom `crucible.server.App` Instead of Raw `@derive(http.Api)`?
Blood's `pkg/http` offers `@derive(http.Api)` for simple REST services, but Crucible requires:
- Multi-version contract serving (a single server serves `v1`..`vN` via version headers/projections),
- Bound members across path + query + headers + body + raw binary payloads (`PutCityPhoto`),
- Typed phased middleware (`Middleware`, `OperationAwareMiddleware`, `TypedInterceptor`) chained via Blood's left-to-right wrapping layers (`layer Middleware.Log: Middleware needs { Middleware } { ... .. }`)!
- Unified transport across HTTP/1.1, HTTP/2, AWS Lambda (buffered & streaming), WebSocket channels, MCP JSON-RPC, and in-process `http.Call.Loopback` testing.

Using `pkg/http`'s lower-level `http.App` + `http.Router` + `http.serve_sharded_until` / `http.serve_on_signals_handler` gives us **100% of Blood's zero-copy HTTP performance** (0.20 µs in-process, 52k req/s single-thread TCP, 2.3 MiB RSS) while preserving Crucible's exact phased pipeline!

#### Generated Blood Client (`gen/weather_client.blood`)
```blood
pub struct WeatherClient {
    pub transport: crucible.client.Transport
}

pub fn WeatherClient.get_city(c: WeatherClient, input: GetCityInput)
    -> GetCityOutput
    needs { http.Client }
    fails { NotFoundError, crucible.client.ClientError }
{ ... }
```
Notice how clean testing becomes: `provide { CityStore.Memory, ..., WeatherDispatcher, crucible.server.App.JsonProtocol, http.Call.Loopback }` lets unit tests drive `WeatherClient` directly against the real server pipeline **with zero sockets, deterministic clock, and deterministic RNG**!

### 3.2 Native Blood Crypto / TLS Isolation Boundary (`runtime/compat`)

Per Owner Decision #2, we use Blood's native crypto and TLS directly, while isolating **100% of unaudited cryptographic and TLS calls** inside `runtime/compat/` and explicitly tagging every module with `/// AUDIT-SURFACE:`:

| Feature | Crucible Consumer | Isolated `runtime/compat` Module | Underlying Blood `0.0.20` Primitive | Audit / Gap Status |
|---|---|---|---|---|
| HTTPS Client (JWKS, OAuth CIMD, SDK client, `sdk-release`) | `auth`, `oauth`, `client`, `sdk_release` | `compat/http_tls.blood` | `pkg/http.tls` (`http.tls.Live`) -> `pkg/tls/io` -> `pkg/tls` | **UNAUDITED** TLS 1.3 + X.509; **IPv4-only dialer** |
| HTTPS Server (optional; prod usually terminates TLS at ALB/CloudFront/Caddy) | `server` | `compat/http_tls.blood` | `pkg/http` `BoundServer.run_tls` / `http.accept_tls` -> `pkg/tls` | **UNAUDITED** TLS 1.3 |
| Page Tokens (AEAD sealing + key derivation) | `server` (`page_tokens`) | `compat/crypto_aead.blood` | `std.crypto.chacha20_poly1305` + `std.crypto.hkdf_sha256` | **UNAUDITED** (`std.crypto`) |
| Idempotency & API-Key Digests + Constant-Time Compare | `server` (`idempotency`), `auth`, `oauth` | `compat/crypto_hash.blood` | `std.crypto.sha256` + `std.crypto.hmac_sha256` + `std.crypto.ct_eq` | **UNAUDITED** (`std.crypto`) |
| JWT Sign & Verify (`HS256/384/512`, `EdDSA`) | `auth`, `test` | `compat/crypto_jwt.blood` | `pkg/jwt` (`std.crypto`) | **UNAUDITED** (`pkg/jwt`) |
| **JWT Verify (`RS256/384/512`, `ES256`)** | `auth` (Cognito/OIDC JWKS), `test` | `compat/crypto_jws_asym.blood` | `pkg/tls` (`rsa.blood`, `p256.blood`, `ecdsa.blood`, `sha2.blood`) + JWK parser | **UNAUDITED** + custom ~450 LOC JWS glue (missing from `pkg/jwt` 0.0.20) |
| Secrets Zeroization & Redacted Logging | `auth`, `oauth`, `server` | `compat/secret.blood` | `std.crypto.Secret` + `std.crypto.Wipe` + `std.Redacted<T>` | Flat non-`Copy` structs only (never match-copy enum payloads!) |
| HashDoS-Safe Maps (untrusted HTTP headers/query/JSON keys) | `server`, `wire`, `auth` | `compat/secure_map.blood` | `std.SecureMap` (keyed SipHash-1-3 via `std.sys.Random`) | Mandatory for all request-derived maps |

**Deployment Note (Explicitly Documented for Operators):**
- On **AWS Lambda** (behind API Gateway / ALB / Function URL) and **ECS/EC2** (behind ALB/Caddy/Cloudflare), inbound client TLS is terminated at AWS/edge, so `crucible.server` serves plain HTTP on loopback/VPC (`http.TlsNone`) and never exposes `pkg/tls` server code to the public internet.
- Outbound HTTPS calls (`auth` JWKS fetch, `oauth` CIMD, `client` SDK) use `pkg/http.tls` directly per Decision #2; keeping all calls behind `compat/http_tls.blood` and `compat/crypto_*.blood` means a future switch to audited Blood 1.0 crypto or an `extern service` AWS-LC/OpenSSL bridge is a single-package drop-in change.

### 3.3 Concrete Mitigations for Blood `0.0.20` Sharp Edges

1. **Whole-Process Crash on Runtime Traps (`exit 101`, no `defer`, no graceful drain):**
   - **Risk:** In Blood `0.0.20`, integer overflow, `v[i]` out-of-bounds, `s[a..b]` non-UTF-8 boundary, division by zero, or `requires` violation in ANY handler terminates the entire server process with exit code `101`, dropping all in-flight connections.
   - **Mandatory Runtime Mitigations (enforced by code review + `blood lint` + fuzzing):**
     - **Never index untrusted offsets with `v[i]` or `s[a..b]`** in `wire`, `server`, `auth`, `oauth`, or generated decoders: always use `v.get_view(i)` / `std.bytes` checked slicing / `s.is_char_boundary(i)`.
     - **Never use raw `+`, `-`, `*`, `/` on untrusted numbers** (e.g., `Content-Length`, `maxResults`, page limits, timestamps, decimal arithmetic): always use `checked_add`/`checked_sub`/`checked_mul`/`checked_div` returning `std.Overflow` -> mapped to HTTP `400 ValidationException`.
     - **Never use `std.Map` for untrusted request keys** (headers, query params, JSON object maps, idempotency caches): always use `std.SecureMap` seeded from `std.sys.Random` at server startup (passing `SipKey` into pure sub-functions so pure tests stay deterministic!).
     - **Fuzz every parser & decoder** with `blood test --fuzz` (built into Blood `0.0.20`!) as a mandatory CI gate: any trap (`exit 101`) on fuzz input fails CI.
     - **Process supervision:** Document that containerized deployments run behind a fast-restarting supervisor (systemd/ECS/Lambda), and keep `serve_sharded_until` multi-worker sharding clean.
2. **Ownership-Checker Gaps & Compiler Quirks Observed in Prototype Evaluation:**
   - Avoid early `return` inside closures (triggered `[check] unsupported construct: malformed` in Prototype 2); use expression-oriented `if / else` blocks inside `Shared.with_mutex` callbacks.
   - Never pass closures into locals/fields (second-class); pass callbacks directly at call sites or use `service`/`layer` dispatch.
   - Keep `: view str` annotations on borrowed string slices (`let tail: view str = s[a..b]`) to guarantee zero-allocation views.
   - Never use `str.clear()` in pure functions (taints tests to uncacheable `HostEffectful`); reuse `std.bytes.Bytes` (`b.clear()`) instead.
   - Never put `std.crypto.Secret` inside an enum payload (Blood `match` copies enum payloads); hold secrets in flat non-`Copy` structs and wipe via `defer`.
   - Test memory safety under `BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1` and `blood test --asan` / `--ubsan` / `--tsan` in CI (all supported natively by `blood 0.0.20`!) to catch any pre-alpha ownership-checker soundness bugs before release.
3. **IPv4-Only HTTP Dialer (`pkg/http`):**
   - `http.Client.Reactor` and `http.ClientFetch` connect over IPv4 only in `0.0.20`.
   - Document explicitly for `runtime/client`, `runtime/auth` (JWKS), `runtime/oauth` (CIMD), and `runtime/lambda` (`AWS_LAMBDA_RUNTIME_API` is `127.0.0.1:9001`, always IPv4 — unaffected!). Dual-stack AWS endpoints resolve both A and AAAA records, so IPv4 succeeds on dual-stack hosts; **IPv6-only VPCs/Subnets are unsupported** until upstream Blood adds IPv6 to `pkg/http`.
4. **No Guaranteed Tail-Call Elimination:**
   - Recursive `.cru` parsers (`compiler/lang`) and JSON/schema walkers (`runtime/wire`) must enforce explicit recursion depth bounds (`MAX_DEPTH = 128`, matching `std.json.MAX_DEPTH`) and use stateful `loop (...) { continue(...) }` for unbounded streams (HTTP accept loop, Lambda poll loop, LSP read loop).

---

## 4. Differential Parity Harness (`tools/parity/`)

Every phase is gated by an automated differential harness comparing the Blood workspace (`crucible-blood`) directly against a pinned checkout/binary of Rust `crucible` (`Operation-Leyline/crucible`).

### 4.1 Five Parity Layers & Objective Gates

| Parity Layer | Corpus / Input | Comparison Method | Pass Gate |
|---|---|---|---|
| **1. Front-End & Diagnostics** | All **173 model packages** in `Operation-Leyline/crucible/tests/models/*` (valid + refusal models) | Run `rust-crucible check` and `blood-crucible check` (and `--policy`) across all 173 models | 100% exit-code parity (accept vs refuse), 100% diagnostic code & shape-span parity, normalized message check |
| **2. Canonical IR Snapshot Parity** | Every valid model in `tests/models/*` + `e2e/weather-model` + frozen release snapshots | Run `rust-crucible compile --json` vs `blood-crucible compile --json` (`snapshot.rs` `FORMAT = 5`) | **Byte-for-byte identical canonical JSON** (after normalizing the `"compiler"` metadata string). Guarantees nullability, constraints, HTTP bindings, pagination, errors, timestamps, permissions, and roles match 100% before any generator runs! |
| **3. Formatter & Compatibility Diff Parity** | All `.cru` files in `tests/models/*` + `tests/models/version-*` pairs + `crucible diff --json` | Compare formatted `.cru` output and `diff --json` findings (direction, severity, shape ID, rule ID) | **Byte-for-byte identical** formatted `.cru` and canonical `diff --json` |
| **4. All-Language Codegen Golden Parity** | All **22 golden directories** (`crates/crucible-codegen-*/tests/golden`) across 14 client languages + Rust server + OpenAPI + JSON Schema + Docs + CDK + Terraform + CLI | Run `blood-crucible generate <target>` and diff generated file trees against Rust `crucible` golden outputs (normalizing provenance commit/compiler string) + run existing downstream consumer suites (`tools/test-ts.sh`, `tools/test-c.py`, `tools/test-r.py`, `tools/test-cli.py`, `tools/test-consumers.py`) | **Byte-for-byte file-tree parity** on every target + 100% green downstream consumer test suites |
| **5. Live Wire & Protocol Conformance (`e2e/weather`)** | Cross-matrix over live HTTP: **(A)** Rust `weather-client` + TS client -> **Blood `weather-service`**, **(B)** **Blood `weather-client`** -> Rust `weather-service`, **(C)** **Blood `weather-client`** -> **Blood `weather-service`**, plus Lambda event JSON fixtures & MCP JSON-RPC fixtures | Run full `e2e` integration suite + `tools/test-e2e.sh` + `crucible-test` response conformance & auth parity matrix | 100% green across all 3 client×server pairings, identical HTTP status codes, headers, error JSON shapes, pagination tokens, idempotency replays, and SSE/WS frames |

### 4.2 Running the Harness
- `tools/parity/run_parity.blood` (or thin CI runner) takes `--rust-bin <path/to/rust-crucible> --rust-repo <path/to/Operation-Leyline/crucible>` so the Blood repo never duplicates the 173 test models manually during development (or pins a read-only git submodule / vendored fixture snapshot at a specific Rust `crucible` commit SHA for reproducible CI!).
- **Recommended CI fixture strategy:** Pin `Operation-Leyline/crucible` at a specific commit SHA in CI checkout (`actions/checkout` into `_upstream_rust_crucible/`) so every PR in `crucible-blood` runs the full differential suite without copying 173 models into Git history.

---

## 5. Phased Build & Fleet Migration Roadmap

### 5.1 Phase Breakdown, Milestones & Exit Criteria

| Phase | Scope & Deliverables | Key Dependencies | Objective Exit Criteria |
|---|---|---|---|
| **Phase 0: Bootstrap & Parity Harness** *(1–2 weeks)* | Create `Operation-Leyline/crucible-blood`; commit `workspace.blood` (`toolchain: "0.0.20"`), `package.lock`, `AGENTS.md`, CI workflow (`blood check`, `blood lint`, `blood test`, `--asan`/`--ubsan`, `BLOOD_RT_SCRUB=1`), `runtime/compat` (including `BigDecimal`, `PathCursor`, crypto/TLS/RS256+ES256 JWS seam), `compiler/revision`, and `tools/parity` runner. | Blood `0.0.20` toolchain; read-only pin of Rust `crucible` | CI green on Linux x86_64 (+ macOS arm64); `compat` unit + wycheproof/RFC test vectors pass for ChaCha20-Poly1305, HKDF, SHA-256, HS256, EdDSA, RS256, ES256, `BigDecimal`; `tools/parity` harness invokes Rust `crucible` and reports diffs cleanly. |
| **Phase 1: Frontend, IR, Policy & Core CLI** *(3–5 weeks)* | Implement `compiler/ir` (full IR + `FORMAT = 5` snapshot reader/writer + validation), `compiler/lang` (lossless lexer, parser, AST, resolver, lowering, source map, formatter, compatibility guard, frozen releases), `compiler/policy`, and `apps/cli` (`check`, `compile`, `diff`, `freeze`, `upgrade-guide`, `capabilities`). | Phase 0 | **100% pass on Parity Layers 1, 2, and 3** across all 173 models in `tests/models/*`: byte-for-byte identical `compile --json` IR snapshots, identical accept/refuse diagnostics, identical `diff --json`. Fuzz test `compiler/lang` for 10 min with zero `exit 101` traps. |
| **Phase 2: Blood Runtime, Blood Target & Weather E2E** *(4–6 weeks)* | Implement `runtime/wire`, `runtime/server` (phased pipeline, HTTP, JSON/Invoke/MCP protocols, middleware, interceptors, page tokens, idempotency, permissions, roles, versioning, SSE/WS, explorer), `runtime/lambda` (Lambda Runtime API + APIGW/ALB/FURL buffered & streaming), `runtime/auth`, `runtime/oauth`, `runtime/client`, `runtime/explorer_assets`, `runtime/test`, and **`codegen/blood`** (Blood server + client generator). Build `e2e/weather_service` & `e2e/weather_client`. | Phase 1 | **100% pass on Parity Layer 5:** Rust `weather-client` and TS client pass all tests against Blood `weather-service`, and Blood `weather-client` passes against Rust `weather-service`. Benchmark suite (`requests`, `allocations`, live TCP, Lambda mock) passes with zero traps under `--fuzz` and `--asan`. |
| **Phase 3: All-Language Codegen Parity** *(5–8 weeks, highly parallelizable across targets)* | Implement `codegen/common` and `codegen/core`, then port all remaining 21 targets in 3 waves:<br>- **Wave 3A (High-priority active fleet targets):** `codegen/rust`, `codegen/ts`, `codegen/openapi`, `codegen/jsonschema`, `codegen/docs`, `codegen/cli` + `runtime/cli_runtime`.<br>- **Wave 3B (Infrastructure & core SDKs):** `codegen/infra`, `codegen/cdk`, `codegen/terraform`, `codegen/python`, `codegen/go`, `codegen/java`, `codegen/kotlin`.<br>- **Wave 3C (Remaining client languages):** `codegen/csharp`, `codegen/swift`, `codegen/dart`, `codegen/php`, `codegen/ruby`, `codegen/cpp`, `codegen/c`, `codegen/r`.<br>Wire `crucible generate`, `crucible new`, `crucible scaffold`, `crucible export-artifact`. | Phase 1 (`codegen/common`), Phase 2 (`runtime/cli_runtime`) | **100% pass on Parity Layer 4:** byte-for-byte golden tree parity across all 22 golden suites + green runs of `tools/test-ts.sh`, `tools/test-c.py`, `tools/test-r.py`, `tools/test-cli.py`, and `tools/test-consumers.py` (including `e2e/weather` and `tests/consumers/leyline`) using output generated by the Blood `crucible` binary! |
| **Phase 4: LSP & SDK Release Tooling** *(3–4 weeks)* | Implement `apps/lsp` (`crucible-lsp` over `pkg/jsonrpc` + stdio `Content-Length` framer: diagnostics, completion, semantic tokens, go-to-def, hover, rename, folding, formatting, quick fixes) and `tools/sdk_release` (`crucible sdk` subcommands: npm/PyPI/Cargo/git inspection, semver rule, HTTPS downloads, resumable `publication.json`). | Phase 1, Phase 3 | Differential LSP protocol test suite passes against Rust `crucible-lsp` transcripts; IntelliJ plugin (`crucible-intellij`) runs against Blood `crucible-lsp` binary cleanly; `crucible sdk` passes dry-run & archive-inspection parity tests. |
| **Phase 5: Downstream Migration & Fleet Cutover Readiness** *(Ongoing)* | Publish tagged `crucible-blood` release binaries (`crucible`, `crucible-lsp`) and Git tags (`v0.10.x-blood.1`). Run first pilot migrations (see Section 5.2 & 5.3). | Phases 2–4 | First non-critical Blood service running end-to-end on `crucible-blood` runtime; Rust services optionally using Blood `crucible` CLI/LSP with zero regressions. |

### 5.2 What Existing Rust Services Do During Transition

Existing Rust services (`leyline`, `argus`, `pigeon`, `yoru`, `cardea`, `grimoire-cloud`, `seshat`, `zorya`) depend on Rust `crucible-build` (in `build.rs`) and Rust `crucible-server-runtime-rust` (at runtime). The migration must **never force a flag-day rewrite**:

1. **Phases 0–2 (Zero disruption to Rust fleet):**
   - All Rust services stay on `Operation-Leyline/crucible` (`crucible-build` + `crucible-server-runtime-rust`) untouched.
   - `crucible-blood` proves itself independently via the differential parity harness and `e2e/weather`.
2. **Phases 3–4 (Optional drop-in CLI & LSP replacement for Rust repos — high DX win, zero runtime risk):**
   - Once Wave 3A (`codegen/rust`, `ts`, `openapi`, `docs`) and Phase 4 (`crucible-lsp`) pass 100% golden parity, Rust repos can adopt the **Blood `crucible` CLI** (for CI `crucible check`, `crucible diff`, `crucible generate`, `crucible sdk`) and **Blood `crucible-lsp`** (in editors/IntelliJ) immediately — getting ~10x smaller binaries, ~1.8x faster model checking, and instant upgrades while **keeping `crucible-server-runtime-rust` unchanged**.
   - **Important `build.rs` decision for Rust services:**
     - **Option A (Recommended during transition):** Rust services keep Cargo `crucible-build` (in `Operation-Leyline/crucible`) for `build.rs` until a service migrates to Blood, OR
     - **Option B (Thin CLI-invoking `crucible-build` shim):** If we want a single compiler source of truth sooner, replace `crucible-build`'s internals with a ~200 LOC Rust shim that shells out to the pinned `crucible` (Blood) binary (`crucible generate rust ... --out $OUT_DIR`) — eliminating ~120k LOC of Rust compiler crates from every downstream service's `Cargo.lock` and cutting downstream clean Rust builds significantly! *(Only adopt Option B after Phase 3 Wave 3A passes `tools/test-consumers.py` 100% and prebuilt `crucible` binaries are distributed via `setup-crucible` CI action.)*
3. **Phase 5 (First Blood service migration order):**
   - **Pilot 1 (Lowest blast radius, pure Crucible contract):** **`grimoire-cloud`** (2.8k LOC Rust, tiny `.cru` sync API) or a new internal developer tool/service — validates `crucible.server`, `crucible.auth`, `crucible.lambda`, and `codegen/blood` in a real repo without heavy AWS SDK sprawl.
   - **Pilot 2 (Standalone CLI consumer of `codegen/blood` client):** **`leyline-memory` (`leyline-mem`)** (3.3k LOC, zero AWS SDK, only needs generated Blood `leyline-sdk` client + local file/text/MCP logic) — highest user-visible win (~8.4 MiB -> <1 MiB binary, 37.5 s -> ~3 s build).
   - **Defer until AWS SDK / Blood 1.0 maturity:** Heavy AWS-SDK / security-critical services (`cardea`, `pigeon`, `argus`, `yoru`, `leyline`, `zorya`, `seshat`) remain on Rust `crucible-server-runtime-rust` until either thin Blood AWS service clients (DynamoDB/S3/Firehose/SigV4) exist and Blood crypto/TLS + trap isolation mature, or specific services opt into Blood on a case-by-case basis.

---

## 6. Key Risks & Mitigations Summary

| Risk | Severity | Mitigation in This Plan |
|---|---|---|
| **Blood pre-1.0 breaking syntax/stdlib changes** (e.g., `0.0.20` -> `0.0.21`) | High | Pin `toolchain: "0.0.20"` in `workspace.blood` and `package.lock`; route all volatile `std`/`pkg` calls through `runtime/compat`; upgrade Blood intentionally in dedicated PRs. |
| **Unaudited native Blood crypto & TLS** (`std.crypto`, `pkg/tls`, `pkg/http.tls`, `pkg/jwt`) | High (security) | Per Decision #2, use native Blood crypto/TLS directly, **strictly isolated inside `runtime/compat/crypto_*.blood` and `runtime/compat/http_tls.blood`**. Terminate inbound public TLS at ALB/CloudFront/Caddy in prod; run Wycheproof/RFC test vectors in CI; keep swap seam ready for audited Blood 1.0 or AWS-LC FFI. |
| **Missing `RS256` / `ES256` in `pkg/jwt` `0.0.20`** | High (functional) | Implement ~450 LOC JWS verifier in `runtime/compat/crypto_jws_asym.blood` reusing `pkg/tls`'s existing `rsa.blood`, `p256.blood`, `ecdsa.blood`, and `sha2.blood`, tested against real Cognito/OIDC JWKS vectors. |
| **Process-wide `exit 101` crash on handler traps** | High (availability) | Zero unchecked indexing or arithmetic on untrusted input in `wire`/`server`/`auth`/`oauth`/generated code; mandatory `blood test --fuzz` CI gate; `std.SecureMap` for all untrusted maps. |
| **Ownership-checker soundness gaps in Blood `0.0.20`** | Medium | Mandatory CI matrix running `BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1` and `blood test --asan` / `--ubsan` / `--tsan`. |
| **IR or codegen semantic drift from Rust `crucible`** | High (correctness) | Automated 5-layer differential parity harness (`tools/parity`) gating every PR against all 173 `tests/models/*`, `FORMAT = 5` IR JSON snapshots, all 22 golden suites, and cross-language `e2e/weather` HTTP conformance. |
| **IPv4-only dialer in `pkg/http`** | Medium | Document IPv4-only requirement for outbound HTTPS (`client`, `auth` JWKS, `oauth` CIMD); Lambda loopback (`127.0.0.1`) is unaffected. Track upstream Blood IPv6 support. |

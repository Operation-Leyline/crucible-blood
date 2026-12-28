# crucible-blood — Agent Engineering Contract

`crucible-blood` is the full-parity Blood (`0.0.25`) implementation of [Crucible](https://github.com/Operation-Leyline/crucible).
`CLAUDE.md` imports this file (`@AGENTS.md`): edit `AGENTS.md`, never duplicate rules in `CLAUDE.md`.

Read [PLAN.md](./PLAN.md) before making architectural changes, and consult `blood guide` from the pinned toolchain for syntax and `std` signatures.

## 1. Commands & Finish Gates

Ensure `~/.blood/bin` is on `PATH` (pinned toolchain `0.0.25`). Blood now shares fetched packages and keeps workspace stores outside the checkout. For a disposable build, set `BLOOD_CACHE_DIR` to a private directory outside the checkout and remove it afterwards. Give different toolchain releases separate caches. Blood 0.0.24 and later can evict stores still in use by 0.0.23 ([issue 8168](https://github.com/anomalyco/blood/issues/8168)).

While editing, use `blood check`, then `blood test <package>`, and `blood build --dev` when you need the binary. Release builds (`tools/build_cli.sh`, `blood build --release`) are for shipping and the final checks.

```sh
# Inner loop (fast, auto-syncs disk edits)
blood test <package-or-file>

# Finish gate before opening a PR (all must pass with zero warnings/errors)
blood pkg lock
blood check
blood lint compiler/ codegen/ runtime/ apps/ tools/
blood test
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 blood test
tools/build_cli.sh /tmp/crucible

# Differential parity against read-only Rust crucible checkout
python3 tools/parity/run_parity.py --layer 1
```

`tools/parity/reference.py` names the Rust commit this repository is compared with and the checkout of it. Never edit or dirty that checkout, or `/home/orca/projects/crucible/crucible`: both are read-only references.

## 2. Blood `0.0.25` Idioms & Pitfalls

Follow the Blood language guide strictly:
- **Visibility:** explicit `pub` or `priv` on every item and field.
- **Mutability & loops:** `let i: u64 = 0; i += 1` (no `let mut`); `loop (i: u64 = 0) { ... continue(i + 1) }` (no `recur`).
- **Methods & calls:** `s.len()`, `v.len()`, `m.len()`; `f(mut x)` / `f(move x)` explicitly at call sites (dot `mut` is automatic); `needs { ... } fails { ... }` goes **after** `-> ReturnType`.
- **Errors & options:** `.Some(x)`, `.None`, `.Ok(x)`, `.Err(e)`; `try { f()? } catch { E { .. } => v }`, `o ?? fallback`, `let .Some(v) = x else { ... }`.
- **Comments & blocks:** `//` and `///` only (`/* */` is refused); one statement per line; empty block is `{}`; omit trailing `;`.
- **No FFI in core packages:** Never add FFI packages (`pkg/diff`, `pkg/walk`, `pkg/watch`) to `compiler/*`, `codegen/*`, or `runtime/*`. Use `std.sys.Fs.list` and pure Blood algorithms.

### Observed Blood `0.0.25` Compiler & Ownership Quirks (MANDATORY)
1. **Closure returns:** Prefer expression-oriented `if / else` blocks. Blood `0.0.25` also accepts early `return` in `Shared.with_mutex` callbacks.
2. **Capturing closures:** Pass them directly at call sites or use `service` / `layer` dispatch. Only functions and closures without captures, `needs` or `fails` can be stored as `fn(T) -> R`.
3. **Borrowed string slices:** Annotate borrowed slices as `let tail: view str = s[a..b]` when keeping zero-allocation views.
4. **No `str.clear()` in pure functions:** It taints tests as `HostEffectful` (uncacheable); reuse `std.bytes.Bytes` (`b.clear()`) instead.
5. **Never place secrets inside enum payloads:** Blood `match` copies enum payloads. Hold cryptographic secrets in flat non-`Copy` structs or `std.crypto.Secret<T>` (see `runtime/compat_pure/secret.blood`) and wipe via `defer`.
6. **Recursion depth bounds:** Blood does not guarantee tail-call elimination. Recursive parsers, IR walkers, and JSON/schema traversals must enforce an explicit `MAX_DEPTH = 128` cap and use `loop (...) { continue(...) }` for unbounded streams.

## 3. Trap-Safety & Security Rules (HARD GATES)

In Blood `0.0.25`, a runtime trap (`exit 101`) terminates the entire process immediately, bypassing `defer` and dropping all in-flight requests. Therefore, on **all untrusted input** (`.cru` source, JSON bodies, HTTP headers/query/path, JWTs, JWKs, Lambda events, CLI arguments):

1. **Zero unchecked indexing:** NEVER write `v[i]` or `s[a..b]` on untrusted offsets/indices. Always use `v.get_view(i)` / `v.get_cloned(i)`, explicit bounds checks (`i < slice.len`), and `s.is_char_boundary(i)` before slicing strings.
2. **Zero unchecked arithmetic:** NEVER write raw `+`, `-`, `*`, `/` on untrusted numbers (lengths, scales, limits, timestamps, decimal math, JSON numbers). Always use `checked_add`, `checked_sub`, `checked_mul`, `checked_div` (or `std.bigint.BigInt` with explicit size bounds) and map `std.Overflow` / `std.DivByZero` to structured errors.
3. **HashDoS-safe maps:** `std.Map`, `std.Set`, and `std.OrderedMap` are **unseeded**. Any map keyed by untrusted request data (HTTP headers, query params, JSON object maps, caches, idempotency keys) MUST use `std.SecureMap` (via `crucible.compat_pure.secure_map` / `crucible.compat.secure_map`), seeded from `std.sys.Random` at startup and passed explicitly via `SipKey` into pure sub-functions for deterministic tests.
4. **Unaudited crypto/TLS isolation (`/// AUDIT-SURFACE:`):**
   - ONLY `runtime/compat_pure` (for pure `std.crypto` + `pkg/jwt`) and `runtime/compat` (for `pkg/tls` + `pkg/http.tls` + `pkg/http`) may import `std.crypto.*`, `pkg/jwt`, `pkg/tls`, or `pkg/http.tls`.
   - Every crypto/TLS wrapper module MUST carry a `/// AUDIT-SURFACE:` doc header.
   - All other packages (`runtime/wire`, `runtime/server`, `runtime/auth`, `runtime/oauth`, `runtime/client`, `compiler/*`, `codegen/*`) MUST call through `crucible.compat_pure.*` or `crucible.compat.*`.

## 4. Capability Split (`compat_pure` vs `compat`)

Blood `0.0.25` requires a package's declared `caps` to cover every capability declared by its workspace dependencies. To preserve strict `caps: []` (zero host I/O, zero network, 100% deterministic caching) on `compiler/*` and `codegen/*`:
- **`runtime/compat_pure` (`crucible.compat_pure`, `caps: []`):** Pure pre-1.0 shims & pure crypto (`BigDecimal`, `SecureMap` with explicit `SipKey`, `Secret`/`Redacted`, SHA-256/HMAC/ct_eq, ChaCha20-Poly1305/HKDF, HS/EdDSA JWT via `pkg/jwt`).
- **`runtime/compat` (`crucible.compat`, `caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler]`):** Host/TLS-touching shims (`crypto_jws_asym` RS256/384/512 + ES256 over `pkg/tls`, `http_tls` over `pkg/http` + `pkg/http.tls`, random-seeded `SecureMap`).

Never make `compiler/*` or `codegen/*` depend on `crucible.compat` — depend on `crucible.compat_pure` only.

## 5. Package Boundaries & Parallel-Worker Ownership

To enable conflict-free parallel worktrees across agents, every PR owns **only its assigned package(s)**:

| Package | Path | Caps | Owns |
|---|---|---|---|
| `crucible.revision` | `compiler/revision` | `[]` | Version, IR format version (`5`), Git provenance constants |
| `crucible.compat_pure` | `runtime/compat_pure` | `[]` | Pure pre-1.0 shims (`BigDecimal`, `SecureMap` helpers, `Secret`/`Redacted`, SHA-256/HMAC/AEAD/HKDF/HS+EdDSA JWT), `Pattern`, the regular expressions of models as Rust reads them, and `rust_debug`, a string as Rust's `{:?}` quotes it |
| `crucible.compat` | `runtime/compat` | host+net | `/// AUDIT-SURFACE:` RS256/384/512 + ES256 JWS (`pkg/tls`), `http_tls` (`pkg/http` + `pkg/http.tls`), random `SecureMap` |
| `crucible.ir` | `compiler/ir` | `[]` | Canonical IR, `FORMAT = 5` JSON snapshot reader/writer, validation, shared semantic analyses |
| `crucible.lang` | `compiler/lang` | `[]` | Lossless `.cru` lexer, parser with recovery, AST, resolver, lowering to `crucible.ir`, formatter, compatibility guard |
| `crucible.policy` | `compiler/policy` | `[]` | `crucible.toml` API policy & directional compatibility checks (consumes only `crucible.ir`) |
| `crucible.host_support` | `tools/host_support` | `[.Fs]` | Shared host filesystem, path loader and compatibility-policy helpers used by the CLI, language server and release tools |
| `crucible.wire` | `runtime/wire` | `[]` | Shared server/client op descriptors, modelled errors, validation, timestamps, one-pass wire codecs |
| `crucible.server` | `runtime/server` | host+net | Server framework: phased pipeline, context, protocols (JSON/Invoke/MCP), middleware, SSE/WS, HTTP hosting |
| `crucible.lambda` | `runtime/lambda` | host+net | AWS Lambda Runtime API loop + APIGW/ALB/Function URL buffered & streaming adapters |
| `crucible.auth` | `runtime/auth` | host+net | Bearer chain, JWT/JWKS verifier + cache, API-key verifier + cache |
| `crucible.oauth` | `runtime/oauth` | host+net | OAuth 2.1, PKCE, CIMD metadata, server & store |
| `crucible.client` | `runtime/client` | host+net | HTTP/1.1+2 client transport, jittered retries, pagination, streaming |
| `crucible.test` | `runtime/test` | host+net | Test support for services and clients: conformance to the model, test issuer and API keys, authorization matrix, in-process harness, snapshots |
| `crucible.codegen` | `codegen/core` | `[]` | What the CLI and the generators share: target registry, ownership manifest, output plan and drift, `crucible-sdk.toml` |
| `crucible.codegen.common` | `codegen/common` | `[]` | What the generators share: naming, escaping, docs, wire descriptions, samples, JSON Schema, provenance |
| `crucible.codegen.fixtures` | `codegen/fixtures` | `[]` | Test only: the models and helpers that generator tests share. Only `test_deps` names it |
| `crucible.codegen.infra` | `codegen/infra` | `[]` | Provisioning bindings, for `cdk` and `terraform` |
| `crucible.codegen.<target>` | `codegen/<target>` | `[]` | One generator each. Clients: `blood` (and server), `rust` (and server), `ts`, `python`, `go`, `java`, `kotlin`, `csharp`, `swift`, `dart`, `php`, `ruby`, `c`, `cpp`, `r`. Others: `openapi`, `jsonschema`, `docs`, `cli`, `cdk`, `terraform` |
| `crucible.cli` | `apps/cli` | host+net | `crucible` executable (`check`, `compile`, `diff`, `fmt`, `generate`, `freeze`, `capabilities`, `sdk`, `new`, `scaffold`, `export-artifact`, `upgrade-guide`) |
| `crucible.lsp` | `apps/lsp` | host+net | `crucible-lsp` executable: the language server for `.cru` files and `crucible.toml` |
| `crucible.sdk.release` | `tools/sdk_release` | host+net | `crucible sdk`: packs, compares and publishes SDKs to npm, PyPI, Cargo and Git |

`tools/parity` (Python) and `e2e` are not members of the workspace. Host packages differ in their exact `caps`: see each `package.blood`.

### Parallel-Worktree Rules
- **Do not edit `workspace.blood` or `package.lock`** unless your task explicitly adds a new workspace package or external dependency.
- **Do not edit another package's source files** unless explicitly coordinated; extend via defined package boundaries.
- **Crucible core invariants (inherited from Rust Crucible):**
  - Model semantics are settled once in `crucible.ir`; generators never read the AST, only the IR.
  - Generated code is thin (types, static descriptions, `service`/`layer` wiring); behavior belongs in `runtime/*`.
  - Unsupported constructs produce diagnostics, never silent skips.
  - All generated output is deterministic (sort by shape ID or name, never hash order).

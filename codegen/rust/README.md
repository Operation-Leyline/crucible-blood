# `crucible.codegen.rust`: the Rust target

Server bindings for `crucible-server-runtime-rust` and a Cargo SDK for `crucible-client-runtime-rust`,
byte for byte what Rust `crucible-codegen-rust` 0.10.1 writes. `caps: []`.

```blood
let tree = provide { crucible.codegen.rust.Rust } { crucible.codegen.emit(model, opts)? }
let surface = provide { crucible.codegen.rust.RustSurface } { crucible.codegen.SurfaceGenerator.surface(model, opts)? }
```

`opts.side` selects the server bindings (`crucible_service.rs`, configured by `opts.server`) or the
client package (`Cargo.toml`, `src/lib.rs`, `.rustfmt.toml`, `README.md`, `AGENTS.md`). Hosts may also
call:

| Blood | Rust | What |
|---|---|---|
| `generate_server(service, options)` | `generate` | the server bindings' source |
| `generate_client(service, content_sha256)` | `generate_client` | the client's source, without a package |
| `client_surface(service, opts)` | `surface` | the names `crucible.sdks/1` gives |
| `client_guide_document(service, opts)` | `guide_document` | the client guide as data |
| `scaffold(service, options)` | `scaffold` | a stub for each operation |
| `pages_method(service, op)` | `pages_method` | a paginator's method name |

## Modules

| File | Holds |
|---|---|
| `generator.blood` | the layers, the two generated files, capabilities, MCP tools and the Explorer |
| `names.blood`, `types.blood` | spelling names, literals and documentation; Rust types |
| `models.blood`, `builders.blood`, `open.blood`, `debug.blood` | structures, unions, validation, builders, client enums, redacting `Debug` |
| `errors.blood` | exceptions, and the functions that classify and reject |
| `info.blood` | `'static` descriptions of members, operations and errors |
| `operations.blood`, `server_api.blood` | operation traits, registration, the server namespace |
| `client.blood`, `client_api.blood` | client methods, paginators, streams, the SDK namespace |
| `channels.blood`, `client_channels.blood` | WebSocket channels, on each side |
| `permissions.blood`, `client_permissions.blood` | requirements, checks and obligations; the client registry |
| `roles.blood`, `client_roles.blood` | the role catalogue; the client registry |
| `versions.blood`, `conversions.blood`, `version_hooks.blood` | older releases, how values cross between them, `Migration` traits |
| `client_package.blood`, `semver.blood` | the Cargo package and what its options may say |
| `surface.blood`, `snippet.blood`, `guide.blood` | the SDK's public names, call examples, README facts |
| `scaffold.blood` | operation stubs |

## Parity

- `golden_tests.blood` holds the SHA-256 of all 35 files under the Rust crate's `tests/golden`, and of
  the ten sources Rust writes from models its suite edits. Every one is checked by a test.
- `generated_tests.blood` compares 2,258 outputs of 136 packages (`tests/models`, `e2e`, the Leyline
  consumer and others) with what Rust writes: server configurations, both audiences' clients, package
  trees, surfaces, guides, scaffolds, release lines and refusals. `models_tests.blood` and
  `generated_digests_tests.blood` are generated from the Rust reference; do not edit them.
- The other tests port the assertions of the Rust suite. Its tests that compile generated code with
  Cargo are not repeated: the code is the same bytes.

One known difference: Rust refuses a runtime Git repository whose host is malformed punycode
(`http://xn--a/b`), and `std.url` accepts it. `cargo` then fails to fetch it.

A local runtime (`RuntimeDependency.Path`) carries its version, because a generator reads no files:
the host runs `cargo metadata`, which Rust does here. Rust's `generate_with_explorer_model` has no
counterpart: its one caller passes the service itself, which is what `generate_server` describes.

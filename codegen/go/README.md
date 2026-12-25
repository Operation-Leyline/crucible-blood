# Go target (`crucible.codegen.go`)

A Go module for a service: typed models, a context-aware HTTP client, and the standard-library
runtime under it (Rust `crucible-codegen-go`). The package has no capabilities and writes no files:
it returns a `GeneratedTree`.

## Layers

| Layer | Provides | For |
|---|---|---|
| `Go` | `crucible.codegen.Generator` | `crucible generate go` |
| `GoSurface` | `crucible.codegen.SurfaceGenerator` | What the module shows its callers, for `sdks.json` |
| `GoClientForTerraform` | `crucible.codegen.terraform.GoClient` | The client a Terraform provider embeds |

```blood
let module = provide { crucible.codegen.go.Go } { crucible.codegen.emit(model, opts)? }

let provider = provide { crucible.codegen.go.GoClientForTerraform, crucible.codegen.terraform.Terraform } {
    crucible.codegen.emit(model, opts)?
}
```

`client_module`, `embedded_client` and `go_surface` do the same for a caller that has an `Options`
and a service it already projected to an audience.

## What a module has

`go.mod`, `models.go`, `client.go`, the runtime (`runtime.go`, `stream.go`, `auth.go`, `policy.go`,
`telemetry.go`), `crucible.json`, `README.md` and `AGENTS.md`. A service with permissions also gets
`permissions/permissions.go`, and one with roles `roles/roles.go`. An embedded client has neither
sub-package and no guides, and a permission Go could not spell does not stop it.

## Files

| File | Holds |
|---|---|
| `go.blood` | The layers, `Options`, and the files of a module |
| `checks.blood` | Options Go refuses, and names that collide |
| `types.blood`, `comments.blood` | Go types, accessor names and doc comments |
| `models.blood`, `client.blood` | `models.go` and `client.go` |
| `permissions.blood`, `roles.blood` | The two registries |
| `values.blood`, `snippet.blood` | Example values as Go literals, and the programs that use them |
| `surface.blood` | The surface, and the facts README and AGENTS.md take |
| `runtime_*.blood` | The bundled runtime, byte for byte Rust's |

## Tests

`golden_files_tests.blood` is generated from Rust Crucible 0.10.1 (commit e8ed8037);
`golden_models_tests.blood` is from commit 1dcf4064 and is unchanged at e8ed8037. The tests compare,
by SHA-256:

- every golden in `crates/crucible-codegen-go/tests/golden`;
- each runtime file;
- whole modules, embedded clients and surfaces for 33 models, with plain and with full options;
- every file of the inventory model's Terraform provider, its client included.

## Differences from Rust Crucible 0.10.1

- A shape the model names but does not declare, and a page token whose path names no member, are
  diagnostics. Rust panics. Lowering produces neither.
- An example's document nested more than 128 deep is written as its JSON text from there on.
- A snippet imports the module by name also where its package is imported under another one and the
  module path ends in that name (package `time` at `example.com/timesdk`). Rust leaves the name out,
  and Go then binds `time`.
- A package named `events` is imported as `eventssdk` where the service streams, since a streaming
  snippet declares `events`, and an error named `Events` takes another variable. Rust's snippet does
  not compile.

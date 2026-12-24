# Terraform target (`crucible.codegen.terraform`)

A Terraform/OpenTofu provider for resources that opt in with a `terraform` binding (Rust
`crucible-codegen-terraform`). The provider is the generated Go client with a plugin over it, so
it speaks the wire protocol through the client's own runtime.

## The Go client

The client comes from the `GoClient` service, which the `Terraform` layer needs. `codegen/go` implements
it:

```blood
let tree = provide { crucible.codegen.go.GoClientForTerraform, crucible.codegen.terraform.Terraform } {
    crucible.codegen.emit(model, opts)?
}
```

`GoClientForTerraform` returns the files Rust's `crucible_codegen_go::emit_without_permissions` does, and
refuses an invalid module path. `crucible.codegen.go` depends on this package, not the reverse, so the
host names both layers. Without a `GoClient` the compiler refuses the wiring, so there is no way to
publish a provider without its client.

## Files

| File | Holds |
|---|---|
| `terraform.blood` | `GoClient`, the `Terraform` layer, `go.mod` and `main.go` |
| `binding.blood` | The opt-in policy and the properties a provider can manage |
| `lifecycle.blood` | Create, read, update and delete, and the checks that they agree |
| `descriptor.blood` | What the plugin reads about each resource |
| `channels_module.blood` | The Terraform module for the model's WebSocket channels |
| `provider_runtime.blood` | `internal/provider/terraform.go`, byte for byte Rust's |

The tests compare `go.mod`, `main.go` and `internal/provider/terraform.go` with Rust's golden tree,
which leaves the client's own files out.

## Differences from Rust Crucible 0.10.1

- A lifecycle operation the service does not have is a diagnostic. Rust leaves the stage out.
- An input nested more than 128 deep along a mapped path is a diagnostic.
- A required input member the bindings leave out is a diagnostic also where a structure is met again
  inside itself. Rust checks only its first level, so the provider would send an invalid request.

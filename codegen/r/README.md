# `crucible.codegen.r`: the R target

An installable R client package for one service, byte for byte what Rust `crucible-codegen-r` 0.10.1
writes. `caps: []`, no FFI.

```blood
let tree = provide { crucible.codegen.r.R } { crucible.codegen.emit(model, opts)? }
let surface = provide {
    crucible.codegen.r.R
    crucible.codegen.r.RSurface
} { crucible.codegen.describe_surface(model, opts)? }
```

`opts.package_name` is required: at least two letters, digits or dots, starting with a letter and
not ending with a dot. The version has at least two numeric components.

## The package

| Path | Holds |
|---|---|
| `R/model-<Name>.R`, `man/<Name>.Rd` | a constructor and its help page per structure, union and enum |
| `R/client.R`, `man/client.Rd`, `man/operations.Rd` | the client, a method per operation and its page function |
| `R/permissions.R`, `R/roles.R` and their help pages | the authorization catalogue, where the service has one |
| `R/{debug,json,types,codec,runtime}.R`, `src/clock.c` | the runtime |
| `R/stream.R`, `src/stream.c`, `src/Makevars` | response streams, only for a service that has them |
| `R/zzz-schema.R` | what the codec reads, parsed when the package loads |
| `DESCRIPTION`, `NAMESPACE`, `LICENSE`, `README.md`, `inst/` | the package's metadata, guides and record |

## Modules

| File | Holds |
|---|---|
| `r.blood`, `checks.blood` | the layers and capabilities; everything that is refused |
| `names.blood`, `links.blood`, `markdown.blood` | names, classes and literals; doc links and roxygen; CommonMark as Rd |
| `models.blood`, `client.blood`, `permissions.blood`, `roles.blood` | the files written from the model |
| `package_files.blood` | `DESCRIPTION`, `NAMESPACE`, the record and the package's own help pages |
| `surface.blood`, `snippet.blood`, `snippet_value.blood`, `guide.blood` | the SDK's public names, call examples, the README's facts |
| `runtime.blood` | the runtime, specialized for streams and for error documentation |
| `runtime_*.blood` | the runtime's sources, unchanged from the Rust crate |

Nothing is renamed: a constructor that would hide a function the package calls, a name exported
twice, and a string with a NUL, which R cannot hold, are diagnostics. So are channels and retryable
error reasons, which the client does not support.

## Parity

- `golden_tests.blood` compares every file under the Rust crate's `tests/golden`, and the SHA-256 of
  the package and surface of 77 models under three option sets (external, internal, Git release).
- `golden_*_tests.blood` with fixtures are generated from the Rust reference; do not edit them.

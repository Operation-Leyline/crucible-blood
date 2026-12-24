# `crucible.codegen.cli`: the service CLI target

A standalone Cargo package whose executable calls a service, byte for byte what Rust
`crucible-codegen-cli` 0.10.1 writes. `caps: []`.

```blood
let opts = crucible.codegen.GenerateOptions { bin_name: .Some("weather"), endpoint: .Some("https://weather.example") }
let tree = provide { crucible.codegen.cli.Cli } { crucible.codegen.emit(model, opts)? }
```

| Generated file | Holds |
|---|---|
| `Cargo.toml`, `.rustfmt.toml` | the package, and its two runtimes |
| `schema.json` | every command, flag and shape, which `crucible-cli-runtime` parses arguments with |
| `src/client.rs` | the Rust target's client |
| `src/mcp.rs` | the MCP tools `<bin> mcp` serves |
| `src/lib.rs`, `src/main.rs` | the dispatch from a command, or a tool call, to a client method |

Profiles, completions, output formats and exit codes are the runtime's: nothing of them is generated.

## Modules

| File | Holds |
|---|---|
| `cli.blood` | the `Cli` layer and the package's files |
| `capabilities.blood` | what a model may use |
| `cargo.blood` | `Cargo.toml`, and the names, versions and paths Cargo takes |
| `descriptor.blood` | `schema.json`, and commands or flags that collide |
| `library.blood` | `src/lib.rs` and `src/main.rs` |
| `names.blood` | method and client names |

## Options

| Option | Rust | Default |
|---|---|---|
| `bin_name` | `bin_name` | required |
| `package_version` | `package_version` | `0.0.0` |
| `endpoint` | `endpoint` | none: the caller gives one |
| `runtime` | `runtime_path` | the published runtimes at exactly this version |

`RuntimeDependency.Path` names the root of a Crucible checkout, absolute or relative to the package; its
`version` is not used. `Auto` and `Registry` are Rust's `None`. `Git`, which Rust's options cannot say, is
refused.

A host resolves a checkout's path and looks for its runtimes, as Rust's `crucible generate cli` does.

## Capabilities

The target supports the original subset only: no streams, channels, clearable members, big numbers,
integer enums or raw structured payloads. `crucible.codegen.emit` refuses the rest, after it removes the
operations a third party signs, because what only those use is not a reason to refuse. Rust's `crucible
generate cli` checks the same; its library entry point does not check, and there a big number panics.

## Parity

- `cli_tests.blood` ports every test of the Rust suite, the golden tree among them.
- `generated_tests.blood` compares 321 outputs with what Rust writes: all 107 packages of `tests/models`
  that compile, each under three option sets, 218 trees and 103 refusals. `models_tests.blood`,
  `generated_digests_tests.blood` and `golden_files_tests.blood` are generated from the Rust reference; do
  not edit them.
- `unit_tests.blood` covers names, versions and paths.

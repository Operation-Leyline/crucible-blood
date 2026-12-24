# Code generation: contract for `codegen/<target>` packages

`crucible.codegen.common` holds what every generator shares: names, keywords, literals, comments,
wire descriptions, samples, snippets, guides, banners, provenance. `crucible.codegen` (this
package) holds the target registry, the generation pipeline, file trees, output planning and the
`crucible-sdk.toml` tooling. Both are `caps: []`, and so is every target package: a generator turns
a model into files in memory, and the CLI reads and writes the disk.

## Adding a target

`workspace.blood` already covers `codegen/*`, and the registry already describes all 22 targets, so
a target is one new directory:

```blood
Package {
    name: "crucible.codegen.ts"
    version: "0.10.1"
    caps: []
    deps: [
        Dep { name: "crucible.ir" }
        Dep { name: "crucible.codegen.common" }
        Dep { name: "crucible.codegen" }
    ]
}
```

```blood
namespace crucible.codegen.ts

pub layer crucible.codegen.ts.Ts: crucible.codegen.Generator {
    fn kind() -> crucible.codegen.TargetKind { .Ts }
    fn capabilities(side: crucible.codegen.TargetSide) -> crucible.ir.Capabilities { ... }
    fn generate(model: crucible.ir.Service, opts: crucible.codegen.GenerateOptions) -> crucible.codegen.GeneratedTree
        fails { crucible.codegen.CodegenError } { ... }
}
```

A language target also implements `crucible.codegen.SurfaceGenerator` (`surface(model, opts) ->
crucible.codegen.common.Surface`), which `sdks.json` and the package guides are written from.

Callers never run `generate` themselves:

```blood
let tree = provide { crucible.codegen.ts.Ts } { crucible.codegen.emit(model, opts)? }
```

`emit` first checks `opts` against the registry, projects the model to the audience, drops
operations a third party calls (clients and the service CLI) and refuses constructs `capabilities`
leaves out, each at its shape and all at once: those lowering recorded, and channels, retry reasons,
error documentation, a renamed version header and required versions, which the model itself shows.
Afterwards it adds `crucible.json` and `crucible-model.json` where the target is stamped. So a
generator must not project, check options or capabilities, or write those files.

Rules for `generate`:

- Report every problem as a diagnostic at its shape: collect `crucible.ir.Diagnostics` and fail with
  `CodegenError.Refused`, or `CodegenError.at(shape, message)` for one. Never skip silently.
- Build the tree with `GeneratedTree.add(path, contents)`. It sorts, and refuses unsafe, reserved,
  duplicate and case-colliding paths.
- Take versions from `opts.version_for(kind)` and names from `crucible.codegen.package_name`.

## Publishing a tree

```blood
let paths = crucible.codegen.probe_paths(tree, manifest_text)?     // what the host looks at
let plan = crucible.codegen.plan_output(tree, snapshot)?           // every refusal happens here
plan.drift.is_clean()                                              // `--check`
plan.drift.summary()                                               // one line per file, and a total
```

The host carries out `plan.steps` in order. `.crucible` lists the files generation owns, so stale
ones are deleted and handwritten ones are never touched.

## Rust names

| Rust | Blood |
|---|---|
| `Vec<File>` | `GeneratedTree` |
| `output::write` | `probe_paths`, `plan_output` |
| `Generator`, `Client`, `Server`, their options | `Generator` layers, `TargetKind`, `GenerateOptions` |
| `Client::emit`, `Client::surface` | `emit`, `describe_surface` |
| `sdk::load`, `sdk::resolve_with` | `parse_sdk_file`, `SdkFile.resolve_endpoints` |
| `Sdk::client` | `Sdk.request` |
| `sdk::source`, `docs_source` | `source_record` |
| `sdks::document`, `sdks::file` | `sdks_document`, `sdks_file` |
| `provenance::*` | `release_changes.blood`, `crucible.codegen.common.package_records` |

## Differences from Rust Crucible 0.10.1

- Blood is a client language, after Rust's fourteen. An `[sdk.blood]` table is accepted.
- `crucible generate` names have aliases (`typescript`, `py`, ...). Records always use the name.
- A TOML date in `package_json` becomes its text. Rust writes `{"$__toml_private_datetime": ...}`.
- A raw request whose text body starts with `@` uses curl's `--data-raw`. Rust writes
  `--data-binary`, with which curl would upload the file the text names.
- A TOML syntax error can be worded differently, since each reader has its own parser.

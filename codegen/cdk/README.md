# CDK target (`crucible.codegen.cdk`)

One jsii-compatible construct library for the resources provisioning bindings select (Rust
`crucible-codegen-cdk`).

```blood
let tree = provide { crucible.codegen.cdk.Cdk } { crucible.codegen.emit(model, opts)? }
```

`opts.bindings` is the bindings file (see `codegen/infra`) and `opts.config` the package metadata:
`package_name`, `package_version`, `author`, `repository_url`, `license` and the jsii `targets`.

| File | Holds |
|---|---|
| `cdk.blood` | The `Cdk` layer, `package.json` and the README |
| `options.blood` | The metadata, its reader and its checks |
| `constructs.blood` | `src/index.ts`: interfaces, properties and constructs |
| `channels.blood` | `src/channels.ts`: one construct for each WebSocket channel |
| `channels_runtime.blood` | The fixed parts of that file, byte for byte Rust's |
| `names.blood` | jsii member names and TypeScript types |
| `schema.blood` | The descriptions values are checked against at synthesis |
| `reach.blood` | The shapes properties reach, and those the CDK cannot carry |
| `validation_runtime.blood` | `src/validation.ts`, byte for byte Rust's |

The tests compare the library for Rust's `tests/models/cdk-model` with its golden tree.

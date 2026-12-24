# `crucible.codegen.blood`

The Blood target: `pub layer Blood: crucible.codegen.Generator` and
`pub layer BloodSurface: crucible.codegen.SurfaceGenerator`. Pure (`caps: []`, no FFI): it reads
only the IR and returns a `GeneratedTree`.

| Side | Files | Runs on |
|---|---|---|
| `.Server` | `crucible_service.blood`, one file the application's package includes | `crucible.server`, `crucible.lambda` |
| `.Client` | a package: `package.blood`, `client.blood`, `README.md`, `AGENTS.md`, `LICENSE` when configured, and the pipeline's `crucible.json` and `crucible-model.json` | `crucible.client` |

Generated code is types, codecs, checks and descriptors. Everything it does at run time is in
`runtime/*`.

**Server.** Each operation is a `service <Name>Op` that the application implements with a layer, a
channel is a `<Name>Channel`, and a migration whose steps the framework cannot take by itself is a
`<release>.Migration`. `layer Dispatcher` joins them for `crucible.server`. Permissions, roles and
each older release have a namespace of their own (`library.permissions`, `library.roles`,
`library.v1`). Maps read from a request are `std.SecureMap`s under a random key.

**Client.** `<Service>Client` has a method for each operation, with `_with_options`, `_response` and
`_pages` variants; streams are `<Name>Stream` and channels `<Name>Client`. Enums, unions,
permissions and roles are open, so a value from a newer service is kept rather than refused. A
program chooses the network by the layers it provides; `http.Call.Loopback` opens no socket.

A model Blood cannot spell (two members with one spelling, a name over 128 characters, a shape
with the name of a generated type) is refused with a diagnostic at the shape.

## Tests

`blood test codegen/blood` compares generated declarations with their expected text. That the
generated code compiles, lints clean and works over a loopback is proven by

```sh
python3 codegen/blood/e2e/verify.py --rust-repo <crucible checkout>         # weather, stream, channel, versions
python3 codegen/blood/e2e/verify.py --rust-repo <crucible checkout> --all   # and every model of tests/models
python3 codegen/blood/e2e/verify.py --rust-repo <crucible checkout> --update-golden   # rewrite golden_files_tests.blood
```

It works in a temporary workspace and only reads the checkout.

# `crucible.codegen.kotlin`: the Kotlin target

Writes a Kotlin Multiplatform client package for one service: model classes with builder blocks, a
coroutine client, JSON codecs, the bundled runtime (transport, retries, authentication, page flows,
server streams, telemetry), and Maven and Gradle builds. Byte for byte what Rust
`crucible-codegen-kotlin` 0.10.1 writes.

```blood
let tree = provide { crucible.codegen.kotlin.Kotlin } { crucible.codegen.emit(model, opts)? }
```

`opts` needs `group_id`, `artifact_id` and `package_name`. `crucible.codegen.kotlin.KotlinSurface`
describes the same package for `sdks.json` and the guides.

| File | Holds |
|---|---|
| `kotlin.blood` | The two layers, the package's list of files, and the wire schema's source |
| `names.blood` | Kotlin types, properties, helper functions, methods and constants |
| `checks.blood` | Every reason the package is refused |
| `models.blood`, `defaults.blood`, `docs.blood` | Model declarations, default values, KDoc |
| `codecs.blood` | `ModelCodecs`: each shape to and from JSON |
| `client.blood`, `permissions.blood`, `roles.blood` | The client class and the authorization catalogue |
| `runtime.blood`, `runtime_source.blood` | The bundled runtime; the second is a copy of the Rust crate's `runtime/`, not to be edited by hand |
| `surface.blood`, `snippet.blood`, `guide.blood` | The surface, call snippets, and README facts |

## Refusals

Channels, errors retryable for some reasons only, services without HTTP/1.1, and GET or HEAD
operations with a body are unsupported. A name Kotlin, the JVM or the generated code keeps for
itself, or two names whose properties would share a JVM accessor, is a diagnostic: names are never
silently changed. A keyword is written in backticks, and a member called like a property of every
exception (`message`, `status`) takes a `Value` suffix.

## Tests

`golden_tests.blood` compares the SHA-256 of every file under the Rust crate's `tests/golden`, and of
whole packages and surfaces for 32 models under three option sets. Models are Crucible sources,
compiled by `crucible.lang` in the test.

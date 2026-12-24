# `crucible.codegen.java`: the Java target

Writes a Java 17 client package for one service: model classes, a synchronous and asynchronous
client, the bundled runtime (transport, retries, authentication, pagination, server streams,
telemetry), and Maven and Gradle builds. Byte for byte what Rust `crucible-codegen-java` 0.10.1
writes.

```blood
let tree = provide { crucible.codegen.java.Java } { crucible.codegen.emit(model, opts)? }
```

`opts` needs `group_id`, `artifact_id` and `package_name`. `crucible.codegen.java.JavaSurface`
describes the same package for `sdks.json` and the guides.

| File | Holds |
|---|---|
| `java.blood` | The two layers, and the package's list of files |
| `names.blood` | Java types, fields, accessors, methods and constants |
| `checks.blood` | Every reason the package is refused |
| `models.blood`, `defaults.blood`, `docs.blood` | Model classes, default values, Javadoc |
| `client.blood`, `permissions.blood`, `roles.blood` | The client class and the authorization catalogue |
| `runtime.blood`, `runtime_source.blood` | The bundled runtime; the second is a copy of the Rust crate's `runtime/`, not to be edited by hand |
| `surface.blood`, `snippet.blood`, `guide.blood` | The surface, call snippets, and README facts |

## Refusals

Channels and errors retryable for some reasons only are unsupported capabilities. A name Java or
the generated code keeps for itself, or two names Java spells alike, is a diagnostic: names are
never silently changed, except that a keyword, or a member called like the package's first segment,
takes a trailing `_`.

Two refusals are not Rust's, since a Java type spells out every collection inside it: collections
nested more than 128 deep, and maps keyed by collections. Only a hand-written snapshot can hold
either.

## Tests

`golden_tests.blood` compares the SHA-256 of every file under the Rust crate's `tests/golden`, and of
whole packages and surfaces for 32 models under three option sets. Models are Crucible sources,
compiled by `crucible.lang` in the test.

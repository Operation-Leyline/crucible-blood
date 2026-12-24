# `crucible.codegen.c`: the C target

A C17 CMake client package for one service, byte for byte what Rust `crucible-codegen-c` 0.10.1
writes. `caps: []`, no FFI.

```blood
let tree = provide { crucible.codegen.c.C } { crucible.codegen.emit(model, opts)? }
let surface = provide {
    crucible.codegen.c.C
    crucible.codegen.c.CSurface
} { crucible.codegen.describe_surface(model, opts)? }
```

`opts.package_name` (the CMake package and include directory) and `opts.prefix` (every public
symbol) are required, and each must be an identifier C leaves to a library. The version has one to
four numeric components.

## The package

| Path | Holds |
|---|---|
| `include/<package>/models.h`, `src/models.c` | a type and its accessors per shape, and the codec's tables |
| `include/<package>/client.h`, `src/client.c` | a function per operation, its result, page iterator or stream |
| `include/<package>/permissions.h`, `roles.h` and their sources | the authorization catalogue, where the service has one |
| `include/<package>/runtime/`, `src/` | the runtime: arena, JSON, codec, libcurl transport, retries, streams |
| `CMakeLists.txt`, `cmake/Config.cmake.in`, `Doxyfile` | the build, `find_package` support, the API reference |
| `crucible.json`, `schema.json`, `README.md`, `AGENTS.md` | what it was generated from, and the guides |

## Modules

| File | Holds |
|---|---|
| `c.blood` | the layers, capabilities, what is refused, the build files |
| `names.blood`, `links.blood` | symbols, types and literals; doc links as Doxygen reads them |
| `models.blood`, `client.blood`, `permissions.blood`, `roles.blood` | the files written from the model |
| `surface.blood`, `guide.blood` | the SDK's public names; the README's facts |
| `snippet.blood`, `snippet_input.blood`, `snippet_reads.blood` | call examples: the program, its input, what it prints |
| `runtime.blood` | the runtime, specialized for the prefix and for error documentation |
| `runtime_*.blood` | the runtime's sources, unchanged from the Rust crate |

C has one namespace and nothing is renamed: two names that would be one symbol are a diagnostic. So
are channels and retryable error reasons, which the client does not support.

## Parity

- `golden_tests.blood` compares every file under the Rust crate's `tests/golden`, and the SHA-256 of
  the package and surface of 77 models under three option sets (external, internal, Git release).
- `golden_*_tests.blood` with fixtures are generated from the Rust reference; do not edit them.

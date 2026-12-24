# Python target (`crucible.codegen.python`)

A PyPI package with a sync and an async client over `httpx` (Rust `crucible-codegen-python`).

```blood
let tree = provide { crucible.codegen.python.Python } {
    crucible.codegen.emit(model, opts)?
}
```

`PythonSurface` is the `SurfaceGenerator` layer: the names, snippets and guide that `sdk describe`
and the documentation print. `module_name` names the importable module and has no default: a
missing one is refused.

## Files

| File | Holds |
|---|---|
| `python.blood` | The layers, the package's file list and `__init__.py` |
| `names.blood` | Python names, and the diagnostics for those that collide or are reserved |
| `models.blood` | `models.py`: dataclasses, enums, unions, errors and the wire schema |
| `client.blood` | `client.py`: the clients' methods and paginators |
| `permissions.blood`, `roles.blood` | `permissions.py` and `roles.py`, for a model that has them |
| `schema.blood`, `docs.blood` | The embedded schema document, and docstrings |
| `manifest.blood` | `pyproject.toml` |
| `runtime.blood` | `runtime.py`, with error documentation only where the model declares it |
| `runtime_source.blood`, `stream_source.blood`, `support_source.blood` | The runtime's modules, byte for byte Rust's `runtime/*.py` |
| `surface.blood`, `snippet.blood`, `guide.blood` | What `PythonSurface` describes |

The generated client's behaviour lives in those runtime modules: transport, retries, pagination,
SSE, authentication and codecs. To change it, change Rust's copy first, then copy it here.

## Limits

A service with channels is refused: the client has no WebSocket connection. `crucible.codegen.emit`
does not see channels among the features a model uses, so `python.blood` checks for them itself.

## Tests

`golden_tests.blood` compares the packages with Rust's checked-in golden files, and with SHA-256
digests of what Rust generates and describes for 89 models. The `golden_*_tests.blood` files beside
it hold that data and are generated. The digests leave out `crucible.json` and
`crucible-model.json`, which the shared layer writes.

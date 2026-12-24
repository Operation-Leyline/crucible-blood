# `crucible.codegen.docs`: the API reference

The `docs` target: mdBook pages, a static explorer, `describe.json`, `changes.json`, `llms.txt` and
upgrade guides, byte for byte what Rust `crucible-codegen-docs` 0.10.1 writes. `caps: []`.

```blood
let tree = provide { crucible.codegen.docs.Docs } { crucible.codegen.emit(model, opts)? }
```

`opts.schemas` says where `describe.json` carries JSON Schemas, and `opts.all_releases` writes every
supported release's reference side by side. Hosts may also call:

| Blood | Rust | What |
|---|---|---|
| `generate_reference(service, schemas)` | `generate_with` | one reference, of a model already projected |
| `generate_releases(service, audience, schemas)` | `generate_releases` | one directory a release, and an index |
| `release_directory(release)` | `release_directory` | the directory a release's reference goes in |
| `upgrade_guide(service, from, to)` | `upgrade_guide` | the `crucible upgrade-guide` Markdown |

## Modules

| File | Holds |
|---|---|
| `docs.blood` | the generator, file name collisions, `changes.json`, `upgrade_guide` |
| `all_releases.blood` | every release at once, and the root index |
| `index_page.blood` | `SUMMARY.md` and `index.md`, its WebSocket channels included |
| `operation_page.blood`, `shape_page.blood` | one page an operation, one a data type |
| `access_pages.blood` | `permissions.md` and `roles.md` |
| `release_pages.blood`, `upgrade.blood` | the changelog and the upgrade guides |
| `llms.blood` | `llms.txt` and `llms-full.txt` |
| `site.blood`, `site_assets.blood` | the explorer, copied from Rust `crucible-explorer-assets` |
| `parts.blood`, `release.blood` | tables, badges, constraints; release names, notices and dates |
| `links.blood` | doc links to pages, rebasing onto the root, dropping links from a guide alone |
| `escape.blood` | one escape for each place model text lands |
| `value.blood` | reading the description's JSON |

Pages are written from the shared description (`crucible.codegen.common.describe_cached`), never
from the AST. Model text goes through `escape.blood`; documentation is the description's sanitized
HTML.

## Parity

`golden_tests.blood` checks every file under the Rust crate's `tests/golden` and 200 more trees of
the same models by SHA-256. `golden_models_tests.blood` and `golden_digests_tests.blood` are
generated from the Rust reference; do not edit them.

Two things look odd and are deliberate:

- `[Operation.member]` links the first operation that carries the member's shape, not always the one
  named. Rust reads the link's id up to `">` and never sees `data-crucible-operation`.
- `samples` spells one number `0.000000000000000000000000000001` in its snapshot. Rust's own
  snapshot writer says `1e-30`, but its goldens come from the `.cru` source, which keeps the digits.

`md` reports no source offsets, so `links.blood` finds a link's place by inserting marks derived from
the text's digest, parsing, and reading which marks came back as destinations.

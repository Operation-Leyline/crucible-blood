# SDK releases (`crucible.sdk.release`)

Release channels for generated SDKs (Rust `crucible-sdk-release`): what the last release was, which
version comes next, and publishing the tested bytes so that a rerun resumes instead of uploading
again. It is the library behind `crucible sdk`.

```blood
provide { std.sys.Host } {
    provide { http.DnsLookup, crucible.sdk.release.HttpTransport.Live, crucible.sdk.release.CommandRunner.System } {
        // `verify` and `publish` read only the release directory.
        let lines = crucible.sdk.release.verify_release(release_dir)?
        let report = crucible.sdk.release.publish_release(release_dir, names, project, .DryRun)?

        // `plan`: read the channel, then choose the version.
        let channel = crucible.sdk.release.Channel.open(config, project)?
        defer channel.wipe()
        let read = channel.read_last()?
        let decision = crucible.sdk.release.choose(crucible.sdk.release.Inputs { sdk: name, read })?
    }
}
```

`publish_release` and `verify_release` return what the command prints; `PublishReport.problem()` is
the command's error. Paths passed to `publish_release` must be absolute.

| File | Holds |
|---|---|
| `channel.blood` | `ChannelConfig`, `Channel` and its operations, `ChannelError` |
| `npm.blood`, `npmrc.blood` | npm registries, and the credential `npm` itself would use |
| `pypi.blood`, `html.blood` | PyPI and Simple API indexes, Twine, Trusted Publishing |
| `cargo.blood` | Sparse indexes, `cargo package` and `cargo publish`, Trusted Publishing |
| `git.blood` | Distribution repositories, tag templates, adoption |
| `publish.blood`, `journal.blood` | One resumable upload, and `publication.json` |
| `release_dir.blood`, `record.blood` | Whole release directories, `plan.json` and `release.json` |
| `version.blood`, `semver.blood` | The version rule, SemVer 2.0.0 and requirements |
| `release.blood`, `provenance.blood`, `legacy.blood` | What a past release says about itself |
| `archive.blood`, `tar.blood`, `zip.blood` | Package trees, bounded archive readers, digests |
| `http.blood`, `command.blood`, `secret.blood` | The two injectable services, and credentials |
| `json.blood` | JSON records read with serde's words |
| `files.blood` | Small file helpers over `std.sys.Fs` |
| `text.blood` | Rust-debug quoting and short text helpers |

## Safety

- Every network call goes through `HttpTransport`, and every tool through `CommandRunner`. Tests
  provide scripted ones, so none uses the network.
- Downloads are HTTPS only, follow at most ten redirects and are bounded. A credential goes only to
  the scheme, host, port and path it was issued for.
- Secrets are `SecretText`: they show as `<redacted>`, are wiped after use, and are removed from
  the output of a tool that failed.
- An archive's offsets, sizes and paths are checked before they are used.

## Differences from Rust Crucible 0.10.1

- A failure to read JSON, or from the operating system, is worded as Blood words it.
- ZIP64 wheels and sparse tar entries are refused. No supported packaging tool writes them at the
  sizes accepted here.
- A Simple API page is read by a small link scanner, not a full HTML5 parser.
- Git's hooks are turned off with `core.hooksPath=/dev/null`, not an empty temporary directory.

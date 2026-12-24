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

A program hosts the service with the layers it runs on. `Cities` is the application's layer with
the handlers of the Weather model, whose operations declare `auth bearer`:

```blood
/// Access tokens of the service's Cognito user pool.
priv fn authenticators(seed: crucible.auth.CacheSeed) -> crucible.auth.AuthenticatorChain fails { crucible.auth.AuthError } {
    let chain = crucible.auth.AuthenticatorChain.new()
    errdefer crucible.auth.AuthenticatorChain.close(move chain)
    let tokens = crucible.auth.IssuerConfig.cognito_access("eu-west-1", "eu-west-1_Weather", ["forecast-web"])
    let jwt = crucible.auth.JwtAuthenticator.new(tokens, seed)?
    chain.add_jwt(move jwt)
    move chain
}

/// JSON over HTTP, and two operations as tools for agents.
priv fn serving() -> crucible.server.AppConfig {
    crucible.server.AppConfig { mcp: .Some(crucible.server.McpConfig { allow_operations: ["GetCity", "ListCities"] }) }
}

pub fn main() fails { crucible.auth.AuthError, crucible.server.HostError, crucible.server.BuildError, crucible.compat_pure.PatternRefused, std.os.Errno } {
    let seed = provide { std.sys.Random.Live } { crucible.auth.CacheSeed.random()? }
    provide {
        http.Client.Host, std.Log.Null, log.Stderr(log.Stderr.Config {}),
        crucible.auth.AuthHost, crucible.auth.ApiKeyStore.Memory, crucible.server.ChannelHub.Memory,
        Cities, weather.Dispatcher, crucible.server.Core, crucible.server.OperationAwareMiddleware.Authenticate(authenticators(seed)?),
        crucible.server.App.With(serving()), crucible.server.HttpHost, crucible.server.LambdaRunner.None,
    } {
        crucible.server.host_from_env()?
    }
}
```

A service whose model declares authentication does not start without `Authenticate` in the same
`provide` as `Core`. This one takes no API keys, so the store for them is the empty in-memory one. A
service without tools takes `App.JsonProtocol` in place of `App.With(..)`.

**MCP.** With the server option `mcp`, the file also has `mcp_tools()`: a description of each
operation of the External audience an agent can call, with what `@mcp` says of it. An operation that
answers with a stream is left out, for a tool returns one result, and so is one a third party signs.

Descriptions alone serve nothing. A host opens the endpoint, `/mcp`, with `AppConfig.mcp`, and the
endpoint has no tools until the host chooses them. `serving` above chooses two:

- `allow_operations` names operations as the model does, even one that `@mcp` renames. Prefer it.
- `allow_annotated: true` adds every operation the model marks with `@mcp`.
- `tools` adds operations with settings of the host's own.
- `allow_all_external: true` adds the whole catalogue, and each operation the model gains later. Set
  it only where that is the intent.
- `deny_operations` wins over all of them.

A tool's operation is authenticated as over HTTP, so `Authenticate` covers its calls too. The scope
that `@mcp` may give a tool is asked of the caller whom the endpoint's own guard admitted: list
`EndpointGuard.Authenticate(.., ["mcp"])` with `Stages` in place of `Core`. Without the guard such a
tool answers 403 to everyone.

**Client.** `<Service>Client` has a method for each operation, with `_with_options`, `_response` and
`_pages` variants; streams are `<Name>Stream` and channels `<Name>Client`. Enums, unions,
permissions and roles are open, so a value from a newer service is kept rather than refused. A
program chooses the network by the layers it provides; `http.Call.Loopback` opens no socket.

The package's name is also its namespace: `HelloService` is `hello_service_sdk`. Blood fetches no
package with a hyphen or an upper-case letter in its name, so `--package-name` refuses one and says
what to write instead.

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

It works in a temporary workspace and only reads the checkout. The hosting program above is checked
and linted with the rest.

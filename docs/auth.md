# Authentication

A model says that callers must show who they are with `auth bearer`. An operation declared `anonymous` needs no credential.

**A service whose model declares `auth` does not start until something checks it**, and names the operations that nothing covers. There are two ways:

- List `OperationAwareMiddleware.Authenticate(chain)` after `Core`, in the same `provide`. Use this one.
- Set `AppConfig { authenticated_upstream: true }` when a gateway in front authenticates every caller. The runtime then reads no credential and refuses nobody, so whoever gets past the gateway is served.

## API keys and tokens of an issuer

This service takes API keys that start with `nk_`, and ID tokens Google issued for one client id. The files go in a workspace like the [quick start](../README.md#quick-start)'s, with the namespace `example.notes` in `model/crucible.toml`.

`model/notes.cru`:

```text
/// Private notes.
service NoteService {
    version "1"
    protocol json
    auth bearer
    operations [WhoAmI, Health]
    errors [ValidationException, InternalServerException, UnknownOperationException]
}

/// Say who the caller is.
readonly operation WhoAmI {
    http GET "/me"

    output {
        subject: string
    }
}

/// Answer without a credential.
readonly anonymous operation Health {
    http GET "/health"
}
```

```sh
crucible generate blood model --out service/crucible_service.blood
```

In `service/package.blood`, set `name` to `notes` and `entry` to `notes.main`, and add this line to `deps`, replacing `REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION` with the commit your `crucible` was built from (the second line of `crucible --version`):

```blood
        Dep { name: "crucible.auth", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/auth" }, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
```

`crucible.auth` is now a direct dependency, so remove its `Grant` from `workspace.blood`.

`service/main.blood`:

```blood
/// The note service: callers present an API key or a signed token.
namespace notes

pub layer Notes: note_service.WhoAmIOp, note_service.HealthOp {
    fn who_am_i(ctx: crucible.server.RequestContext) -> note_service.WhoAmIOutput fails { crucible.server.OpError } {
        let .Some(caller) = ctx.principal() else {
            fail crucible.server.OpError { failure: crucible.server.Failure.internal("the caller was not authenticated") }
        }
        note_service.WhoAmIOutput { subject: caller.id }
    }

    fn health(_ctx: crucible.server.RequestContext) {}
}

/// One API key, known by its SHA-256 digest. A real store reads a table.
pub layer OneKey(known: str): crucible.auth.ApiKeyStore {
    fn lookup(_store: str, digest: str) -> Option<crucible.auth.ApiKeyRecord> fails { crucible.auth.ApiKeyStoreError } {
        if digest != known { return .None }
        .Some(crucible.auth.ApiKeyRecord.new("key-1", "acme", .Active))
    }
}

/// API keys that start with `nk_`, then ID tokens of one issuer for one client.
priv fn credentials(seed: crucible.auth.CacheSeed) -> crucible.auth.AuthenticatorChain fails { crucible.auth.AuthError } {
    let chain = crucible.auth.AuthenticatorChain.new()
    errdefer crucible.auth.AuthenticatorChain.close(move chain)
    let keys = crucible.auth.ApiKeyAuthenticator.new(crucible.auth.ApiKeyPolicy.new("nk_"), seed)?
    chain.add_api_keys(move keys)
    let issuer = crucible.auth.IssuerConfig.new("https://accounts.google.com", "https://www.googleapis.com/oauth2/v3/certs", ["my-client-id"])
    let tokens = crucible.auth.JwtAuthenticator.new(issuer, seed)?
    chain.add_jwt(move tokens)
    move chain
}

pub fn main() fails { crucible.auth.AuthError, crucible.server.HostError, crucible.server.BuildError, std.os.Errno } {
    provide { http.Client.Host, std.Log.Null, log.Stderr(log.Stderr.Config {}), crucible.server.ChannelHub.Memory } {
        let known = std.sys.Env.var("NOTES_KEY_DIGEST") ?? ""
        let chain = credentials(crucible.auth.CacheSeed.random()?)?
        provide {
            crucible.auth.AuthHost, OneKey(known),
            Notes, note_service.Dispatcher,
            crucible.server.Core, crucible.server.OperationAwareMiddleware.Authenticate(move chain),
            crucible.server.App.JsonProtocol, crucible.server.HttpHost, crucible.server.LambdaRunner.None,
        } {
            crucible.server.host_from_env()?
        }
    }
}
```

Try it with a key made up for the occasion:

```sh
blood pkg lock
blood build notes.main -o notes
export NOTES_KEY_DIGEST=$(printf %s nk_0123456789abcdef0123456789abcdef | sha256sum | cut -d' ' -f1)
CRUCIBLE_ADDR=127.0.0.1:8080 ./notes
```

```console
$ curl -s http://127.0.0.1:8080/me
{"__type":"UnauthenticatedException","message":"authentication is required"}
$ curl -s http://127.0.0.1:8080/me -H 'authorization: Bearer nk_0123456789abcdef0123456789abcdef'
{"subject":"key-1"}
```

- **The chain** asks its authenticators in the order they were added. An API key is recognised by its prefix, a token by its issuer.
- **A key store never sees a key**, only its SHA-256 digest. `ApiKeyStore` is a `shareable` service, so a layer for it cannot use `std.sys.Env`: read the environment in `main` and pass the value, as `OneKey` does. A service without API keys lists `crucible.server.NoApiKeys`.
- **Lookups are cached.** A revoked key works until its cache entry ends, by default five minutes: `ApiKeyPolicy.valid_ttl`.
- **Cognito** has presets: `IssuerConfig.cognito(region, pool, clients)` for ID tokens and `IssuerConfig.cognito_access(..)` for access tokens.
- **One chain covers every operation.** Rust's `only` and `except` do not exist here.
- The issuer's key server must offer TLS 1.3. With `http.Client.Host` the client tries IPv4 first, then IPv6.

Authentication says who the caller is. What they may do is up to the service: the caller is `ctx.principal()`, with its scopes, and [permissions](https://github.com/Operation-Leyline/crucible/blob/main/docs/permissions.md) can be declared in the model.

### Testing with tokens

`crucible.test.TestIssuer` signs tokens that the service accepts without a network. With the generated client in `notes-sdk`, added to the members of `workspace.blood`, and the `test_deps` of [Writing a service](services.md#tests) for `note_service_sdk`:

`service/main_tests.blood`:

```blood
namespace notes

priv fn chain(issuer: crucible.test.TestIssuer) -> crucible.auth.AuthenticatorChain fails { crucible.auth.AuthError } {
    let chain = crucible.auth.AuthenticatorChain.new()
    errdefer crucible.auth.AuthenticatorChain.close(move chain)
    let tokens = issuer.authenticator(["my-client-id"])?
    chain.add_jwt(move tokens)
    move chain
}

test "a signed token names its caller" {
    provide { crucible.test.TestClock(crucible.test.TEST_EPOCH), crucible.test.TestRandom(1), std.tasks.PoolTasks } {
        let issuer = crucible.test.TestIssuer.rs256("https://issuer.test")?
        let token = issuer.mint(issuer.claims("ada").audience("my-client-id"))?
        provide {
            crucible.server.PinnedKeysOnly, crucible.server.NoApiKeys, crucible.auth.ApiKeyUsageRecorder.Null, crucible.auth.ExternalAuthenticator.None,
            Notes, note_service.Dispatcher,
            crucible.server.Core, crucible.server.OperationAwareMiddleware.Authenticate(chain(issuer)?),
            crucible.server.App.JsonProtocol, crucible.server.HttpApp, http.Call.Loopback,
            crucible.client.Defaults,
        } {
            let client = note_service_sdk.NoteServiceClient.new(crucible.test.loopback_config())
            let refused: u16 = try { let _ = client.who_am_i()?; 200 } catch {
                crucible.client.ClientError.Unknown { failure } => failure.metadata.status
                other => fail other
            }
            assert refused == 401
            provide { crucible.client.TokenProvider.Fixed(crucible.client.BearerToken.new(token)) } {
                assert client.who_am_i()?.subject == "ada"
            }
        }
    }
}
```

To sign users in yourself, see [OAuth server and MCP clients](oauth.md).

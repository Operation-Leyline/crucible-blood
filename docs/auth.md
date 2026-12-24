# Authentication and OAuth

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

In `service/package.blood`, set `name` to `notes` and `entry` to `notes.main`, and add this line to `deps`:

```blood
        Dep { name: "crucible.auth", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "bc49d4da3156ac794ec9eadce7dd94d8603136d5", path: "runtime/auth" }, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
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
- The issuer's key server must offer TLS 1.3 over IPv4.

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

## Your own OAuth server

`crucible.oauth` is an authorization server for public clients, such as agents, command line tools and apps. It does the authorization code flow with PKCE, access and refresh tokens, revocation, and registration of clients. It has no client secrets and no client-credentials grant. Your service keeps its users, its consent page and its database.

This service lets apps read their owner's albums. The namespace in `model/crucible.toml` is `example.albums`.

`model/albums.cru`:

```text
/// Photo albums, for apps their owners sign in to.
service AlbumService {
    version "1"
    protocol json
    auth bearer
    operations [ListAlbums, Approve]
    errors [ValidationException, InternalServerException, UnknownOperationException]
}

/// List the caller's albums.
readonly operation ListAlbums {
    http GET "/api/albums"

    output {
        owner: string
        scopes: ScopeList
    }
}

/// The user approved the app on the consent page.
anonymous operation Approve {
    http POST "/console/approve" -> 200

    input {
        tx: string
    }

    output {
        redirect_url: string
    }
}

list ScopeList: string
```

```sh
crucible generate blood model --out service/crucible_service.blood
```

`service/package.blood` has the name `albums`, the entry `albums.main`, the `crucible.auth` line above and this one:

```blood
        Dep { name: "crucible.oauth", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "bc49d4da3156ac794ec9eadce7dd94d8603136d5", path: "runtime/oauth" }, caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }
```

In `workspace.blood`, remove the `Grant` of `crucible.auth` and add this one:

```blood
        Grant { via: ["crucible.oauth", "crucible.lambda"], caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }
```

`service/main.blood`:

```blood
/// An API whose users sign in through its own OAuth server.
namespace albums

priv const ISSUER: str = "https://albums.example.com"
priv const API: str = "https://albums.example.com/api"
priv const READ: str = "albums:read"

priv fn oauth() -> crucible.oauth.OAuthCore fails { crucible.oauth.OAuthSetupError } {
    let config = crucible.oauth.OAuthConfig.new(ISSUER, "https://albums.example.com/console/consent")?
    config.resources = [API]
    config.scopes = [READ]
    crucible.oauth.OAuthCore.new(config)
}

pub layer Albums(core: crucible.oauth.OAuthCore): album_service.ListAlbumsOp, album_service.ApproveOp needs { crucible.oauth.OAuthStore, std.sys.Clock, std.sys.Random } {
    fn list_albums(ctx: crucible.server.RequestContext) -> album_service.ListAlbumsOutput fails { crucible.server.OpError } {
        let .Some(caller) = ctx.principal() else {
            fail crucible.server.OpError { failure: crucible.server.Failure.internal("the caller was not authenticated") }
        }
        album_service.ListAlbumsOutput { owner: caller.id, scopes: caller.scopes.clone() }
    }

    /// Called by the consent page. Take the subject from the session of the user who is signed in
    /// to it: "ada" stands for that user here.
    fn approve(_ctx: crucible.server.RequestContext, input: album_service.ApproveInput) -> album_service.ApproveOutput fails { crucible.server.OpError } {
        let redirect = try {
            let asked = core.inspect_transaction(input.tx)?
            core.approve_transaction(input.tx, crucible.oauth.Approval { subject: "ada", approved_scopes: asked.scopes.clone() })?.redirect_url
        } catch {
            _ => fail crucible.server.OpError { failure: crucible.server.Failure.internal("the approval failed") }
        }
        album_service.ApproveOutput { redirect_url: redirect }
    }
}

/// Asked on every request: refuse here when the account has been disabled since.
pub layer AnyGrant: crucible.oauth.GrantAuthorizer {
    fn check_grant(grant: crucible.oauth.GrantRecord, access: crucible.oauth.AccessTokenRecord, _h: crucible.wire.Headers) -> crucible.oauth.GrantCheck {
        .Allow { principal: crucible.auth.Principal.new(grant.subject, ISSUER, .Access).with_scopes(access.scopes) }
    }
}

priv fn issued_tokens() -> crucible.auth.AuthenticatorChain {
    let chain = crucible.auth.AuthenticatorChain.new()
    chain.add_external(API, [.Bearer])
    move chain
}

pub fn main() fails { crucible.oauth.OAuthSetupError, crucible.server.HostError, crucible.server.BuildError, std.sys.IoError, std.os.Errno } {
    let core = oauth()?
    let server = crucible.oauth.OAuthServer.new(core, crucible.oauth.OAuthServerOptions { dcr: true })?
    let resource = crucible.oauth.ProtectedResourceMetadata.new(API, "/api", [ISSUER], [READ], [])?
    provide {
        std.sys.Host, std.tasks.PoolTasks, std.Log.Null, log.Stderr(log.Stderr.Config {}), crucible.server.ChannelHub.Memory,
        crucible.oauth.MemoryOAuthStore, crucible.oauth.CimdSource.None, crucible.oauth.DcrRateLimiter.Unlimited,
        AnyGrant, crucible.oauth.OAuthTokenAuthenticator,
        crucible.server.NoApiKeys, crucible.server.PinnedKeysOnly, crucible.auth.ApiKeyUsageRecorder.Null,
        Albums(core), album_service.Dispatcher,
        crucible.server.Core, crucible.server.OperationAwareMiddleware.Authenticate(issued_tokens()),
        crucible.oauth.OAuthEndpoints(move server), crucible.oauth.ProtectedResources([move resource]),
        crucible.server.App.JsonProtocol, crucible.server.HttpHost, crucible.server.LambdaRunner.None,
    } {
        crucible.server.host_from_env()?
    }
}
```

Start it, then sign in as an app would. The script needs `curl`, `jq` and `openssl`.

```sh
blood pkg lock
blood build albums.main -o albums
CRUCIBLE_ADDR=127.0.0.1:8080 ./albums
```

`sign-in.sh`:

```sh
base=http://127.0.0.1:8080
verifier=$(openssl rand -hex 32)
challenge=$(printf %s "$verifier" | openssl dgst -sha256 -binary | basenc --base64url | tr -d '=')
callback=http://127.0.0.1:9999/callback

# Refused, and told where to sign in.
curl -si $base/api/albums | grep -iE '^HTTP|www-auth'
# The app registers itself, and sends the browser to be asked for consent.
client=$(curl -s $base/oauth/register -H 'content-type: application/json' -d "{\"redirect_uris\":[\"$callback\"]}" | jq -r .client_id)
consent=$(curl -s -o /dev/null -w '%{redirect_url}' -G $base/oauth/authorize -d response_type=code -d client_id=$client \
  --data-urlencode redirect_uri=$callback -d code_challenge=$challenge -d code_challenge_method=S256 \
  --data-urlencode resource=https://albums.example.com/api -d scope=albums:read -d state=s1)
# The consent page: the user said yes.
back=$(curl -s $base/console/approve -H 'content-type: application/json' -d "{\"tx\":\"${consent#*tx=}\"}" | jq -r .redirect_url)
# The app trades the code for a token.
code=$(echo "$back" | sed 's/.*[?&]code=\([^&]*\).*/\1/')
token=$(curl -s $base/oauth/token -d grant_type=authorization_code -d client_id=$client -d code=$code \
  --data-urlencode redirect_uri=$callback -d code_verifier=$verifier | jq -r .access_token)
curl -s $base/api/albums -H "authorization: Bearer $token"
```

```console
$ bash sign-in.sh
HTTP/1.1 401 Unauthorized
www-authenticate: Bearer resource_metadata="https://albums.example.com/.well-known/oauth-protected-resource/api", scope="albums:read"
{"owner":"ada","scopes":["albums:read"]}
```

Before you use this for real:

- **Protect the consent page.** `Approve` is open to anyone here. Only the user's own signed-in session may approve, and the page must show which app asks for what: `core.inspect_transaction(tx)` says both.
- **Store in a database.** `MemoryOAuthStore` is for tests: tokens are gone after a restart, and processes do not share them. Implement `crucible.oauth.OAuthStore`.
- **Limit registrations at your proxy or gateway.** The HTTP host does not know the caller's address, so `DcrRateLimiter` counts all callers as one there.
- **Publish it at the address it names.** `ISSUER` and `API` must be the public HTTPS URLs.

For an MCP endpoint, see [Serving MCP](https://github.com/Operation-Leyline/crucible/blob/main/docs/mcp.md#authentication-and-endpoint-admission) and `EndpointGuard.Authenticate` in [`authentication.blood`](../runtime/server/authentication.blood).

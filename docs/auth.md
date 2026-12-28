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

`service/package.blood` has the name `albums`, the entry `albums.main`, the `crucible.auth` line above and this one, with the same commit from `crucible --version` in place of the placeholder:

```blood
        Dep { name: "crucible.oauth", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/oauth" }, caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }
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

- **Protect the consent page.** `Approve` is open to anyone here. Only the user's own signed-in session may approve, and the page must show which app asks for what, and where its answer goes: `core.inspect_transaction(tx)` says all three.
- **Store in a database.** `MemoryOAuthStore` is for tests: tokens are gone after a restart, and processes do not share them. Implement `crucible.oauth.OAuthStore`.
- **Limit registrations at your proxy or gateway.** The HTTP host does not know the caller's address, so `DcrRateLimiter` counts all callers as one there.
- **Publish it at the address it names.** `ISSUER` and `API` must be the public HTTPS URLs.

### MCP clients

Agents such as Claude, ChatGPT, VS Code and Cursor sign in to an MCP endpoint by themselves: they read which server issues its tokens, register there and open the browser. These changes to `service/main.blood` give the service above such an endpoint, with one tool.

The endpoint is now the one resource that tokens are for, and Cursor's callback is allowed. A scope of an MCP endpoint has the form `identifier/scope`:

```blood
priv const API: str = "https://albums.example.com/mcp"
priv const READ: str = "albums/read"
priv const CURSOR: str = "cursor://anysphere.cursor-mcp/oauth/callback"

priv fn oauth() -> crucible.oauth.OAuthCore fails { crucible.oauth.OAuthSetupError, crucible.oauth.OAuthError } {
    let config = crucible.oauth.OAuthConfig.new(ISSUER, "https://albums.example.com/console/consent")?
    config.resources = [API]
    config.scopes = [READ]
    config.native_callbacks = crucible.oauth.NativeCallbacks.allowlist([CURSOR])?
    crucible.oauth.OAuthCore.new(config)
}
```

A tool of your own, and the endpoint's configuration:

```blood
/// Says who signed in.
pub layer Who: crucible.server.CustomTools {
    fn tools() -> Vec<crucible.server.CustomTool> {
        [crucible.server.CustomTool { name: "who", description: "Say whose albums these are", input_schema: "{\"type\":\"object\"}" }]
    }

    fn call(_name: str, ctx: crucible.server.RequestContext, _arguments: std.json.Value) -> std.json.Value fails { crucible.server.ToolCallError } {
        crucible.wire.object_from(["owner"], [crucible.wire.json_str(ctx.caller() ?? "nobody")])
    }
}

priv fn serving(tokens: crucible.auth.OpaqueMcpAuthenticator) -> crucible.server.AppConfig {
    let mcp = crucible.server.McpConfig {
        authorization: .Some(crucible.server.McpAuthorization.of_opaque(tokens)),
        root_resource_metadata: true,
    }
    crucible.server.AppConfig { mcp: .Some(mcp) }
}
```

`main` lists the endpoint's guard and the tool in place of `Core`, and `App.With` in place of `App.JsonProtocol`. The endpoint publishes its own metadata, so `ProtectedResources` is gone:

```blood
pub fn main() fails { crucible.oauth.OAuthSetupError, crucible.oauth.OAuthError, crucible.auth.AuthError, crucible.server.HostError, crucible.server.BuildError, std.sys.IoError, std.os.Errno } {
    let core = oauth()?
    let server = crucible.oauth.OAuthServer.new(core, crucible.oauth.OAuthServerOptions { dcr: true })?
    let tokens = crucible.auth.OpaqueMcpAuthenticator.new(API, [ISSUER], [READ])?
    let app = serving(tokens)
    provide {
        std.sys.Host, std.tasks.PoolTasks, std.Log.Null, log.Stderr(log.Stderr.Config {}), crucible.server.ChannelHub.Memory,
        crucible.oauth.MemoryOAuthStore, crucible.oauth.CimdSource.None, crucible.oauth.DcrRateLimiter.Unlimited,
        AnyGrant, crucible.oauth.OAuthTokenAuthenticator, crucible.oauth.OAuthBearerTokens,
        crucible.server.NoApiKeys, crucible.server.PinnedKeysOnly, crucible.auth.ApiKeyUsageRecorder.Null,
        Albums(core), album_service.Dispatcher,
        crucible.server.ExceptionTranslator.None, crucible.server.VersionResolver.None,
        crucible.server.EndpointGuard.OpaqueTokens(move tokens), crucible.server.ToolAccessPolicy.None, Who, crucible.server.ToolStages,
        crucible.server.OperationAwareMiddleware.Authenticate(issued_tokens()), crucible.oauth.OAuthEndpoints(move server),
        crucible.server.App.With(app), crucible.server.HttpHost, crucible.server.LambdaRunner.None,
    } {
        crucible.server.host_from_env()?
    }
}
```

Build and start it as before, then connect as Cursor would.

`mcp-sign-in.sh`:

```sh
base=http://127.0.0.1:8080
verifier=$(openssl rand -hex 32)
challenge=$(printf %s "$verifier" | openssl dgst -sha256 -binary | basenc --base64url | tr -d '=')
callback=cursor://anysphere.cursor-mcp/oauth/callback

# Where to sign in, at the root of the host. A browser asks first.
curl -s $base/.well-known/oauth-protected-resource | jq -c .
curl -s -o /dev/null -w '%{http_code}\n' -X OPTIONS $base/.well-known/oauth-protected-resource -H 'origin: https://client.example' \
  -H 'access-control-request-method: GET' -H 'access-control-request-headers: mcp-protocol-version'
# Another address of the same scheme is refused.
curl -s $base/oauth/register -H 'content-type: application/json' -d '{"redirect_uris":["cursor://evil/callback"]}' | jq -r .error
# What Cursor sends.
client=$(curl -s $base/oauth/register -H 'content-type: application/json' \
  -d "{\"redirect_uris\":[\"$callback\"],\"grant_types\":[\"authorization_code\",\"refresh_token\"]}" | jq -r .client_id)
consent=$(curl -s -o /dev/null -w '%{redirect_url}' -G $base/oauth/authorize -d response_type=code -d client_id=$client \
  --data-urlencode redirect_uri=$callback -d code_challenge=$challenge -d code_challenge_method=S256 \
  --data-urlencode resource=https://albums.example.com/mcp -d scope=albums/read -d state=s1)
back=$(curl -s $base/console/approve -H 'content-type: application/json' -d "{\"tx\":\"${consent#*tx=}\"}" | jq -r .redirect_url)
code=$(echo "$back" | sed 's/.*[?&]code=\([^&]*\).*/\1/')
tokens=$(curl -s $base/oauth/token -d grant_type=authorization_code -d client_id=$client -d code=$code \
  --data-urlencode redirect_uri=$callback -d code_verifier=$verifier)
echo "$tokens" | jq -c keys
curl -s $base/mcp -H "authorization: Bearer $(echo "$tokens" | jq -r .access_token)" -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"who","arguments":{}}}' | jq -c .result.structuredContent
```

```console
$ bash mcp-sign-in.sh
{"authorization_servers":["https://albums.example.com"],"bearer_methods_supported":["header"],"resource":"https://albums.example.com/mcp","scopes_supported":["albums/read"]}
204
invalid_redirect_uri
["access_token","expires_in","refresh_token","scope","token_type"]
{"owner":"ada"}
```

#### The metadata document at the root

The endpoint's metadata is at `/.well-known/oauth-protected-resource/mcp`, which a 401 names in its `www-authenticate` header. Clients that did not get that header [look at the root last](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/authorization-server-discovery#protected-resource-metadata-discovery-requirements), at `/.well-known/oauth-protected-resource`. `root_resource_metadata: true` serves the same document there too. It is off by default, because [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html#section-3.1) gives that address to a resource at the root of the host. Turn it on only when the MCP endpoint is the one protected resource there.

Pages of any origin may read these documents and the authorization server's. They hold no secrets, and answer a browser's `OPTIONS` with 204, allowing `GET`, `HEAD` and the `MCP-Protocol-Version` header. `McpConfig.cors` and `allowed_origins` still decide who may call the endpoint itself.

#### What a client can ask for

The server supports the grants `authorization_code` and `refresh_token`, the response type `code`, and clients without a secret. It accepts a client whose metadata includes those, and ignores the rest. The answer to a registration states what was registered.

| Metadata | What happens |
|---|---|
| `grant_types` | Must include `authorization_code` when present. Other grants are ignored. Absent means `authorization_code` alone. |
| `refresh_token` in `grant_types` | Without it the client gets no refresh token: its user signs in again when the access token ends, after `OAuthConfig.access_ttl` (five minutes). |
| `response_types` | Must include `code` when present. |
| `token_endpoint_auth_method` | Absent or `none`. Another method, such as `private_key_jwt`, is accepted only when `token_endpoint_auth_methods_supported` includes `none`. A shared secret (`client_secret_basic`, `client_secret_post`) is always refused. |
| `token_endpoint_auth_methods_supported` | Must include `none` when present. |
| `redirect_uris` | Up to ten. One that is not allowed refuses the whole registration. |

Your store must keep `refresh_allowed` of a client, a consent and a code. In records from before it existed, read it as `true`: those clients keep their refresh tokens.

#### Callbacks of native apps

A callback is an HTTPS address, or an HTTP one on `localhost`, `127.0.0.1` or `[::1]` at any port. Some desktop apps have an address of their own scheme instead, which the operating system opens. `native_callbacks` lists the ones you allow, and is empty by default.

- **An entry is one full address**, never a scheme or a host. Any app can claim a scheme, and these apps use one fixed callback.
- **`allowlist` fails** on `http`, `https`, `javascript`, `data`, `file` and other schemes that a browser handles itself, and on fragments, user information, control characters and backslashes.
- **Removing an entry ends its sign-ins at once**: open decisions, codes not yet exchanged, and clients that registered it before. Access already granted lasts until it expires or you revoke it. A client metadata document refused before you added an entry can stay refused for a minute.
- **Configure the console and the OAuth endpoints alike**, when they are separate programs.

The operating system does not check which app gets the code. PKCE stops an app that intercepted a code from using it, but that app can also start a sign-in of its own. Only the person on the consent page can stop that one, so the page must do this:

- **Ask every time.** Never approve because the person approved the same client before.
- **Show `redirect_uri` in full**, from `core.inspect_transaction(tx)`, with the client's id and what it asks for. Say that the address opens an app on this device. In a browser, `new URL(callback).origin` is the text `null` for these addresses, so do not show or compare the origin.
- **Escape what you show**: the client chose its name and address. Take the final link or redirect only from the `redirect_url` that `approve_transaction` or `deny_transaction` returns, never from the page's own query.

**A form needs its scheme in `form-action`.** When the page submits a form and the answer is a redirect to the app, its Content-Security-Policy must allow the scheme:

```text
Content-Security-Policy: form-action 'self' cursor:
```

Chromium applies `form-action` to redirects too. With only `'self'`, or with `cursor://anysphere.cursor-mcp`, it blocks the last step after the decision was used, and the person must start again. A page that sends the decision with `fetch` and then calls `location.assign(redirect_url)` needs no entry.

More on the endpoint is in Rust's [Serving MCP](https://github.com/Operation-Leyline/crucible/blob/main/docs/mcp.md#authentication-and-endpoint-admission).

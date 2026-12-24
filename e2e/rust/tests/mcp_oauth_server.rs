// Appended to the Rust test of this name, whose service it serves. The console, which the tests
// call in process, is here `POST /console/approve?tx=..&subject=..` and `POST /console/deny?tx=..`.

/// Denies the grants of `banned`.
struct NotBanned;

#[async_trait]
impl GrantAuthorizer for NotBanned {
    async fn check_grant(&self, grant: &GrantRecord, access: &AccessTokenRecord, _: &Parts) -> GrantCheck {
        if grant.subject == "banned" {
            return GrantCheck::Deny;
        }
        GrantCheck::Allow(Principal::new(&grant.subject, ISSUER, TokenKind::Access).with_scopes(access.scopes.clone()))
    }
}

/// Any number of clients may register.
struct Unlimited;

#[async_trait]
impl DcrRateLimiter for Unlimited {
    async fn allow(&self, _: &str) -> StoreResult<bool> {
        Ok(true)
    }
}

/// `mcp-clients` lists native callbacks, serves its resource's metadata at the root too, and does
/// not limit registrations.
pub fn e2e(name: &str) -> Crucible {
    use axum::response::IntoResponse;
    let clients = name == "mcp-clients";
    let mut config = OAuthConfig::new(ISSUER, "https://console.example/consent".parse().unwrap());
    config.resources.insert(RESOURCE.into());
    config.scopes = ["weather/mcp".into(), "weather/photos:write".into()].into();
    if clients {
        config.native_callbacks = NativeCallbacks::allowlist(["cursor://anysphere.cursor-mcp/oauth/callback", NATIVE]).unwrap();
    }
    let store = Arc::new(MemoryOAuthStore::default());
    // The second is as another process with other callbacks may have cached it.
    let native = ["cursor://anysphere.cursor-mcp/oauth/callback", CALLBACK, "javascript://host/callback"];
    for (id, callbacks, refresh_allowed) in [(CLIENT_URL, &[CALLBACK][..], true), ("https://client.example/native", &native, false)] {
        let known = CimdEntry {
            client: Some(ClientRecord {
                client_id: id.into(),
                kind: ClientKind::Cimd,
                client_name: None,
                redirect_uris: callbacks.iter().map(|uri| uri.to_string()).collect(),
                refresh_allowed,
                expires_at: u64::MAX,
            }),
            fresh_until: u64::MAX,
        };
        tokio::task::block_in_place(|| tokio::runtime::Handle::current().block_on(store.put_cimd(id, 100, known))).unwrap();
    }
    let limiter: Arc<dyn DcrRateLimiter> = if clients { Arc::new(Unlimited) } else { Arc::new(TwoRegistrations(AtomicUsize::new(0))) };
    let core = Arc::new(OAuthCore::new(store, config).with_rate_limiter(limiter));
    let oauth = OAuthServer::new(core.clone())
        .enable_dcr()
        .cimd(CimdPolicy::allowlist(["https://client.example/"]).unwrap())
        .allowed_hosts(["api.example.com"])
        .allowed_origins([ORIGIN]);
    let auth = OpaqueMcpAuthenticator::new(RESOURCE, oauth.token_verifier(NotBanned), [ISSUER], ["weather/mcp"]).unwrap();
    let console = move |request: axum::extract::Request, next: axum::middleware::Next| {
        let core = core.clone();
        async move {
            let url = Url::parse(&format!("http://console{}", request.uri().path_and_query().unwrap())).unwrap();
            let decided = match url.path() {
                "/console/approve" => {
                    let tx = param(&url, "tx");
                    match core.inspect_transaction(&tx).await {
                        Ok(asked) => core.approve_transaction(&tx, Approval { subject: param(&url, "subject"), approved_scopes: asked.scopes }).await,
                        Err(error) => Err(error),
                    }
                }
                "/console/deny" => core.deny_transaction(&param(&url, "tx")).await,
                _ => return next.run(request).await,
            };
            match decided {
                Ok(decision) => decision.redirect_url.to_string().into_response(),
                Err(_) => "refused".into_response(),
            }
        }
    };
    let mcp = McpConfig::new()
        .allow_annotated()
        .authorization(auth)
        .custom_tool(CustomTool::new("who", "Current subject", json!({"type":"object"}), Who));
    weather_service::builder(Arc::new(MemoryCities::default()))
        .protocol(oauth)
        .mcp(if clients { mcp.root_resource_metadata() } else { mcp })
        .tower_layer(axum::middleware::from_fn(console))
        .build()
        .unwrap()
}

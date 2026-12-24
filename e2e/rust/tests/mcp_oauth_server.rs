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

pub fn e2e() -> Crucible {
    use axum::response::IntoResponse;
    let mut config = OAuthConfig::new(ISSUER, "https://console.example/consent".parse().unwrap());
    config.resources.insert(RESOURCE.into());
    config.scopes = ["weather/mcp".into(), "weather/photos:write".into()].into();
    let store = Arc::new(MemoryOAuthStore::default());
    let known = CimdEntry {
        client: Some(ClientRecord {
            client_id: CLIENT_URL.into(),
            kind: ClientKind::Cimd,
            client_name: None,
            redirect_uris: vec![CALLBACK.into()],
            expires_at: u64::MAX,
        }),
        fresh_until: u64::MAX,
    };
    tokio::task::block_in_place(|| tokio::runtime::Handle::current().block_on(store.put_cimd(CLIENT_URL, 100, known))).unwrap();
    let core = Arc::new(OAuthCore::new(store, config).with_rate_limiter(Arc::new(TwoRegistrations(AtomicUsize::new(0)))));
    let oauth = OAuthServer::new(core.clone())
        .enable_dcr()
        .cimd(CimdPolicy::allowlist(["https://client.example/"]).unwrap())
        .allowed_hosts(["api.example.com"])
        .allowed_origins([ORIGIN]);
    let auth = OpaqueMcpAuthenticator::new(RESOURCE, oauth.token_verifier(NotBanned), [ISSUER], ["weather/mcp"]).unwrap();
    let console = move |request: axum::extract::Request, next: axum::middleware::Next| {
        let core = core.clone();
        async move {
            let url = Url::parse(&format!("http://console{}", request.uri())).unwrap();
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
    weather_service::builder(Arc::new(MemoryCities::default()))
        .protocol(oauth)
        .mcp(
            McpConfig::new()
                .allow_annotated()
                .authorization(auth)
                .custom_tool(CustomTool::new("who", "Current subject", json!({"type":"object"}), Who)),
        )
        .tower_layer(axum::middleware::from_fn(console))
        .build()
        .unwrap()
}

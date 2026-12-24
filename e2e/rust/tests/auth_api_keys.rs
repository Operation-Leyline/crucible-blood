// Appended to the Rust test of this name, whose service it serves.
pub fn e2e() -> Crucible {
    let store = InMemoryApiKeyStore::new();
    store.insert(KEY, ApiKeyRecord::new("key-7", "workspace-9", ApiKeyState::Active).with_attributes(json!({"name": "ci"})));
    store.insert(REVOKED, ApiKeyRecord::new("key-8", "workspace-9", ApiKeyState::Revoked));
    store.insert(DOWN, ApiKeyRecord::new("key-9", "workspace-9", ApiKeyState::Active));
    let keys = ApiKeyAuthenticator::new("pgn_", PartlyDown { inner: store, down: api_key_digest(DOWN) }).unwrap();
    let issuer = TestTokenIssuer::es256("https://issuer.example", "key").unwrap();
    let mut config = issuer.config(vec!["client".into()]);
    config.issuer = format!("{}/ec", std::env::var("E2E_ISSUER").expect("E2E_ISSUER"));
    config.jwks_url = format!("{}/jwks", config.issuer);
    let jwt = JwtAuthenticator::new(config).unwrap();
    Crucible::builder(operations(Tenants::default()))
        .defaults()
        .on_rejection(weather_service::weather::SERVICE.reject.unwrap())
        .operation_middleware(AuthenticatorChain::new(vec![Arc::new(keys) as Arc<dyn Authenticator>, Arc::new(jwt)]))
        .build()
        .unwrap()
}

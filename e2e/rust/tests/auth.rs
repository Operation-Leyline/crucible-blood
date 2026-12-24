// Appended to the Rust test of this name, whose services it serves, with the issuer whose tokens
// they accept.

/// Where `e2e_issuer` listens.
fn issuer_url(name: &str) -> String {
    format!("{}/{name}", std::env::var("E2E_ISSUER").expect("E2E_ISSUER"))
}

/// The policy of issuer `name`, whose keys are fetched over HTTP.
fn policy(name: &str, access: bool) -> IssuerConfig {
    let mut config = if access {
        issuer().access_config(vec!["client".into()])
    } else {
        issuer().config(vec!["client".into()])
    };
    config.issuer = issuer_url(name);
    config.jwks_url = format!("{}/jwks", config.issuer);
    config.algorithms = vec![crucible_auth::Algorithm::RS256, crucible_auth::Algorithm::ES256];
    config
}

pub fn fetching(name: &str, access: bool) -> JwtAuthenticator {
    JwtAuthenticator::new(policy(name, access)).unwrap()
}

pub fn e2e(name: &str) -> Crucible {
    use crucible_server_runtime_rust::mcp::McpConfig;
    let chain = match name {
        "auth-headers" => AuthenticatorChain::new(vec![Arc::new(
            fetching("rsa", false)
                .credential_headers([HeaderName::from_static("x-leyline-authorization"), HeaderName::from_static("authorization")])
                .unwrap(),
        ) as Arc<dyn Authenticator>]),
        "auth-modelled" => AuthenticatorChain::new(vec![Arc::new(fetching("rsa", false)) as Arc<dyn Authenticator>])
            .refusal_factory(|_| auth_weather::AccessDeniedException { message: "access denied".into() }.into()),
        _ => AuthenticatorChain::new(vec![
            Arc::new(fetching("rsa", false)) as Arc<dyn Authenticator>,
            Arc::new(fetching("rsa", true)),
            Arc::new(fetching("ec", false)),
            Arc::new(fetching("down", false)),
        ]),
    };
    Crucible::builder(operations())
        .defaults()
        .mcp(McpConfig::new().allow_all_external())
        .on_rejection(weather_service::weather::SERVICE.reject.unwrap())
        .operation_middleware(chain)
        .build()
        .unwrap()
}

/// Issuers `rsa`, `ec` and `down`, whose key set cannot be read. `POST /NAME/mint` signs the
/// claims of `{"kind": "id" | "access", "with": {..}, "without": [..], "kid": ".."}`.
pub async fn e2e_issuer(listener: tokio::net::TcpListener) {
    use axum::{extract::Path, response::IntoResponse, routing::post};
    let url = format!("http://{}", listener.local_addr().unwrap());
    let issuers: Arc<std::collections::BTreeMap<String, RwLock<TestTokenIssuer>>> = Arc::new(
        [
            ("rsa", TestTokenIssuer::new(format!("{url}/rsa"), "rsa-1")),
            ("ec", TestTokenIssuer::es256(format!("{url}/ec"), "ec-1")),
            ("down", TestTokenIssuer::es256(format!("{url}/down"), "down-1")),
        ]
        .into_iter()
        .map(|(name, issuer)| (name.to_owned(), RwLock::new(issuer.unwrap())))
        .collect(),
    );
    let published = Arc::clone(&issuers);
    let keys = move |Path(name): Path<String>| async move {
        if name == "down" {
            return StatusCode::SERVICE_UNAVAILABLE.into_response();
        }
        Json(published[&name].read().unwrap().jwks()).into_response()
    };
    let mint = move |Path(name): Path<String>, Json(asked): Json<Value>| async move {
        let mut issuer = issuers[&name].write().unwrap();
        let mut claims = if asked["kind"] == "access" { issuer.access_claims("person", "client") } else { issuer.id_claims("person", "client") };
        for (claim, value) in asked["with"].as_object().into_iter().flatten() {
            claims[claim] = value.clone();
        }
        for claim in asked["without"].as_array().into_iter().flatten() {
            claims.as_object_mut().unwrap().remove(claim.as_str().unwrap());
        }
        let own = issuer.kid.clone();
        issuer.kid = asked["kid"].as_str().unwrap_or(&own).to_owned();
        let token = issuer.mint(&claims).unwrap();
        issuer.kid = own;
        token
    };
    let router = Router::new().route("/{name}/jwks", get(keys)).route("/{name}/mint", post(mint));
    axum::serve(listener, router).await.unwrap();
}

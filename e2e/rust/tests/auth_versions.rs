// Appended to the Rust test of this name, whose generated service it serves.
pub fn e2e() -> Crucible {
    Crucible::builder(desk::operations(Arc::new(Desk)))
        .defaults()
        .api_version(Unversioned::Required)
        .on_rejection(weather_service::weather::SERVICE.reject.unwrap())
        .operation_middleware(crucible_auth::AuthenticatorChain::new(vec![Arc::new(Bearer)]))
        .build()
        .unwrap()
}

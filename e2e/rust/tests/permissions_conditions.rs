// Appended to the Rust test of this name, whose service it serves.

/// Denies the checks that `x-deny` names, by position (`2`) or by what it asks
/// (`seat:swap on seat(r2, s9)`), so that an answer tells which checks were made.
struct Denying;

#[crucible_server_runtime_rust::async_trait]
impl Authorizer for Denying {
    async fn decide(&self, request: &AuthorizationRequest<'_>, checks: &[Check]) -> Result<Vec<Verdict>> {
        let named = request.context.headers().get("x-deny").and_then(|value| value.to_str().ok()).unwrap_or_default();
        Ok(checks
            .iter()
            .enumerate()
            .map(|(i, check)| {
                if named == i.to_string() || named == format!("{} on {}", check.permission.value, check.resource) {
                    Verdict::Denied
                } else {
                    Verdict::Allowed
                }
            })
            .collect())
    }
}

pub fn e2e() -> Crucible {
    Crucible::builder(desk::operations(Arc::new(Desk)))
        .defaults()
        .interceptor(Permissions::new(Denying))
        .build()
        .unwrap()
}

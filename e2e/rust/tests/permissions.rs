// Appended to the Rust test of this name, whose service it serves.

/// `Shared`, except that it cannot tell for `down`, and answers one verdict too few for `short`.
struct Moody(Shared);

#[crucible_server_runtime_rust::async_trait]
impl Authorizer for Moody {
    async fn decide(&self, request: &AuthorizationRequest<'_>, checks: &[Check]) -> Result<Vec<Verdict>> {
        let who = caller(request);
        if who == "down" {
            return Err(GrantsDown.into());
        }
        let mut verdicts = self.0.decide(request, checks).await?;
        if who == "short" {
            verdicts.pop();
        }
        Ok(verdicts)
    }

    async fn visible(&self, request: &AuthorizationRequest<'_>, listing: &Listing) -> Result<Visibility> {
        if caller(request) == "down" {
            return Err(GrantsDown.into());
        }
        self.0.visible(request, listing).await
    }
}

/// Who a client token is bound to: `x-keyed-by`, so that a replay can come with other grants.
fn keyed_by(context: &crucible_server_runtime_rust::Context) -> Option<String> {
    let named = context.headers().get("x-keyed-by").and_then(|value| value.to_str().ok());
    named.map(str::to_owned).or_else(|| idempotency_caller(context))
}

pub fn e2e(name: &str) -> Crucible {
    let grants = Arc::new(Grants::default());
    for member in ["admin", "reader", "every", "sender", "writer", "manager", "granter", "searcher", "plain", "suspended", "quiet"] {
        grants.member(member, "w1");
    }
    grants.grant("admin", WORKSPACE_ADMIN, "w1").grant("admin", GRANT_MANAGE, "w1");
    grants.grant("reader", INBOX_READ, "w1/i1").grant("reader", INBOX_READ, "w1/i2").grant("reader", INBOX_READ, "w1/i9");
    grants.grant("every", INBOX_READ, "w1/*").grant("sender", MAIL_SEND, "w1/i1");
    grants.grant("writer", MAIL_SEND, "w1/i1").grant("writer", TEMPLATE_READ, "w1/t1");
    grants.grant("manager", INBOX_MANAGE, "w1/*").grant("manager", INBOX_READ, "w1/i3");
    grants.grant("granter", GRANT_MANAGE, "w1");
    grants.grant("searcher", GRANT_MANAGE, "w1").grant("searcher", INBOX_READ, "w1/i3");
    grants.grant("grapher", GRAPH_READ, "g1");
    grants.hidden_listings.lock().unwrap().insert("quiet".to_owned());
    grants.denied_listings.lock().unwrap().insert("suspended".to_owned());
    let permissions = Permissions::new(Moody(Shared(grants)));
    let permissions = match name {
        "mail-shadow" => permissions.shadow(),
        "mail-refusals" => permissions.refusal_factory(|refusal| {
            mail::ConflictError {
                message: match refusal.public_permission() {
                    Some(permission) => format!("missing {} on {}", permission.value, refusal.resource()),
                    None => "missing a permission".to_owned(),
                },
            }
            .into()
        }),
        _ => permissions,
    };
    Crucible::builder(operations(state()))
        .defaults()
        .interceptor(permissions)
        .interceptor(Idempotency::new(MemoryIdempotencyStore::default(), keyed_by))
        .build()
        .unwrap()
}

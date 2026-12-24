// Appended to the Rust test of this name, whose service it serves.

/// `Counted`, whose next step a city's name chooses.
struct ByName(Counted);

#[crucible_server_runtime_rust::async_trait]
impl CityStore for ByName {
    async fn get(&self, id: &str) -> crucible_server_runtime_rust::Result<Option<CitySummary>> {
        self.0.get(id).await
    }

    async fn create(&self, city: NewCity, token: Option<&str>) -> crucible_server_runtime_rust::Result<CitySummary> {
        match city.name.as_str() {
            "fail-before" => self.0.next(Step::FailBeforeCommit),
            "name-taken" => self.0.next(Step::NameTaken),
            "fail-after" => self.0.next(Step::FailAfterCommit),
            "abandon" => self.0.next(Step::AbandonThenFail),
            "abandon-uncommitted" => self.0.next(Step::AbandonWithoutCommitThenFail),
            "abandon-and-succeed" => self.0.next(Step::AbandonThenSucceed),
            "recommit" => self.0.next(Step::RecommitThenFail),
            "abandon-the-second" => self.0.next(Step::TwoStepsAbandonTheSecond),
            _ => {}
        }
        self.0.create(city, token).await
    }

    async fn list(&self, after: Option<&str>, limit: usize, names: &[String]) -> crucible_server_runtime_rust::Result<Vec<CitySummary>> {
        self.0.list(after, limit, names).await
    }

    async fn put_photo(&self, id: &str, photo: StoredPhoto) -> crucible_server_runtime_rust::Result<()> {
        self.0.put_photo(id, photo).await
    }

    async fn photo(&self, id: &str) -> crucible_server_runtime_rust::Result<Option<StoredPhoto>> {
        self.0.photo(id).await
    }
}

pub fn e2e(name: &str) -> Crucible {
    let idempotency = match name {
        "idempotency-tenants" => Idempotency::new(store(), principal).optional_tokens().refusal_factory(|refusal| match refusal {
            IdempotencyRefusal::Mismatch | IdempotencyRefusal::InFlight => ConflictError {
                message: format!("client token: {}", refusal.message()),
            }
            .into(),
            other => other.default_error(),
        }),
        _ => Idempotency::new(store(), caller),
    };
    let builder = weather_service::builder(Arc::new(ByName(Counted::default())));
    let builder = if name == "idempotency" { builder.mcp(McpConfig::new().allow_all_external()) } else { builder };
    builder.interceptor(idempotency).build().unwrap()
}

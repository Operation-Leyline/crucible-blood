// Appended to the Rust test of this name, whose service it serves.
/// Allows everything, unless the request says `x-denied`.
struct HeaderGrants;

#[crucible_server_runtime_rust::async_trait]
impl crucible_server_runtime_rust::permissions::Authorizer for HeaderGrants {
    async fn decide(
        &self,
        request: &crucible_server_runtime_rust::permissions::AuthorizationRequest<'_>,
        checks: &[crucible_server_runtime_rust::permissions::Check],
    ) -> crucible_server_runtime_rust::Result<Vec<crucible_server_runtime_rust::permissions::Verdict>> {
        let context = crucible_server_runtime_rust::Context::current();
        let denied = context.headers().contains_key("x-denied");
        grants::Grants(!denied).decide(request, checks).await
    }
}

pub fn e2e() -> Crucible {
    Crucible::builder(notes::operations(Arc::new(notes_handler::NotesHandler(Arc::default()))))
        .defaults()
        .interceptor(Permissions::new(HeaderGrants))
        .build()
        .unwrap()
}

/// Says in an error what each payload was, since the operations answer with nothing.
struct Told;

fn told<T>(value: crucible_server_runtime_rust::Field<T>) -> crucible_server_runtime_rust::Result<()> {
    use crucible_server_runtime_rust::Field;
    let message = match value {
        Field::Absent => "absent",
        Field::Null => "null",
        Field::Value(_) => "value",
    };
    Err(payloads::notes::InternalServerException {
        message: message.to_owned(),
        retry_after_seconds: None,
    }
    .into())
}

impl payloads::notes::SetDocumentOperation for Told {
    async fn set_document(&self, input: payloads::notes::SetDocumentInput) -> crucible_server_runtime_rust::Result<()> {
        told(input.value)
    }
}
impl payloads::notes::SetStructureOperation for Told {
    async fn set_structure(&self, input: payloads::notes::SetStructureInput) -> crucible_server_runtime_rust::Result<()> {
        told(input.value)
    }
}
impl payloads::notes::SetUnionOperation for Told {
    async fn set_union(&self, input: payloads::notes::SetUnionInput) -> crucible_server_runtime_rust::Result<()> {
        told(input.value)
    }
}

pub fn e2e_payloads() -> Crucible {
    Crucible::builder(payloads::notes::operations(Arc::new(Told))).defaults().build().unwrap()
}

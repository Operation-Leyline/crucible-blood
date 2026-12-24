// Appended to the Rust test of this name, whose service it serves.
pub fn e2e(name: &str) -> Crucible {
    let tokens = PageTokens::new(PageKeys::new("k1", SECRET).unwrap(), principal);
    service(match name {
        "pages-refusals" => tokens.refusal(|_| {
            model::ValidationError {
                message: "Start the listing again.".into(),
                reason: model::ValidationReason::Other,
                field_list: None,
                request_id: None,
            }
            .into()
        }),
        _ => tokens,
    })
}

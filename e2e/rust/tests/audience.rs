// Appended to the Rust test of this name, whose service it serves.
pub fn e2e() -> Crucible {
    use crucible_server_runtime_rust::explorer::Explorer;
    use crucible_server_runtime_rust::mcp::McpConfig;
    Crucible::builder(api::operations(Arc::new(Handlers)))
        .defaults()
        .on_rejection(|rejection| Box::new(api::PublicFault { message: Some(rejection.summary()) }))
        .mcp(McpConfig::new().allow_all_external().allowed_origins(["https://example.com"]))
        .explorer(Explorer::new(api::DESCRIPTION).allow_remote())
        .operation_middleware(InternalCallers)
        .build()
        .unwrap()
}

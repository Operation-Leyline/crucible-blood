// Appended to the Rust test of this name, whose service it serves.
pub fn e2e(required: bool) -> Crucible {
    use crucible_server_runtime_rust::mcp::McpConfig;
    let operations = if required {
        required::probe::operations(Arc::new(Reader))
    } else {
        named::probe::operations(Arc::new(Reader))
    };
    Crucible::builder(operations).defaults().mcp(McpConfig::new().allow_all_external()).build().unwrap()
}

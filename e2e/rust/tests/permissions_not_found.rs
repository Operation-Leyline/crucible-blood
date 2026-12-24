// Appended to the Rust test of this name, whose service it serves.
pub fn e2e(shadow: bool) -> Crucible {
    let permissions = if shadow { permissions().shadow() } else { permissions() };
    Crucible::builder(operations())
        .defaults()
        .mcp(McpConfig::new().allow_all_external())
        .interceptor(permissions)
        .build()
        .unwrap()
}

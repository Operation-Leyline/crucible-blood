// Appended to the Rust test of this name, whose services it serves.
pub fn e2e(name: &str) -> Crucible {
    service(match name {
        "mcp-custom-secured" => secured(),
        "mcp-custom-hidden" => secured().tool_access_policy(Hidden),
        "mcp-custom-limits" => config().max_output_bytes(8).allow_any_origin(),
        "mcp-custom-plain" => McpConfig::new().allow_any_origin().max_output_bytes(2).custom_tool(
            CustomTool::new("describe", "Describe", json!({"type": "object"}), Describe).max_output_bytes(256),
        ),
        _ => config().allow_any_origin().tool::<weather::GetCity>(),
    })
}

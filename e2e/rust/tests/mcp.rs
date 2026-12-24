// Appended to the Rust test of this name, whose services it serves.
pub fn e2e(name: &str) -> Crucible {
    let config = McpConfig::new();
    service(match name {
        "mcp-chosen" => config
            .deny_operations(["ListCities"])
            .filter(|tool| tool.read_only)
            .allow_operations(["ListCities", "Status", "CreateCity"])
            .tool::<weather::GetCity>()
            .allow_annotated(),
        "mcp-visible" => config
            .allow_annotated()
            .tool::<weather::Status>()
            .tool_with::<weather::GetCity>(ToolOverrides {
                name: Some("Lookup"),
                title: Some("Find city"),
                destructive: Some(true),
                open_world: Some(true),
                ..Default::default()
            })
            .tool_access_policy(Visibility),
        "mcp-limits" => config.allow_all_external().max_request_bytes(300).max_output_bytes(120),
        "mcp-origins" => config.allow_all_external().path("/agents/mcp").allowed_origins(["https://agent.example"]).server_info("Weather", "7"),
        _ => config,
    })
}

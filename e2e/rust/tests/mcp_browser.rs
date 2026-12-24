// Appended to the Rust test of this name, whose services it serves.
pub fn e2e(name: &str) -> Crucible {
    use crucible_server_runtime_rust::mcp::ToolOverrides;
    use weather_service::weather;
    if name == "mcp-browser" {
        return app();
    }
    let auth = OpaqueMcpAuthenticator::new(RESOURCE, Verifier, ["https://issuer.example"], ["weather/read", "weather/mcp"]).unwrap();
    let needs = |scope| ToolOverrides { required_scope: Some(scope), ..Default::default() };
    weather_service::builder(Arc::new(MemoryCities::default()))
        .mcp(
            McpConfig::new()
                .authorization(auth)
                .allow_annotated()
                .tool_with::<weather::Status>(needs("weather/read"))
                .tool_with::<weather::GetCity>(needs("cities/read"))
                .tool_with::<weather::ListCities>(needs("denied"))
                .deny_operations(["ListCities"]),
        )
        .build()
        .unwrap()
}

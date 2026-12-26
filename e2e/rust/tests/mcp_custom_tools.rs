// Appended to the Rust test of this name, whose services it serves.
pub fn e2e(name: &str) -> Crucible {
    service(match name {
        "mcp-custom-secured" => secured(),
        "mcp-custom-hidden" => secured().tool_access_policy(Hidden),
        "mcp-custom-limits" => config().max_output_bytes(8).allow_any_origin(),
        "mcp-custom-plain" => McpConfig::new().allow_any_origin().max_output_bytes(2).custom_tool(
            CustomTool::new("describe", "Describe", json!({"type": "object"}), Describe).max_output_bytes(256),
        ),
        "mcp-custom-numbers" => McpConfig::new().allow_any_origin().custom_tool(
            CustomTool::new(
                "numbers",
                "Check numeric keywords",
                json!({
                    "type": "object",
                    "properties": {
                        "int": { "type": "integer", "minimum": 0, "maximum": 1000 },
                        "step": { "type": "number", "multipleOf": 0.1 },
                        "exact": { "const": 1 },
                        "choice": { "enum": [1, 2, 100] },
                        "map": { "type": "object", "additionalProperties": { "type": "integer" } },
                        "list": { "type": "array", "items": { "type": "integer" }, "uniqueItems": true },
                        "free": {},
                        "emitBadOutput": { "type": "boolean" },
                        "emitTinyOutput": { "type": "boolean" }
                    },
                    "additionalProperties": false
                }),
                EchoNumbers,
            )
            .output_schema(json!({
                "type": "object",
                "properties": {
                    "count": { "type": "integer", "minimum": 0, "maximum": 100 },
                    "free": {}
                },
                "additionalProperties": false
            })),
        ),
        _ => config().allow_any_origin().tool::<weather::GetCity>(),
    })
}

//! Serves `e2e/floats` over MCP, answering what the handler read, as `test_services` does.
use std::sync::Arc;

use crucible_server_runtime_rust::mcp::McpConfig;
use crucible_server_runtime_rust::{Crucible, JsonProtocol, Result};

include!(concat!(env!("OUT_DIR"), "/e2e_floats.rs"));

struct Measured;

impl floats::MeasureOperation for Measured {
    async fn measure(&self, input: floats::MeasureInput) -> Result<floats::MeasureOutput> {
        Ok(floats::MeasureOutput { needed: input.needed })
    }
}

pub fn e2e() -> Crucible {
    Crucible::builder(floats::operations(Arc::new(Measured)))
        .defaults()
        .mcp(McpConfig::new().allow_all_external())
        .protocol(JsonProtocol)
        .build()
        .expect("the service builds")
}

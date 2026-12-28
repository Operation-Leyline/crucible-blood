//! Serves `e2e/floats`, answering what the handlers read, as `test_services` does.
use std::sync::Arc;

use crucible_server_runtime_rust::mcp::McpConfig;
use crucible_server_runtime_rust::{Crucible, JsonProtocol, Result};

include!(concat!(env!("OUT_DIR"), "/e2e_floats.rs"));

struct Measured;

impl floats::UniqueOperation for Measured {
    async fn unique(&self, input: floats::UniqueInput) -> Result<floats::UniqueOutput> {
        Ok(floats::UniqueOutput { lists: input.lists })
    }
}

impl floats::CountOperation for Measured {
    async fn count(&self, _input: floats::CountInput) -> Result<floats::CountOutput> {
        Ok(floats::CountOutput { read: true })
    }
}

impl floats::MeasureOperation for Measured {
    async fn measure(&self, input: floats::MeasureInput) -> Result<floats::MeasureOutput> {
        Ok(floats::MeasureOutput {
            needed: input.needed,
            single: input.single,
            double: input.double,
            doubles: input.doubles,
            singles: input.singles,
            gaps: input.gaps,
        })
    }
}

impl floats::EchoOperation for Measured {
    async fn echo(&self, input: floats::EchoInput) -> Result<floats::EchoOutput> {
        if input.refuse.unwrap_or(false) {
            return Err(floats::Refused {
                message: "refused".to_owned(),
                value: input.single,
                values: input.singles,
                header: input.header,
                headers: input.headers,
            }
            .into());
        }
        Ok(floats::EchoOutput {
            label: input.label,
            query: input.query,
            queries: input.queries,
            query_double: input.query_double,
            label_header: Some(input.label),
            header: input.header,
            headers: input.headers,
            header_double: input.header_double,
            single: input.single,
            singles: input.singles,
            gaps: input.gaps,
            distinct: input.distinct,
            named: input.named,
            choice: input.choice,
            nested: input.nested,
            ranged: input.ranged,
            small: input.small,
            assumed: input.assumed,
            huge: input.huge,
            negative_zero: input.negative_zero,
            whole: input.whole,
            precise: input.precise,
        })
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

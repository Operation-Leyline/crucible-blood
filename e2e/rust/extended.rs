//! Serves `extended-runtime` (`example.types#Types`) over HTTP so `e2e/fuzz.py` can compare
//! `bigDecimal`, `bigInteger`, `epoch-seconds` timestamps, `@uniqueItems`, and `@range` against
//! the Blood server.
#![allow(dead_code, deprecated, unused_imports)]

use std::sync::Arc;

use crucible_server_runtime_rust::{Crucible, JsonProtocol};

mod generated_server {
    include!(concat!(env!("OUT_DIR"), "/types_server.rs"));
}
use generated_server::types as server;

struct Types;

impl server::ReadOperation for Types {
    async fn read(&self) -> crucible_server_runtime_rust::Result<server::ReadOutput> {
        Ok(serde_json::from_str("{}").unwrap())
    }
}

impl server::UpdateOperation for Types {
    async fn update(
        &self,
        input: server::UpdateInput,
    ) -> crucible_server_runtime_rust::Result<server::UpdateOutput> {
        let mut obj = serde_json::to_value(&input).unwrap();
        if let Some(map) = obj.as_object_mut() {
            map.entry("integer".to_owned())
                .or_insert_with(|| serde_json::json!(0));
        }
        Ok(serde_json::from_value(obj).unwrap())
    }
}

#[tokio::main]
async fn main() {
    let service = Crucible::builder(server::operations(Arc::new(Types)))
        .protocol(JsonProtocol)
        .on_rejection(|r| {
            let body = serde_json::json!({ "message": r.to_string() });
            Box::new(serde_json::from_value::<server::Bad>(body).unwrap())
        })
        .build()
        .expect("extended service builds");
    let address = std::env::args()
        .nth(2)
        .unwrap_or_else(|| "127.0.0.1:0".to_owned());
    let listener = tokio::net::TcpListener::bind(&address).await.expect("bind");
    println!("listening on {}", listener.local_addr().expect("address"));
    crucible_server_runtime_rust::host::http_on(service, listener)
        .await
        .expect("serve");
}

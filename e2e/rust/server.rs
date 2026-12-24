//! The Rust side of the pairings: serves one of the end-to-end services over HTTP, or on Lambda
//! when its runtime started the process, as the Blood `weather_service.main` does.
//! `e2e_server NAME [ADDRESS]` prints `listening on ADDRESS` once it accepts connections.
#![allow(dead_code, deprecated, unused_imports)]

use std::sync::Arc;

use crucible_server_runtime_rust::mcp::McpConfig;
use crucible_server_runtime_rust::{Crucible, Unversioned};

mod shop_model {
    include!(concat!(env!("OUT_DIR"), "/versioned.rs"));
    include!("../tests/support/versioned_shop.rs");

    pub fn service(unversioned: super::Unversioned) -> super::Crucible {
        super::Crucible::builder(shop::operations(super::Arc::new(versioned_shop::Shop)))
            .defaults()
            .mcp(super::McpConfig::new())
            .api_version(unversioned)
            .build()
            .unwrap()
    }
}

fn service(name: &str) -> Crucible {
    match name {
        "weather" => {
            weather_service::builder(Arc::new(weather_service::MemoryCities::default()))
                .mcp(McpConfig::new())
                .explorer(crucible_server_runtime_rust::explorer::Explorer::new(
                    weather_service::weather::DESCRIPTION,
                ))
                .build()
                .unwrap()
        }
        "shop" => shop_model::service(Unversioned::Required),
        "runner" => weather_service::runner::service(Arc::new(
            weather_service::runner::Hub::default(),
        )),
        _ => panic!("no service {name}"),
    }
}

#[tokio::main]
async fn main() {
    let mut args = std::env::args().skip(1);
    let service = service(&args.next().expect("a service name"));
    if std::env::var_os("AWS_LAMBDA_RUNTIME_API").is_some() {
        crucible_server_runtime_rust::host::run(service)
            .await
            .expect("serve");
        return;
    }
    let address = args.next().unwrap_or_else(|| "127.0.0.1:0".to_owned());
    let listener = tokio::net::TcpListener::bind(&address).await.expect("bind");
    println!("listening on {}", listener.local_addr().expect("address"));
    crucible_server_runtime_rust::host::http_on(service, listener)
        .await
        .expect("serve");
}

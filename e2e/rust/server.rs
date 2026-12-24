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

/// The runner service, which tells tests of another process what its hub saw and pushes for them:
/// `/hub/log`, `/hub/open`, `/hub/connections` and `/hub/offer/{id}`, as the Blood one does.
fn runner() -> Crucible {
    use axum::body::Body;
    use axum::http::Request;
    use axum::middleware::Next;
    use axum::response::{IntoResponse, Response};
    use crucible_server_runtime_rust::channels::SendError;
    use weather_service::runner::{Hub, RunnerChannelSender, RunnerEvent, builder};

    let hub = Arc::new(Hub::default());
    let built: Arc<std::sync::OnceLock<Crucible>> = Arc::default();
    let (seen, own) = (hub.clone(), built.clone());
    let report = move |request: Request<Body>, next: Next| {
        let (hub, service) = (seen.clone(), own.clone());
        async move {
            let path = request.uri().path().to_owned();
            let Some(asked) = path.strip_prefix("/hub/") else {
                return next.run(request).await;
            };
            let service = service.get().expect("built");
            let text = match asked {
                "log" => hub.log().join("\n"),
                "open" => hub.open_ids().join("\n"),
                "connections" => service.connections().len().to_string(),
                offer => {
                    let id = offer.strip_prefix("offer/").expect("a known question");
                    let body = axum::body::to_bytes(request.into_body(), 4096).await;
                    let text = String::from_utf8(body.expect("a body").to_vec()).expect("text");
                    let sender = RunnerChannelSender::new(service.pusher());
                    match sender.send(id, &RunnerEvent::Offer(text)).await {
                        Ok(()) => "sent".to_owned(),
                        Err(SendError::Closed) => "closed".to_owned(),
                        Err(error) => error.to_string(),
                    }
                }
            };
            let answer: Response = text.into_response();
            answer
        }
    };
    let service = builder(hub)
        .tower_layer(axum::middleware::from_fn(report))
        .build()
        .expect("the runner service builds");
    let _ = built.set(service.clone());
    service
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
        "runner" => runner(),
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

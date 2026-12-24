//! The Rust side of the pairings: serves one of the end-to-end services over HTTP, or on Lambda
//! when its runtime started the process, as the Blood `weather_service.main` does.
//! `e2e_server NAME [ADDRESS]` prints `listening on ADDRESS` once it accepts connections.
#![allow(dead_code, deprecated, unused_imports)]

use std::sync::Arc;

use crucible_server_runtime_rust::mcp::McpConfig;
use crucible_server_runtime_rust::{Crucible, Job, Unversioned, raw_before_fn};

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

/// Answers what no operation does, for the tests of a host: `x-probe: target` with the path and
/// query the service received, `text:N` with a JSON string of N bytes, and `bytes:N` with N
/// bytes that are no text.
fn probe(job: &mut Job) -> crucible_server_runtime_rust::Result<()> {
    use axum::response::{IntoResponse, Response};
    let Some(asked) = job.request().headers.get("x-probe") else {
        return Ok(());
    };
    let asked = asked.to_str().expect("text").to_owned();
    let size = || asked.split(':').next_back().and_then(|n| n.parse().ok()).unwrap_or(0usize);
    let json = |body: Vec<u8>| -> Response { ([("content-type", "application/json")], body).into_response() };
    let answer = if asked == "target" {
        let target = job.request().uri.path_and_query().expect("a target").to_string();
        ([("content-type", "text/plain")], target).into_response()
    } else if asked.starts_with("text:") {
        json(format!("\"{}\"", "x".repeat(size().saturating_sub(2))).into_bytes())
    } else {
        json(vec![0xff; size()])
    };
    job.respond(answer);
    Ok(())
}

/// API Gateway's Management API, which notes in the hub's log what it was asked. A connection
/// whose id starts with `gone` has closed.
struct Management(Arc<weather_service::runner::Hub>);

type Pushed<'a> = std::pin::Pin<
    Box<dyn Future<Output = Result<(), crucible_server_runtime_rust::channels::PushError>> + Send + 'a>,
>;

impl crucible_server_runtime_rust::channels::ManagementApi for Management {
    fn post_to_connection<'a>(&'a self, connection_id: &'a str, data: Vec<u8>) -> Pushed<'a> {
        Box::pin(async move {
            if connection_id.starts_with("gone") {
                return Err(crucible_server_runtime_rust::channels::PushError::Gone);
            }
            let text = String::from_utf8(data).expect("a text message");
            self.0.log.lock().expect("log").push(format!("posted {connection_id} {text}"));
            Ok(())
        })
    }

    fn delete_connection<'a>(&'a self, connection_id: &'a str) -> Pushed<'a> {
        Box::pin(async move {
            self.0.log.lock().expect("log").push(format!("deleted {connection_id}"));
            Ok(())
        })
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
    let mut service = builder(hub.clone()).tower_layer(axum::middleware::from_fn(report));
    if std::env::var_os("AWS_LAMBDA_RUNTIME_API").is_some() {
        let pusher = crucible_server_runtime_rust::channels::ManagementApiPusher(Management(hub));
        service = service.channel_pusher(Arc::new(pusher));
    }
    let service = service
        .build()
        .expect("the runner service builds");
    let _ = built.set(service.clone());
    service
}

fn service(name: &str) -> Crucible {
    match name {
        "weather" => {
            weather_service::builder(Arc::new(weather_service::MemoryCities::default()))
                .middleware(raw_before_fn(probe))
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

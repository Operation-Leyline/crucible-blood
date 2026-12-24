//! Serves a service over HTTP, or on Lambda when its runtime started the process.
use crucible_server_runtime_rust::{Crucible, host};

/// Runs `NAME [ADDRESS]` of the command line, and prints `listening on ADDRESS` once it accepts
/// connections.
pub async fn main(service: impl FnOnce(&str) -> Crucible) {
    let mut args = std::env::args().skip(1);
    let service = service(&args.next().expect("a service name"));
    if std::env::var_os("AWS_LAMBDA_RUNTIME_API").is_some() {
        host::run(service).await.expect("serve");
        return;
    }
    let address = args.next().unwrap_or_else(|| "127.0.0.1:0".to_owned());
    let listener = tokio::net::TcpListener::bind(&address).await.expect("bind");
    println!("listening on {}", listener.local_addr().expect("address"));
    host::http_on(service, listener).await.expect("serve");
}

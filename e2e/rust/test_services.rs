//! Serves the services that the Rust tests drive in process, each from its own test file, as the
//! Blood `test_services.main` does: `e2e_tests NAME [ADDRESS]`.
#![allow(dead_code, deprecated, unused_imports, unused_macros)]

mod serving;
#[path = "../tests/api_versions_additive.rs"]
mod api_versions_additive;
#[path = "../tests/api_versions_freeze.rs"]
mod api_versions_freeze;
#[path = "../tests/api_versions_header.rs"]
mod api_versions_header;
#[path = "../tests/api_versions_streaming.rs"]
mod api_versions_streaming;
#[path = "../tests/audience.rs"]
mod audience;
#[path = "../tests/clearable.rs"]
mod clearable;
#[path = "../tests/sparse.rs"]
mod sparse;
#[path = "../tests/version_identity_document.rs"]
mod version_identity_document;

fn service(name: &str) -> crucible_server_runtime_rust::Crucible {
    match name {
        "header-named" => api_versions_header::e2e(false),
        "header-required" => api_versions_header::e2e(true),
        "identity" => version_identity_document::e2e(),
        "additive" => api_versions_additive::e2e(),
        "freeze-before" => api_versions_freeze::e2e(false),
        "freeze-after" => api_versions_freeze::e2e(true),
        "streams" => api_versions_streaming::e2e(),
        "clearable" => clearable::e2e(),
        "clearable-payloads" => clearable::e2e_payloads(),
        "sparse" => sparse::e2e(),
        "audience" => audience::e2e(),
        _ => panic!("no service {name}"),
    }
}

#[tokio::main]
async fn main() {
    serving::main(service).await;
}

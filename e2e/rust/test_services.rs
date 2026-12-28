//! Serves the services that the Rust tests drive in process, each from its own test file, as the
//! Blood `test_services.main` does: `e2e_tests NAME [ADDRESS]`.
#![allow(dead_code, deprecated, unused_imports, unused_macros)]

mod e2e_floats;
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
#[path = "../tests/auth.rs"]
mod auth;
#[path = "../tests/auth_api_keys.rs"]
mod auth_api_keys;
#[path = "../tests/auth_versions.rs"]
mod auth_versions;
#[path = "../tests/idempotency.rs"]
mod idempotency;
#[path = "../tests/logging.rs"]
mod logging;
#[path = "../tests/mcp.rs"]
mod mcp;
#[path = "../tests/mcp_auth.rs"]
mod mcp_auth;
#[path = "../tests/mcp_browser.rs"]
mod mcp_browser;
#[path = "../tests/mcp_custom_tools.rs"]
mod mcp_custom_tools;
#[path = "../tests/mcp_oauth_server.rs"]
mod mcp_oauth_server;
#[path = "../tests/page_tokens.rs"]
mod page_tokens;
#[path = "../tests/page_tokens_versions.rs"]
mod page_tokens_versions;
#[path = "../tests/permissions.rs"]
mod permissions;
#[path = "../tests/permissions_conditions.rs"]
mod permissions_conditions;
#[path = "../tests/permissions_not_found.rs"]
mod permissions_not_found;
#[path = "../tests/permissions_versions.rs"]
mod permissions_versions;
#[path = "../tests/roles_assigns.rs"]
mod roles_assigns;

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
        "auth" | "auth-headers" | "auth-modelled" => auth::e2e(name),
        "auth-keys" => auth_api_keys::e2e(),
        "auth-versions" => auth_versions::e2e(),
        "mail" | "mail-story" | "mail-shadow" | "mail-refusals" => permissions::e2e(name),
        "conditions" => permissions_conditions::e2e(),
        "floats" => e2e_floats::e2e(),
        "desk" => permissions_not_found::e2e(false),
        "desk-shadow" => permissions_not_found::e2e(true),
        "permissions-versions" => permissions_versions::e2e(),
        "idempotency" | "idempotency-tenants" => idempotency::e2e(name),
        "mcp-browser" | "mcp-scopes" => mcp_browser::e2e(name),
        "mcp-custom" | "mcp-custom-hidden" | "mcp-custom-limits" | "mcp-custom-numbers" | "mcp-custom-plain" | "mcp-custom-secured" => mcp_custom_tools::e2e(name),
        "mcp-clients" | "mcp-oauth" => mcp_oauth_server::e2e(name),
        "mcp-tokens" => mcp_auth::e2e(),
        "mcp-chosen" | "mcp-empty" | "mcp-limits" | "mcp-origins" | "mcp-visible" => mcp::e2e(name),
        "observability" => logging::e2e(),
        "pages" | "pages-refusals" => page_tokens::e2e(name),
        "pages-versions" => page_tokens_versions::e2e(),
        "roles" => roles_assigns::e2e(),
        _ => panic!("no service {name}"),
    }
}

#[tokio::main]
async fn main() {
    if std::env::args().nth(1).as_deref() == Some("issuer") {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.expect("bind");
        println!("listening on {}", listener.local_addr().expect("address"));
        auth::e2e_issuer(listener).await;
        return;
    }
    serving::main(service).await;
}

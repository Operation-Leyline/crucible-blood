// Appended to the Rust test of this name, whose service it serves. The tokens are of the issuer
// `ec`, and the keys of `down` cannot be read.
pub fn e2e() -> Crucible {
    let verifiers = ["down", "ec"].map(|name| super::auth::fetching(name, true));
    service(McpAuthenticator::new(RESOURCE, verifiers.into(), SCOPE).unwrap())
}

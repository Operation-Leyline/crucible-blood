// Appended to the Rust test of this name, whose service it serves.
pub fn e2e() -> Crucible {
    builder(Arc::new(Handler::default())).build().unwrap()
}

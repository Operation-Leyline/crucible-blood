// Appended to the Rust test of this name, whose service it serves.
pub fn e2e() -> Crucible {
    Crucible::builder(probe::operations(Arc::new(Reader)))
        .defaults()
        .api_version(Unversioned::Required)
        .build()
        .unwrap()
}

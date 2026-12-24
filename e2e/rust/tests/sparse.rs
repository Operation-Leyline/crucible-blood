// Appended to the Rust test of this name, whose service it serves.
pub fn e2e() -> Crucible {
    Crucible::builder(grid::operations(Arc::new(Grid))).defaults().build().unwrap()
}

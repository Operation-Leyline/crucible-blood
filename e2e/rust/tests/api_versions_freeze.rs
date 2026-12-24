// Appended to the Rust test of this name, whose service it serves.
pub fn e2e(frozen: bool) -> Crucible {
    if frozen { after::service() } else { before::service() }
}

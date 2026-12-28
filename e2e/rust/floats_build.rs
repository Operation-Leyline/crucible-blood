/// Generates the server of `e2e/floats`, which the runner copies to `e2e-floats` here.
fn e2e_floats() {
    println!("cargo::rerun-if-changed=e2e-floats");
    let out = std::path::PathBuf::from(std::env::var_os("OUT_DIR").expect("OUT_DIR"));
    std::fs::write(
        out.join("e2e_floats.rs"),
        crucible_build::model("e2e-floats").server().mcp().render().unwrap(),
    )
    .unwrap();
}

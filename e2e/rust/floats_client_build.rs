/// Generates the client of `e2e/floats`, from the model the runner copies beside the service.
fn e2e_floats_client() {
    let model = "../weather-service/e2e-floats";
    println!("cargo::rerun-if-changed={model}");
    let out = std::path::PathBuf::from(std::env::var_os("OUT_DIR").expect("OUT_DIR"));
    std::fs::write(
        out.join("e2e_floats_client.rs"),
        crucible_build::model(model).client().render().unwrap(),
    )
    .unwrap();
}

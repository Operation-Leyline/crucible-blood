# Crucible Differential Parity Harness (`tools/parity/`)

Compares the Blood `crucible` binary (`apps/cli`, `crucible.cli.main`) directly against a read-only checkout of Rust `Operation-Leyline/crucible` across four objective parity layers:

| Layer | Command | Corpus | Gate |
|---|---|---|---|
| **Layer 1** | `crucible check` | All models under `tests/models/*` + `e2e/weather-model` | Exit-code parity (accept vs refuse) and diagnostic code parity |
| **Layer 2** | `crucible compile --json` | All valid models under `tests/models/*` + `e2e/weather-model` | Byte-for-byte canonical `FORMAT = 5` IR JSON parity (normalizing only `"compiler"`) |
| **Layer 3** | `crucible diff --json` | Versioned models & `e2e/weather-model` | Identical exit code and JSON diff output |
| **Layer 4** | `crucible generate <target>` | All `crates/crucible-codegen-*/tests/golden` target suites | Byte-for-byte generated file-tree parity (normalizing provenance strings) |

## Usage

```sh
# Fast Layer 1 smoke test on weather models
python3 tools/parity/run_parity.py \
  --rust-repo /home/orca/projects/crucible/crucible \
  --layer 1 \
  --filter weather

# Run all 4 layers and write a JSON report
python3 tools/parity/run_parity.py \
  --rust-repo /home/orca/projects/crucible/crucible \
  --layer all \
  --json-report tools/parity/reports/parity.json

# Strict CI mode (fails if any command is still unimplemented)
python3 tools/parity/run_parity.py \
  --rust-repo /home/orca/projects/crucible/crucible \
  --layer 1,2 \
  --strict
```

## Notes

- **Read-only on Rust Crucible:** If `--rust-bin` is not supplied and no prebuilt binary exists under `<rust-repo>/target/`, the runner builds `crucible-cli` into `tools/parity/.cache/rust-target` (`CARGO_TARGET_DIR`) so the upstream Rust checkout is never modified or dirtied.
- **Blood binary:** If `--blood-bin` is not supplied, the runner builds `crucible.cli.main` into `tools/parity/.cache/crucible-blood`.
- **Phase 0 baseline:** Commands not yet implemented in `apps/cli` exit `2` with `"not yet implemented"` and are tallied under `NotImpl` rather than crashing the harness.

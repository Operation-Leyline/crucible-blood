# Crucible Differential Parity Harness (`tools/parity/`)

Compares the Blood `crucible` binary (`apps/cli`, `crucible.cli.main`) directly against a read-only checkout of Rust `Operation-Leyline/crucible` across four objective parity layers:

| Layer | Command | Corpus | Gate |
|---|---|---|---|
| **Layer 1** | `crucible check` | All models under `tests/models/*` + `e2e/weather-model` | Exit-code parity (accept vs refuse) and diagnostic code parity |
| **Layer 2** | `crucible compile --json` | All valid models under `tests/models/*` + `e2e/weather-model` | Byte-for-byte canonical `FORMAT = 5` IR JSON parity (normalizing only `"compiler"`) |
| **Layer 3** | `crucible diff --json` | Versioned models & `e2e/weather-model` | Identical exit code and JSON diff output |
| **Layer 4** | `crucible generate <target>`, `new`, `scaffold`, `export-artifact`, `sdk`, every command's arguments and help | Every model package and golden directory of the checkout | Equal file trees, standard output and error, refusals and exit codes (normalizing only the provenance `compiler` string and when a release was published) |

## Usage

```sh
# Fast Layer 1 smoke test on weather models
python3 tools/parity/run_parity.py \
  --layer 1 \
  --filter weather

# Run all 4 layers and write a JSON report
python3 tools/parity/run_parity.py \
  --layer all \
  --json-report tools/parity/reports/parity.json

# One codegen target, or one command, of layer 4
python3 tools/parity/run_parity.py --layer 4 --target go
python3 tools/parity/run_parity.py --layer 4 --target rust --target scaffold --filter 'rust output*'

# Strict CI mode (fails if any command is still unimplemented)
python3 tools/parity/run_parity.py \
  --layer 1,2 \
  --strict
```

## Notes

- **The reference:** `reference.py` names the Rust commit everything here is compared with, and the checkout of it on the shared machine. The runner refuses a checkout at another commit, or with changed files; `--any-commit` compares with it all the same. To move the reference, change `COMMIT` there.
- **Read-only on Rust Crucible:** If `--rust-bin` is not supplied, the runner builds `crucible-cli` into `tools/parity/.cache/rust-target` (`CARGO_TARGET_DIR`), so the Rust checkout is never modified, and keeps the binary as `tools/parity/.cache/crucible-rust-<commit>`.
- **Blood binary:** If `--blood-bin` is not supplied, the runner builds it with `tools/build_cli.sh` into `tools/parity/.cache/crucible-blood`.
- **Revisions:** the Rust CLI is built with its commit, and the Blood CLI carries the same one (`REFERENCE_REVISION` in `compiler/revision/revision.blood`), so both write it in manifests and provenance. `test_revision.py` tests that it is the one in `reference.py`.
- **Not yet implemented:** Commands that exit `2` with `"not yet implemented"` are tallied under `NotImpl`.

## Layer 4

`layer4.py` runs each case's command lines with both CLIs, each in its own directory laid out the same way, and compares the exit codes, both output streams and every file, link and directory left behind. The groups `--target` names are the codegen targets (`rust-server` is `generate rust` without `--client`) and `args`, `new`, `scaffold`, `export-artifact` and `sdk`. For each target the cases are:

- every model package, for the external and the internal audience, and for each older release it froze;
- the target's options, with good and bad values, and for `cdk` and `terraform` the bindings and configuration with each value removed or replaced in turn;
- what may be in the output already: the last run's files, edited, removed or stale; files, directories and links of the user's; good, broken and hostile `.crucible` manifests; and a copy of each golden directory.

`args` reads the commands and options from the Rust CLI's help, so a new one is compared without a change here. `export-artifact` runs over a fake Cargo.

`sdk` (`layer4_sdk.py`) runs in a service repository made for each case. It covers every model with an SDK in each language, the SDK file and everything it can get wrong, and whole releases to bare Git repositories beside the service: plan, build, verify, publish, and what the next plan says after a change. Nothing uses the network: Git's configuration maps the channel URLs to those repositories, and `npm`, `node` and `python3` are scripts that write what a build would. Commits have fixed dates, so equal refs mean equal contents. Publishing to a Cargo registry is checked by the Rust repository's own fixture, which takes any binary:

```sh
python3 <rust checkout>/tools/test_cargo_sdk_release.py tools/parity/.cache/crucible-blood 0.10.1
```

A difference that is meant is listed in `KNOWN` with its reason and the pattern that explains it: with the pattern replaced on both sides, the case must match in full. Such cases are counted under `Skip`. The whole layer takes about two minutes on 16 processors; `--jobs` sets how many cases run at once.

## Consumer suites

`consumers.py` runs the Rust repository's own `tools/test-*` suites with the Blood CLI. They generate packages, build them with each language's tools, and use them over HTTP, so they show that what the Blood CLI writes works, not only that it equals Rust's.

```sh
# Build both CLIs first; name the suites to run
python3 tools/parity/run_parity.py --layer 1
python3 tools/parity/consumers.py python ts consumers

# The table of results so far
python3 tools/parity/consumers.py --table tools/parity/reports/consumers
```

- **Where they run:** in a copy of the reference checkout under `tools/parity/.cache/consumers`, with the npm and pip caches and Cargo's output beside it. Delete that directory afterwards: it grows to several GiB.
- **How Blood gets in:** `CRUCIBLE_BIN` names a script that writes down its arguments and runs the Blood CLI. `test-e2e.sh`, `test-consumers.py` and `test-onboarding.py` ignore that variable and build or run `crucible-cli` with Cargo, so a `cargo` in front of the real one gives them the same script. `test-terraform.py` takes its provider from a Rust test, and `test-docs-site.sh` renders golden documents; both get the Blood CLI's output of the same models instead.
- **Results:** a suite that fails runs again with the Rust CLI, and counts as `failed only with Blood` when it then passes, else as `failed on both`. A suite that passes without a call of the CLI, that compiled the Rust CLI, or that was killed (as when memory runs out), counts as `not run`. So does one that fails with Blood when the run with Rust is killed or does not finish: nothing then shows whose failure it is. `python3 -m unittest discover -s tools/parity` tests these rules. `api-policy` is the exception: it tests the `crucible-build` crate and calls no CLI. The parts of `consumers`, `onboarding` and `e2e` that generate in a build script use that crate too, so they test the Rust generators whichever CLI is in place.
- **What each needs:** the tools of its language. For `python`, run the script from a virtual environment with `httpx`, `mypy`, `build` and `twine`; `c` and `cpp` need CMake, libcurl, OpenSSL and, for C, yyjson (`tools/install-yyjson.py` in the Rust checkout) on `CMAKE_PREFIX_PATH`.
- **The other languages:** the `Consumer suites` workflow (`.github/workflows/consumers.yml`) runs, each as its own job, the suites whose tools the shared machine does not have. It is started by hand, for all of them or the ones its `suites` input names, and its summary has the table. `test-streaming-cloud.py` deploys to AWS and is not run.

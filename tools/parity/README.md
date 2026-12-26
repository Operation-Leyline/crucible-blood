# Crucible Differential Parity Harness (`tools/parity/`)

Runs the Blood `crucible` and `crucible-lsp` beside those of a read-only checkout of Rust `Operation-Leyline/crucible`, on the same inputs, and compares what they do.

In layers 1 to 4 and 6 a case is one or more command lines, run by each CLI in a directory of its own. The exit codes, all of standard output and standard error, and every file, link and directory left behind must be equal, but for the `compiler` string in a written file and the time a release was published. Nothing is taken out of what is printed.

| Layer | What runs | On what |
|---|---|---|
| **1** `check` | `check`, alone, for each client language (`--target`), for each older release (`--api-version`) and with `--config` | Every model package of the checkout, refused ones included; the manifests and API policies written in the Rust tests and documentation, over a few models |
| **2** `compile` | `compile`, as text, as `--json`, with `--out`, for each older release and for an unknown service | Every model package |
| **3** `diff`, `upgrade-guide`, `freeze` | `diff` as text and as `--json`, and with `--config`; `upgrade-guide` from and to each release, for both audiences; `freeze`, then `check` and `freeze` again, without releases or a baseline, and `--from` a Git tag | `diff`: every ordered pair of models whose names begin with the same word, 1,000 other pairs drawn at random, and each model with itself. The others: every model package |
| **4** | `generate <target>`, `new`, `scaffold`, `export-artifact`, `sdk`, and every command's arguments and help | See [Layer 4](#layer-4) |
| **5** `sessions`, `fmt` | Editing sessions with both language servers, and `crucible fmt` | See [Layer 5](#layer-5) |
| **6** | `check`, then `compile`, `diff`, `freeze` or `generate` | Changed and random inputs. See [Layer 6](#layer-6) |

What no layer compares: running servers and clients, speed, and `fmt`'s messages and options.

## Usage

```sh
# Everything: about five minutes on 16 processors, more than half of it layer 4
python3 tools/parity/run_parity.py --json-report tools/parity/reports/parity.json

# Some layers; one codegen target, or one command, of layer 4
python3 tools/parity/run_parity.py --layer 1,2
python3 tools/parity/run_parity.py --layer 4 --target go

# The cases whose name holds a text, or matches a glob. A failure is printed with its name
python3 tools/parity/run_parity.py --layer 1 --filter weather
python3 tools/parity/run_parity.py --layer 6 --filter 'mutated models 12:*'

# Ten times as many random choices, or other ones
python3 tools/parity/run_parity.py --layer 3,5,6 --long
python3 tools/parity/run_parity.py --layer 5,6 --seed 2

# The harness's own tests, which need neither CLI
python3 -m unittest discover -s tools/parity
```

The exit code is 1 when a case fails. `--strict` also fails on commands that exit `2` with "not yet implemented", which are otherwise only counted, under `NotImpl`.

## Accepted differences

`KNOWN` in `judging.py` lists each difference that is accepted, with its reason and the cases it belongs to. Most name a pattern: with what it matches replaced on both sides, the case must match in full. One without a pattern lets the whole case differ, and if it names a message, only when one CLI, by default Blood, printed that. Such cases are counted under `Skip`, and the run ends with how many showed each reason.

A listed difference that no case shows any more fails the run, so the list holds nothing that has been fixed. This is checked for each group of cases that ran whole: without `--filter`, with the usual seed, and with the reference commit.

## Notes

- **The reference:** `reference.py` names the Rust commit everything here is compared with, and the checkout of it on the shared machine. The runner refuses a checkout at another commit, or with changed files; `--any-commit` compares with it all the same. To move the reference, change `COMMIT` there.
- **Read-only on Rust Crucible:** Without `--rust-bin` and `--rust-lsp`, the runner builds `crucible-cli` and `crucible-lsp` into `tools/parity/.cache/rust-target` (`CARGO_TARGET_DIR`), so the Rust checkout is never modified, and keeps the binaries in `tools/parity/.cache`, named for the commit.
- **Blood binaries:** Without `--blood-bin` and `--blood-lsp`, the runner builds the CLI with `tools/build_cli.sh` and `crucible.lsp.main` with `blood build`, into `tools/parity/.cache`.
- **Revisions:** the Rust CLI is built with its commit, and the Blood CLI carries the same one (`REFERENCE_REVISION` in `compiler/revision/revision.blood`), so both write it in manifests and provenance. `test_revision.py` tests that it is the one in `reference.py`.

## Layer 4

The groups `--target` names are the codegen targets (`rust-server` is `generate rust` without `--client`) and `args`, `new`, `scaffold`, `export-artifact` and `sdk`. For each target the cases are:

- every model package, for the external and the internal audience, and for each older release it froze;
- the target's options, with good and bad values, and for `cdk` and `terraform` the bindings and configuration with each value removed or replaced in turn;
- what may be in the output already: the last run's files, edited, removed or stale; files, directories and links of the user's; good, broken and hostile `.crucible` manifests; and a copy of each golden directory.

`args` reads the commands and options from the Rust CLI's help, so a new one is compared without a change here. `export-artifact` runs over a fake Cargo.

`sdk` (`layer4_sdk.py`) runs in a service repository made for each case. It covers every model with an SDK in each language, the SDK file and everything it can get wrong, and whole releases to bare Git repositories beside the service: plan, build, verify, publish, and what the next plan says after a change. Nothing uses the network: Git's configuration maps the channel URLs to those repositories, and `npm`, `node` and `python3` are scripts that write what a build would. Commits have fixed dates, so equal refs mean equal contents. Publishing to a Cargo registry is checked by the Rust repository's own fixture, which takes any binary:

```sh
python3 <rust checkout>/tools/test_cargo_sdk_release.py tools/parity/.cache/crucible-blood 0.10.1
```

The whole layer takes about three minutes on 16 processors; `--jobs` sets how many cases run at once.

## Layer 5

A session (`language_server.py`) opens files of a model in both servers, then edits them at random: text put in and taken out anywhere, misspelt names, broken patterns and manifests. In each of its 12 rounds it asks both servers the same 19 kinds of question about the same place: completion, hover, definition, type definition, references, rename and its preparation, highlights, signature help, code actions, symbols of the file and of the workspace, folding, links, code lenses, semantic tokens, formatting of the file and of a range, and inlay hints. The answers must be equal, in the same order, and so must the server's capabilities, its own requests to the editor, the diagnostics last published for each file, and the exit code. A routine run has 200 sessions, and fails if a kind of question had no answer in any of them.

When the Rust server cannot read a manifest it takes the open files alone, in an order that changes from run to run. A session that edits the manifest therefore opens one other file only. The session copies sibling packages named in the manifest alongside the model so that a missing dependency does not trigger the same fallback during ordinary edits.

`fmt` changes the spaces of every model's files, and compares what `crucible fmt` makes of them with the Rust server's formatting, as the Rust CLI has no such command.

## Layer 6

| Group | Cases | What they are |
|---|---|---|
| `mutated models` | 1,500 and 25 focused | One to three words replaced, dropped, added, exchanged or repeated, invisible characters, padded doc links, and pairs of valid models with one member changed, compared both ways |
| `mutated manifests` | 700 and 15 focused | Word edits in `crucible.toml` and targeted changes to exports, dependencies, naming and baseline paths |
| `mutated policies` | 700 | The same with an API policy, for `check --config` and `diff --config` |
| `damaged releases` | 700 | A frozen release or `crucible.lock` with a value replaced, a character lost, the end cut off or another format number |
| `texts of tests` | 1,500 | What the Rust tests write in the model language: 1,500 of some 6,300 texts |
| `patterns` | 1,000 and the written ones | A regular expression, tried on 18 texts by `check` and written by `generate ts` and `generate python` |

Each case draws from its own generator, seeded with `--seed` and its number. So a run repeats exactly, `--long` has the cases of a routine run and more, and `--filter` repeats one. Most changed inputs are refused, so this layer mostly compares what is said about mistakes, and where.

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

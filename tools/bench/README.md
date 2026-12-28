# Blood vs Rust Server Benchmarks

Reproducible benchmark suite comparing the `crucible-blood` HTTP server, SSE streaming server, and release builds against the reference Rust Crucible implementation (`tools/parity/reference.py`).

## Layout

- `tools/bench/loadgen.c` — zero-dependency C11 `epoll` HTTP/1.1 keep-alive and SSE load generator (`clang -O3 -Wall -Wextra -pthread`), with strict per-response validation (status, headers, JSON framing, byte bounds, body substrings, and ordered SSE events), `--header-pool` for distinct bearer tokens per request, `--dummy-server` calibration mode, `--conn-close` + `TCP_QUICKACK` for streaming, and reservoir-sampled latency histograms.
- `tools/bench/blood_src/` — Blood `bench_server` (`weather`, `weather-auth`, `streams`, `--reuseport`, seeded with 100 cities `c-00000001..c-00000100`, a ~100 KB `Forecast` on `c-00000100`, `ServiceLog(LogOptions {})` + `std.Log.Null`, pinned RS256 JWKS).
- `tools/bench/rust_server.rs` — equivalent Rust `bench_server` built in an isolated copy under `tools/bench/.work/rust/` without modifying the reference checkout.
- `tools/bench/run_bench.py` — orchestrator for calibration, startup/resting memory, 1-core and 4-core server & SSE runs, 10-minute steady-load memory soak, and clean/incremental service & CLI builds.
- `tools/bench/test_run_bench.py` — unit test for the clean and incremental build-store rules.

## How to Run

Requires `blood` (`0.0.25`), `cargo`, `rustc`, `clang`, and `python3`. Generated code and binaries go under `tools/bench/.work/`. Blood stores fetched packages and build data outside the checkout. The build benchmark uses a temporary store, clears it before each clean round and keeps the last round’s store for incremental builds.

```sh
# Run all phases (calibration, startup/rest, 1c+4c server & SSE, 10m soak, builds)
python3 tools/bench/run_bench.py --rust-repo /path/to/crucible --out tools/bench/.work/results.json

# Individual phases
python3 tools/bench/run_bench.py --mode calibrate
python3 tools/bench/run_bench.py --mode start --rounds 11
python3 tools/bench/run_bench.py --mode server --cores 1,4 --rounds 5
python3 tools/bench/run_bench.py --mode stream --cores 1,4 --rounds 5
python3 tools/bench/run_bench.py --mode steady --steady-minutes 10
python3 tools/bench/run_bench.py --mode builds --rounds 3

# Optional: run subset of workloads without rebuilding binaries
python3 tools/bench/run_bench.py --mode server --no-rebuild --cores 1 --workloads read,write,large,refused --rounds 5
```

Set `BLOOD_SLOT` to wrap `blood` invocations when sharing a memory-constrained machine. All traffic stays on `127.0.0.1`.

---

Historical measurements, with the commits and toolchains they ran on, are in [RESULTS.md](RESULTS.md).

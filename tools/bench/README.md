# Blood vs Rust Server Benchmarks

Reproducible benchmark suite comparing the `crucible-blood` HTTP server, SSE streaming server, and release builds against the reference Rust Crucible implementation (`tools/parity/reference.py`).

## Layout

- `tools/bench/loadgen.c` — zero-dependency C11 `epoll` HTTP/1.1 keep-alive and SSE load generator (`clang -O3 -Wall -Wextra -pthread`), with strict per-response validation (status, headers, JSON framing, byte bounds, body substrings, and ordered SSE events), `--header-pool` for distinct bearer tokens per request, `--dummy-server` calibration mode, `--conn-close` + `TCP_QUICKACK` for streaming, and reservoir-sampled latency histograms.
- `tools/bench/blood_src/` — Blood `bench_server` (`weather`, `weather-auth`, `streams`, `--reuseport`, seeded with 100 cities `c-00000001..c-00000100`, a ~100 KB `Forecast` on `c-00000100`, `ServiceLog(LogOptions {})` + `std.Log.Null`, pinned RS256 JWKS).
- `tools/bench/rust_server.rs` — equivalent Rust `bench_server` built in an isolated copy under `tools/bench/.work/rust/` without modifying the reference checkout.
- `tools/bench/run_bench.py` — orchestrator for calibration, startup/resting memory, 1-core and 4-core server & SSE runs, 10-minute steady-load memory soak, and clean/incremental service & CLI builds.

## How to Run

Requires `blood` (`0.0.23`), `cargo`, `rustc`, `clang`, and `python3`. Generated code and binaries go under `tools/bench/.work/`. Blood stores fetched packages and build data outside the checkout. The build benchmark uses a temporary store, clears it before each clean round and keeps the last round’s store for incremental builds.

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

## Measured Results

### Environment

| Field | Value |
|---|---|
| Date | `2026-12-26` |
| `crucible-blood` full-suite baseline commit | `bf2cd86` |
| `crucible-blood` rebased base commit (before/after fix) | `0a37dd8` |
| Rust Crucible reference commit | `e8ed8037a4c5` |
| Machine CPU | 8 physical cores / 16 logical CPUs (x86-64, 12.0 cgroup CPU cap) |
| Machine memory | 14.89 GiB host RAM (12.0 GiB cgroup RAM cap) |
| OS | Linux 7.0.0 (`x86_64`) |
| Toolchains | `blood 0.0.20`, `rustc 1.100.0` (release builds on both sides; note Blood keeps overflow checks enabled in release builds while Cargo disables them by default) |
| Pinning | Server pinned to physical core `0` (1c) or physical cores `0,1,2,3` (4c; Blood runs 4 processes with `HostConfig.reuseport`, Rust runs 4 Tokio worker threads); load generator pinned to separate physical cores `4,5,6,7` |
| Methodology | Alternating `A B A B` rounds: 5 rounds per server/stream case (11 for startup, 3 for builds). Server and stream rounds disturbed by external CPU activity on server cores or cgroup throttling are discarded and retried up to 5 times per round; any round that still remains disturbed on the final attempt is flagged (`disturbed_kept`) in the summary rather than silently treated as clean (on this shared host, a few short SSE rounds hit the 5-retry cap, reflected in the wider 4c SSE TTFE spread). Build rounds are not retried for background load; 1-minute load averages during each round and CPU time are reported alongside wall time. Every HTTP/SSE response is validated for status, headers, and payload correctness |

### 1. Load Generator Calibration (Dummy C Server)

Proves `loadgen` on cores `4..7` is not the bottleneck. In every server run below, load generator CPU stayed well below server capacity (maximum observed loadgen CPU on 4c was 337% out of 400% at 388k req/s, vs 368% at 440k req/s against the dummy C server).

| Setting | Conns | Dummy C req/s | p50 (µs) | p99 (µs) | Loadgen CPU |
|---|---:|---:|---:|---:|---:|
| 1 core | 1 | 44,888 | 19.4 | 46.7 | 62.6% |
| 1 core | 16 | 163,394 | 83.8 | 212.6 | 176.1% |
| 1 core | 64 | 95,696 | 473.5 | 3,710.9 | 112.4% |
| 1 core | 256 | 136,266 | 1,712.9 | 3,846.5 | 129.8% |
| 4 cores | 1 | 47,254 | 19.8 | 35.4 | 63.8% |
| 4 cores | 16 | 379,502 | 32.9 | 96.6 | 337.9% |
| 4 cores | 64 | 433,740 | 118.6 | 294.7 | 362.9% |
| 4 cores | 256 | 439,514 | 519.5 | 2,810.0 | 368.3% |

### 2. Startup Time, Resting Memory, and Binary Size

Startup measured across 11 alternating rounds (7 disturbed rounds repeated); resting memory measured across 5 rounds.

| Metric | Blood (`bf2cd86`) | Rust (`e8ed8037a4c5`) | Ratio (Rust / Blood) |
|---|---:|---:|---:|
| Weather server binary (release / stripped) | 4.37 MiB / 4.37 MiB | 16.02 MiB / 11.05 MiB | 3.67× / 2.53× |
| `crucible` CLI binary (release / stripped) | 17.19 MiB / 17.19 MiB | 35.14 MiB / 27.35 MiB | 2.04× / 1.59× |
| Process start to first verified HTTP 200 | **5.09 ms** `[3.59..7.75]` | 43.32 ms `[42.43..46.51]` | **8.51× faster** |
| Resting RSS — 1 core (weather) | **6.72 MiB** `[6.69..6.75]` (PSS 5.43 MiB) | 70.34 MiB `[70.25..70.44]` (PSS 68.33 MiB) | **10.46× less RSS** |
| Resting RSS — 4 cores (weather) | **26.85 MiB** `[26.71..27.19]` (PSS **11.38 MiB**) | 70.40 MiB `[70.26..70.47]` (PSS 68.32 MiB) | **2.62× less RSS** (6.00× less PSS) |

Rust's `weather` service uses ~64 MiB more resting memory and ~38 ms longer startup because it initializes `Explorer` and `Mcp` JSON schemas, regexes, and assets at startup (compare Rust's minimal `streams` server at 5.3 MiB RSS).

### 3. Server Performance — 1 Core (Full Baseline at `bf2cd86`)

5 alternating rounds per cell; 62 disturbed rounds repeated across the 20 HTTP workload cells, plus 13 repeated rounds on `stream`. Values show median `[min..max]`.

| Workload | Conns | Blood req/s `[min..max]` | Blood p50 / p95 / p99 (µs) | Blood RSS (MiB) | Rust req/s `[min..max]` | Rust p50 / p95 / p99 (µs) | Rust RSS (MiB) | Rust / Blood |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `read` | 1 | 29,481 `[28,422..29,899]` | 31.5 / 45.1 / 54.4 | 6.91 | 39,623 `[28,919..41,091]` | 24.3 / 33.1 / 40.5 | 71.16 | 1.34× |
| `read` | 16 | 58,186 `[49,745..61,140]` | 242.8 / 471.9 / 573.8 | 6.93 | 103,632 `[80,738..106,201]` | 156.5 / 199.2 / 249.8 | 71.48 | 1.78× |
| `read` | 64 | 60,051 `[56,878..62,270]` | 1,027.8 / 1,314.6 / 1,634.1 | 6.90 | 101,733 `[90,829..102,569]` | 615.8 / 771.4 / 886.3 | 72.27 | 1.69× |
| `read` | 256 | 48,870 `[45,351..59,587]` | 4,984.0 / 6,535.6 / 7,179.8 | 6.91 | 79,078 `[68,476..88,325]` | 3,320.1 / 4,799.2 / 5,434.7 | 75.55 | 1.62× |
| `write` | 1 | 22,973 `[20,194..26,588]` | 39.1 / 63.1 / 76.3 | 6.91 | 34,393 `[30,967..39,333]` | 26.0 / 40.5 / 52.5 | 71.17 | 1.50× |
| `write` | 16 | 48,698 `[41,915..53,122]` | 285.7 / 564.4 / 648.7 | 6.83 | 89,235 `[85,461..96,759]` | 172.4 / 230.5 / 259.6 | 71.26 | 1.83× |
| `write` | 64 | 49,702 `[45,274..53,919]` | 1,209.6 / 1,727.3 / 2,113.8 | 6.86 | 90,074 `[85,785..94,739]` | 671.4 / 910.0 / 1,020.2 | 71.96 | 1.81× |
| `write` | 256 | 47,007 `[41,645..47,993]` | 5,300.5 / 6,632.7 / 7,336.0 | 6.89 | 69,490 `[60,244..74,653]` | 3,336.4 / 5,998.2 / 7,736.6 | 75.34 | 1.48× |
| `large` (~100 KB) | 1 | 745 `[698..790]` | 1,086.8 / 1,963.6 / 2,956.2 | 8.47 | 1,919 `[1,726..1,989]` | 379.2 / 518.3 / 621.3 | 72.07 | **2.58×** |
| `large` (~100 KB) | 16 | 825 `[778..959]` | 18,291.7 / 32,223.1 / 40,125.7 | 8.46 | 1,968 `[1,903..2,035]` | 8,347.5 / 9,631.2 / 10,139.2 | 72.68 | **2.39×** |
| `large` (~100 KB) | 64 | 850 `[760..928]` | 71,442.1 / 96,739.3 / 138,456.9 | 8.45 | 2,034 `[1,921..2,157]` | 29,703.5 / 38,023.1 / 46,379.6 | 73.71 | **2.39×** |
| `large` (~100 KB) | 256 | 768 `[715..920]` | 298,061.7 / 327,055.0 / 330,673.5 | 8.44 | 1,824 `[1,687..1,984]` | 124,512.0 / 157,743.1 / 166,974.8 | 77.82 | **2.38×** |
| `auth` (RS256) | 1 | **14,296** `[13,924..14,777]` | 65.1 / 90.3 / 105.1 | 6.85 | 5,246 `[5,030..5,337]` | 182.2 / 239.8 / 279.7 | 72.72 | **0.37× (Blood 2.7× faster)** |
| `auth` (RS256) | 16 | **21,435** `[16,947..22,065]` | 678.0 / 1,337.6 / 1,472.3 | 6.84 | 6,102 `[5,859..6,213]` | 2,673.8 / 3,370.9 / 3,638.3 | 73.05 | **0.28× (Blood 3.5× faster)** |
| `auth` (RS256) | 64 | **21,429** `[19,616..23,102]` | 2,900.6 / 3,517.5 / 4,282.1 | 6.87 | 5,953 `[5,754..6,241]` | 10,409.4 / 13,043.2 / 13,781.6 | 73.88 | **0.28× (Blood 3.6× faster)** |
| `auth` (RS256) | 256 | **19,084** `[18,907..22,399]` | 12,507.4 / 16,075.0 / 19,301.5 | 6.86 | 5,559 `[5,070..6,002]` | 42,174.1 / 54,180.9 / 68,312.1 | 76.97 | **0.29× (Blood 3.4× faster)** |
| `refused` (400) | 1 | 26,856 `[22,628..30,456]` | 31.9 / 47.3 / 77.9 | 6.79 | 41,889 `[38,407..42,895]` | 22.1 / 30.1 / 39.1 | 70.90 | 1.56× |
| `refused` (400) | 16 | 53,221 `[48,210..58,120]` | 266.1 / 516.6 / 626.2 | 6.72 | 97,407 `[86,405..101,384]` | 163.6 / 232.3 / 270.3 | 71.14 | 1.83× |
| `refused` (400) | 64 | 58,683 `[51,122..59,038]` | 1,075.6 / 1,172.2 / 1,432.4 | 6.69 | 92,414 `[85,324..107,439]` | 640.4 / 948.3 / 1,169.6 | 71.86 | 1.57× |
| `refused` (400) | 256 | 50,698 `[45,614..57,206]` | 4,672.6 / 5,261.9 / 8,706.4 | 6.60 | 81,123 `[19,027..92,763]` | 2,874.1 / 3,721.0 / 4,115.3 | 75.10 | 1.60× |

**1-core SSE Stream (`POST /watch`, 2,000 events × 10 streams, 5 rounds, 13 repeated):**

| Metric | Blood (`bf2cd86`) | Rust (`e8ed8037a4c5`) | Ratio |
|---|---:|---:|---:|
| Time to first event p50 `[min..max]` | 652.6 µs `[645.0..710.0]` | 62.0 µs `[60.3..98.4]` | **10.5× slower** |
| Time to first event p95 / p99 | 700.6 / 707.4 µs | 86.3 / 87.2 µs | 8.1× |
| Events / sec `[min..max]` | 345,514 `[334,421..352,524]` | 1,536,699 `[1,390,787..1,749,388]` | **4.45× slower** |
| Peak RSS / PSS | 5.21 / 3.91 MiB | 5.32 / 3.31 MiB | 0.98× RSS |

### 4. Server Performance — 4 Cores (Full Baseline at `bf2cd86`)

Blood runs 4 `SO_REUSEPORT` processes pinned to cores `0..3`; Rust runs 4 Tokio workers pinned to cores `0..3`. 5 alternating rounds per cell; 168 disturbed rounds repeated across the 20 HTTP workload cells, plus 29 repeated rounds on `stream`.

| Workload | Conns | Blood req/s `[min..max]` | Blood p50 / p95 / p99 (µs) | Blood RSS / PSS (MiB) | Rust req/s `[min..max]` | Rust p50 / p95 / p99 (µs) | Rust RSS (MiB) | Rust / Blood |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `read` | 1 | 31,637 `[23,780..31,933]` | 30.4 / 38.4 / 49.1 | 26.96 / 11.38 | 43,228 `[32,833..44,884]` | 21.3 / 30.9 / 41.3 | 70.96 | 1.37× |
| `read` | 16 | 215,029 `[173,141..236,912]` | 64.9 / 167.7 / 191.7 | 26.62 / 11.18 | 345,522 `[131,648..361,583]` | 42.9 / 65.1 / 148.6 | 71.45 | 1.61× |
| `read` | 64 | 252,551 `[234,379..254,182]` | 242.6 / 443.5 / 671.3 | 26.66 / 11.17 | 370,832 `[367,115..380,733]` | 166.3 / 266.7 / 421.0 | 72.83 | 1.47× |
| `read` | 256 | 248,663 `[246,376..253,006]` | 986.7 / 1,263.5 / 1,944.9 | 26.57 / 11.18 | 388,353 `[381,284..398,078]` | 637.0 / 1,041.3 / 1,217.5 | 76.09 | 1.56× |
| `write` | 1 | 28,397 `[27,869..28,834]` | 33.6 / 40.9 / 50.5 | 26.21 / 11.19 | 40,002 `[39,667..41,190]` | 23.5 / 28.6 / 43.5 | 71.12 | 1.41× |
| `write` | 16 | 196,385 `[176,308..202,056]` | 76.5 / 157.2 / 235.3 | 26.62 / 11.19 | 324,564 `[320,613..330,178]` | 47.1 / 73.0 / 100.5 | 71.66 | 1.65× |
| `write` | 64 | 207,028 `[201,999..211,692]` | 292.6 / 469.2 / 759.3 | 26.69 / 11.19 | 337,395 `[327,932..348,880]` | 178.7 / 324.7 / 433.0 | 72.83 | 1.63× |
| `write` | 256 | 209,383 `[203,297..211,542]` | 1,216.1 / 1,485.8 / 2,212.6 | 26.71 / 11.19 | 367,443 `[355,160..374,987]` | 615.0 / 1,346.4 / 1,852.6 | 76.88 | 1.75× |
| `large` (~100 KB) | 1 | 833 `[805..836]` | 1,020.1 / 1,116.9 / 1,210.0 | 28.02 / 12.79 | 2,139 `[2,056..2,169]` | 356.0 / 398.8 / 463.7 | 73.38 | **2.57×** |
| `large` (~100 KB) | 16 | 3,744 `[3,519..3,886]` | 3,553.4 / 8,181.8 / 12,226.5 | 33.08 / 17.61 | 5,919 `[5,446..5,981]` | 2,617.8 / 4,031.9 / 4,543.5 | 76.51 | 1.58× |
| `large` (~100 KB) | 64 | 3,644 `[3,545..3,726]` | 17,789.0 / 28,577.2 / 40,820.0 | 33.16 / 17.59 | 5,412 `[5,088..5,624]` | 11,670.4 / 18,675.9 / 21,075.4 | 77.50 | 1.49× |
| `large` (~100 KB) | 256 | 3,525 `[2,824..3,666]` | 71,400.9 / 84,291.6 / 128,439.6 | 33.07 / 17.66 | 5,228 `[4,189..5,609]` | 44,764.4 / 81,344.1 / 98,914.3 | 82.25 | 1.48× |
| `auth` (RS256) | 1 | **15,862** `[12,714..15,999]` | 61.0 / 71.2 / 86.6 | 26.94 / 11.47 | 5,467 `[4,832..5,565]` | 179.6 / 198.6 / 265.8 | 72.89 | **0.34× (Blood 2.9× faster)** |
| `auth` (RS256) | 16 | **86,946** `[65,948..88,554]` | 179.4 / 437.4 / 454.3 | 27.39 / 11.44 | 25,022 `[24,493..25,256]` | 639.8 / 962.8 / 1,071.3 | 73.43 | **0.29× (Blood 3.5× faster)** |
| `auth` (RS256) | 64 | **89,569** `[88,902..89,969]` | 745.9 / 953.2 / 1,590.5 | 27.35 / 11.46 | 24,934 `[24,387..25,038]` | 2,572.6 / 4,108.4 / 4,683.4 | 74.43 | **0.28× (Blood 3.6× faster)** |
| `auth` (RS256) | 256 | **87,287** `[86,862..89,710]` | 2,927.2 / 3,393.1 / 4,713.3 | 27.34 / 11.48 | 24,519 `[23,967..24,988]` | 10,318.5 / 17,716.0 / 20,821.9 | 77.98 | **0.28× (Blood 3.6× faster)** |
| `refused` (400) | 1 | 30,844 `[27,880..31,146]` | 31.4 / 36.2 / 45.6 | 26.97 / 11.44 | 43,653 `[38,164..44,030]` | 22.1 / 25.4 / 35.1 | 71.05 | 1.42× |
| `refused` (400) | 16 | 213,297 `[189,129..219,185]` | 71.2 / 154.8 / 185.8 | 27.39 / 11.45 | 335,990 `[328,600..340,314]` | 43.4 / 76.9 / 144.4 | 71.64 | 1.58× |
| `refused` (400) | 64 | 230,231 `[221,236..232,314]` | 260.4 / 460.5 / 636.4 | 27.33 / 11.45 | 359,417 `[348,860..363,428]` | 166.7 / 300.5 / 454.0 | 73.06 | 1.56× |
| `refused` (400) | 256 | 231,049 `[227,179..232,852]` | 1,100.4 / 1,316.6 / 2,061.3 | 27.28 / 11.46 | 374,520 `[346,124..380,120]` | 653.8 / 1,112.3 / 1,347.6 | 76.23 | 1.62× |

Notice that on 4 cores `large`, Blood scales nearly linearly (4.5× from 1c to 4c, saturating 398% CPU across 4 independent heaps) whereas Rust plateaus at ~260% CPU (~2.8× scaling) due to cross-thread allocator and `RwLock` contention on 100 KB allocations.

**4-core SSE Stream (`POST /watch`, 2,000 events × 10 streams, 5 rounds, 29 repeated):**

| Metric | Blood (`bf2cd86`, 4 procs) | Rust (`e8ed8037a4c5`, 4 threads) | Ratio |
|---|---:|---:|---:|
| Time to first event p50 `[min..max]` | 1,265.5 µs `[710.5..1,520.2]` | 154.9 µs `[98.1..166.1]` | **8.17× slower** |
| Time to first event p95 / p99 | 1,643.6 / 1,742.2 µs | 271.5 / 279.2 µs | 6.05× |
| Events / sec `[min..max]` | 323,068 `[311,890..335,700]` | 1,264,016 `[1,241,432..1,438,011]` | **3.91× slower** |
| Peak RSS / PSS | 20.20 / 5.32 MiB | 5.41 / 3.40 MiB | **3.73× sum RSS** (1.56× PSS) |

### 5. Ten-Minute Steady-Load Memory Soak

1 core, 64 keep-alive connections, validated `POST /cities` (`write`) for 600 seconds continuous load (`bf2cd86`).

| Server | Requests (0 errors) | Avg req/s | Rest RSS | RSS at 60 s | RSS at 600 s | Peak RSS | Slope (60s–600s) | Keeps growing? |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Blood | 32,135,018 | 53,558 | 6.80 MiB | 6.86 MiB | 6.86 MiB | 6.86 MiB | `+0.0 KiB/min` | **No** |
| Rust | 58,446,516 | 97,411 | 70.19 MiB | 72.14 MiB | 72.16 MiB | 72.16 MiB | `+0.0 KiB/min` | **No** |

Neither server leaks memory under sustained load.

### 6. Build Times and Peak Memory

Release builds, `-j 6` (`BLOOD_JOBS=6`, `CARGO_BUILD_JOBS=6`), 3 alternating rounds per build type (build rounds are not discarded or retried for background load because other workers run continuously on this shared host). Wall time is measured strictly from compiler process start to exit — queue wait times in the shared `cargo` queue or `blood-slot` are excluded and cross-checked against Cargo's own `Finished` timer (within 0.1–0.8 s on every round). Exact process-tree CPU time (`os.wait4`) and 1-minute load averages (`before -> after`) are reported beside wall time.

| Build | Side | Wall time `[min..max]` | CPU time `[min..max]` | Peak RSS `[min..max]` | Peak PSS | Load during rounds |
|---|---|---:|---:|---:|---:|---|
| Weather service — clean | Blood | **16.87 s** `[16.79..19.04]` | **80.52 s** `[78.68..83.07]` | **1,185 MiB** `[1,174..1,216]` | 1,170 MiB | `7.6->7.8`, `9.4->9.2`, `11.6->11.2` |
| Weather service — clean | Rust | 71.78 s `[69.69..87.37]` | 306.54 s `[296.53..320.42]` | 1,688 MiB `[1,631..1,820]` | 1,213 MiB | `5.8->10.2`, `7.2->11.6`, `4.2->8.1` |
| Weather service — 1-line edit | Blood | 5.86 s `[5.50..5.93]` | **7.06 s** `[6.81..7.29]` | 1,022 MiB `[1,008..1,024]` (**2.15×**) | 969 MiB | `8.1->8.3`, `6.1->6.4`, `1.9->2.2` |
| Weather service — 1-line edit | Rust | 5.00 s `[4.45..8.13]` | 17.17 s `[16.97..20.92]` | **475 MiB** `[474..483]` | 465 MiB | `5.1->5.9`, `1.4->1.9`, `2.1->2.7` |
| `crucible` CLI — clean | Blood | **55.04 s** `[45.64..70.84]` | **250.79 s** `[233.18..309.02]` | 2,007 MiB `[1,930..2,045]` | 2,001 MiB | `2.7->5.4`, `5.2->8.8`, `8.0->11.4` |
| `crucible` CLI — clean | Rust | 89.48 s `[60.79..101.46]` | 427.81 s `[349.52..483.85]` | 2,026 MiB `[2,014..2,121]` | 1,456 MiB | `2.6->5.2`, `6.1->8.2`, `2.8->8.2` |
| `crucible` CLI — 1-line edit | Blood | 7.98 s `[6.08..33.63]` | **10.15 s** `[9.86..13.35]` | 1,786 MiB `[1,776..1,858]` (**2.99×**) | 1,774 MiB | `8.2->10.5`, `4.4->4.3`, `5.3->5.2` |
| `crucible` CLI — 1-line edit | Rust | 7.90 s `[5.62..12.23]` | 17.93 s `[16.52..25.42]` | **598 MiB** `[564..617]` | 580 MiB | `4.7->4.4`, `4.7->5.3`, `4.8->5.8` |

Clean release builds favor Blood decisively (**4.25× faster** wall / 3.81× less CPU for the service; **1.63× faster** wall / 1.71× less CPU for the CLI). On 1-line incremental edits, Blood uses 1.8–2.4× less CPU time and roughly equal wall time, but **2.15–2.99× higher peak RSS** (explained below).

---

## Explaining the Two Surprising Blood-Ahead / Streaming Results

### A. Why Blood is ~3.5× Faster on RS256 Bearer Verification (`auth`)

**Does Blood cache verified tokens?** **No.** Both runtimes verify the RSA-2048 RS256 signature and claims (`exp`, `nbf`, `iss`, `aud`) on every single request, and cache only the JWKS public key set:

- **Code check (`crucible-blood`):** `runtime/auth/jwt.blood` parses the token, looks up the key by `kid` in `runtime/auth/jwks.blood` (in-memory JWKS cache keyed by JWKS URL, with TTL, stale-while-revalidate, and forced refresh on unknown `kid`), verifies the RS256 signature on every request through `runtime/compat/crypto_jws_asym.blood` -> `pkg/tls/rsa.blood`, and checks `exp`/`nbf` against `std.sys.Clock.now()` on every request. There is no verified-token cache anywhere in `runtime/auth/` or `runtime/server/authentication.blood`.
- **Empirical check (1 core, 16 keep-alive connections, C `loadgen` with `--header-pool` of 1,000 distinct signed RS256 JWTs, unique `jti`/`sub` per token):**
  - **Blood:** single repeated token `22,739.5 req/s` (`p50=656.7 µs`) vs 1,000 rotating unique tokens `22,383.6 req/s` (`p50=660.4 µs`) — ratio **`0.984`**, `0` errors (and tampered signature returns `401`).
  - **Rust:** single repeated token `6,234.3 req/s` (`p50=2,705.8 µs`) vs 1,000 rotating unique tokens `6,435.0 req/s` (`p50=2,612.1 µs`) — ratio **`1.032`**, `0` errors.
- **Root cause:** Blood's `pkg/tls/rsa.blood` (`rsa_modpow_into`) implements RSA-2048 modular exponentiation over zero-allocation stack `[u64; 32]` limbs compiled for `x86-64-v3`, whereas Rust Crucible's `crates/crucible-auth/Cargo.toml` enables `jsonwebtoken` with `features = ["rust_crypto"]` (pure-Rust `rsa` crate rather than `ring` or `aws-lc-rs`).

### B. SSE Streaming: Framing, Writes, Flushes, and TCP Delayed-ACK

An initial keep-alive SSE run appeared to show Blood ahead (`353k` vs `47k ev/s`), which was an artifact of Rust's `host.rs` leaving Nagle enabled under `Connection: keep-alive` (inducing a 40 ms Linux TCP delayed-ACK stall per stream while Blood's `pkg/http` closed the connection with an immediate FIN). Adding `--conn-close` + `TCP_QUICKACK` to `loadgen.c` removed the delayed-ACK stall and revealed true streaming behavior.

Raw TCP socket inspection (reading `recv(32768)` and parsing HTTP/1.1 chunked framing directly):

| Events `N` | Server | TTFE (µs) | Events / sec | HTTP chunks | `recv()` calls | First `recv()` size | Avg chunk size |
|---:|---|---:|---:|---:|---:|---:|---:|
| 2,000 | Blood | 1,223.4 | 247,371 | 2,001 | 947 | **32,768 B (592 events)** | 49.4 B |
| 2,000 | Rust | 185.2 | 1,024,107 | 2,001 | 120 | **1,167 B (16 events)** | 49.4 B |
| 10,000 | Blood | 1,227.9 | 151,209 | 10,001 | **8,835** | **32,768 B (592 events)** | 49.9 B |
| 10,000 | Rust | 186.0 | 1,148,968 | 10,001 | **626** | **1,167 B (16 events)** | 49.9 B |

Both servers emit the exact same `N + 1` HTTP chunks (~49.5 B average), but their write batching is inverted:
1. **Turn 0 (TTFE):** Blood's `pkg/http/server/exchange.blood` (`Outcome.Pull`, lines 712–720) runs a synchronous loop of up to `EXCHANGE_MAX_SYNC_PULLS = 1024` pulls (up to `EXCHANGE_PULL_HIGH_WATER = 65,536` bytes) *before* writing the response head and first chunk to the socket. Event 0 sits in memory while ~592–1,024 events are generated (`653 µs` TTFE at baseline, `394 µs` after our fix, vs Rust's `62 µs`).
2. **Turn 1+ (throughput):** After that initial burst, `pkg/http/server/exchange.blood` (`pump_exchange_pulls_core`, lines 929–938) calls `push_pull_raw_core` (one socket `send()` per event: 8,835 TCP reads for 10,000 events), whereas Rust/`hyper` coalesces ~16 ready chunks per TCP write (626 TCP reads for 10,000 events).

---

## Function-Level Profiling of Every >2× Case

### 1. `large` (~100 KB JSON, baseline 2.38–2.58× slower on 1c)

In-process timing and `blood profile --alloc` on `bf2cd86` (`2,022 µs`, `21,185` allocs, `5,039 KiB`, `14,127` buffer copies per request):

| Function / Stage | Time (µs) | Allocs | Bytes | Copies | Where it belongs |
|---|---:|---:|---:|---:|---|
| `bench_server.CityStore.forecast` | 190 | 3,008 | 633 KiB | 2,008 | Benchmark handler (1 deep clone, matching Rust) |
| Generated `GetCityOutput.to_json` + `write_forecast` | **858** | **9,022** | **1,901 KiB** | **6,013** | `codegen/blood` + Blood `std.json` (`BTreeMap.entries_cloned()` + 2× `ObjectBuilder.push` taking `value` by borrow = 3 deep clones) |
| `crucible.server.translated` (called 3× in `pipeline.blood`) | **534** | **9,027** | **1,900 KiB** | **6,027** | `crucible-blood` (`runtime/server/pipeline.blood` — 3 deep clones; fixed in PR #65) |
| `crucible.wire.split_write` + `respond_with` + `http_response` | **206+** | 22+ | **685+ KiB** | — | `crucible-blood` (`runtime/wire/split.blood` + `json.blood`, `runtime/server/json_protocol.blood`, `http_host.blood` — fixed in PR #65 and this PR) |
| `crucible.server.release_table` + 2× `OperationInfo.clone` | ~40 | ~60 | ~6 KiB | ~45 | `crucible-blood` (`runtime/server/spec.blood`, `pipeline.blood` — fixed in this PR) |

### 2. `stream` (SSE: baseline 10.5× slower TTFE, 4.45× slower ev/s on 2k events)

- In-process `App.pull` (`prof_driver`, 40,020 frames): `1,091 ns/ev` (`916,246 ev/s`), `13 allocs/ev`, `1,219 B/ev`, `6 copies/ev`.
- **Blood toolchain (`pkg/http/server/exchange.blood`):** synchronous 1,024-pull Turn 0 batch causes the TTFE gap (`653 -> 394 µs` vs `62 µs`); unbatched per-event `send()` on Turn 1+ drops HTTP throughput from `916k` in-process to `346k` (2k) / `207k` (10k) vs Rust's `1.53M` (2k) / `2.24M` (10k).
- **`crucible-blood` (`runtime/server/http_host.blood`, `stream.blood`):** `exchange_pull` locked the mutex, linear-scanned `s.pulls`, `swap_remove`d, cloned `StreamSession` **twice**, and re-pushed on every event; `item_frame` cloned `value` on every event even when `older_id` was `.None`. Moving `StreamSession` and borrowing `value` (in this PR) cut TTFE by **42%** (`677 -> 394 µs`) and raised ev/s by **+12.4%** (`346k -> 389k`).

### 3. 1-Line Incremental Build Peak Memory (Blood 2.15–2.99× higher RSS)

`blood build --release --self-profile` on a 1-line edit to the service (`wall 7.72 s`, `peak rss 1,225 MiB`):
- `stage`: `+408.7 MiB` (`776.6 ms`, `fallback_full_stage 637.3 ms`)
- `dispatch` / `check`: `+733.9 MiB` (peak `1.1 GiB`, `3,799.4 ms` = **49.2% of wall time**; `9,189` checks, `48,524` producers, `0` cache filter hits)
- `release_for_emit`: `-724.4 MiB`
- `emit`: `+432.7 MiB` (peak `933.7 MiB`, `816.6 ms`, `hits/misses: 174/1`, `fn misses: edited=1`, `objs: compiled=1`, `lib_llvm 497.7 ms`)
- `link`: `+2.6 MiB` (`952.0 ms`)

**Belongs to the Blood toolchain:** Incremental LLVM object compilation works (`174/175` cached, only `1` edited function recompiled), but a cold CLI `blood build` (without `BLOOD_DAEMON=1`) reloads and checks the full workspace graph in memory (~1.0–1.2 GiB for weather, ~1.8 GiB for the full CLI workspace), whereas Cargo invokes a single `rustc` on only the leaf crate against prebuilt `.rlib`s (~475–598 MiB).

### 4. `streams` 4-Core Summed RSS (Blood 20.2 MiB vs Rust 5.4 MiB, 3.7× RSS / 1.56× PSS)

**Belongs to the Blood toolchain (`pkg/http`):** Because `pkg/http` runs a single-threaded reactor, 4-core Blood runs 4 `SO_REUSEPORT` processes. Summed RSS counts the ~4.5 MiB shared text/rodata mapping 4 times; actual physical memory (PSS) is `5.32 MiB` vs Rust's `3.40 MiB` (`1.56×`). Multi-threaded reactor support in `pkg/http` would collapse 4 processes into 1.

---

## Small Fix Included in This PR (Before & After)

While this benchmark was running, PR #65 (`af01f54`) landed on `origin/main` with `translated(move output)`, `respond_with(move body)`, and `std.bytes.Bytes` in `split_members` (with `normalize_encoded_json_numbers`). Rebased onto `0a37dd8`, this PR applies the remaining small, safe zero-clone fixes across `runtime/wire` and `runtime/server` with unit tests in `runtime/wire/split_tests.blood`, `runtime/server/pipeline_tests.blood`, and `runtime/server/http_host_tests.blood` that fail on `0a37dd8` and pass with the fix:

1. `runtime/server/pipeline.blood` + `spec.blood`: borrow `spec.operations` directly via `run_with_table` on the current release instead of cloning `Vec<ServedOperation>` (`release_table`) on every request; borrow `op.descriptor.info` in `decode_input` and `run_handler` instead of cloning it twice; use `match move` and destructuring moves for `WireOutput` and `Written`.
2. `runtime/server/http_host.blood` + `stream.blood`: take `move response` in `http_response` to move buffered body bytes without cloning; move `StreamSession` out of and back into `HostState.pulls` in `exchange_pull` instead of cloning it twice per SSE event; borrow `value` directly in `item_frame` when `older_id` is `.None`.
3. `runtime/wire/json.blood` + `split.blood`: take `move encoded` in `normalize_encoded_json_numbers` (eliminating `encoded.clone()` on the unchanged fast path) and add `push_json_text` so `split_members` writes normalized JSON directly into `std.bytes.Bytes` without an intermediate `str` allocation.

### Before vs After (1 core, 5 alternating rounds each)

| Workload | Conns | `bf2cd86` Blood | `0a37dd8` Blood (before this PR) | `0a37dd8` + this PR | Gain vs `0a37dd8` | Gain vs `bf2cd86` | Rust / Blood after |
|---|---:|---:|---:|---:|---:|---:|---:|
| `read` | 1 | 29,482 | 31,954 `[30,002..31,981]` | **33,938** `[29,612..35,428]` | +6.2% | +15.1% | 1.12× |
| `read` | 16 | 58,186 | 65,699 `[64,223..66,780]` | **74,606** `[72,290..77,249]` | **+13.6%** | +28.2% | 1.38× |
| `read` | 64 | 60,051 | 65,135 `[63,674..66,192]` | **74,350** `[72,860..77,636]` | **+14.1%** | +23.8% | 1.34× |
| `read` | 256 | 48,870 | 64,427 `[63,381..65,554]` | **72,866** `[70,407..75,370]` | **+13.1%** | +49.1% | 1.14× |
| `write` | 1 | 22,973 | 28,566 `[24,559..29,085]` | **29,062** `[27,517..31,633]` | +1.7% | +26.5% | 1.36× |
| `write` | 16 | 48,698 | 53,243 `[50,720..54,139]` | **64,234** `[63,282..65,152]` | **+20.6%** | +31.9% | 1.50× |
| `write` | 64 | 49,702 | 55,101 `[54,125..55,815]` | **62,851** `[60,340..63,771]` | **+14.1%** | +26.5% | 1.53× |
| `write` | 256 | 47,007 | 53,368 `[52,558..53,984]` | **63,622** `[62,485..64,967]` | **+19.2%** | +35.3% | 1.47× |
| `large` | 1 | 745 | 1,237 `[1,209..1,250]` | **1,262** `[1,250..1,285]` | +2.1% | +69.5% | 1.73× |
| `large` | 16 | 825 | 1,584 `[1,564..1,595]` | **1,574** `[1,571..1,587]` | -0.6% | +90.9% | 1.52× |
| `large` | 64 | 850 | 1,538 `[1,464..1,579]` | **1,558** `[1,551..1,570]` | +1.3% | +83.3% | 1.49× |
| `large` | 256 | 768 | 1,496 `[1,487..1,515]` | **1,510** `[1,495..1,517]` | +0.9% | +96.6% | 1.42× |
| `refused` | 1 | 26,856 | 29,582 `[29,248..30,581]` | **33,272** `[32,595..33,513]` | **+12.5%** | +23.9% | 1.30× |
| `refused` | 16 | 53,221 | 59,753 `[57,739..60,557]` | **65,226** `[61,633..68,633]` | +9.2% | +22.6% | 1.61× |
| `refused` | 64 | 58,683 | 59,011 `[58,337..59,659]` | **67,788** `[65,314..69,084]` | **+14.9%** | +15.5% | 1.56× |
| `refused` | 256 | 50,698 | 57,364 `[57,090..58,282]` | **67,150** `[65,739..68,657]` | **+17.1%** | +32.5% | 1.57× |
| `stream` TTFE p50 | 10×2k | 652.6 µs | 677.3 µs `[672.2..695.0]` | **393.5 µs** `[368.9..403.1]` | **-41.9% latency** | -39.7% | 6.07× |
| `stream` ev/s | 10×2k | 345,514 | 346,273 `[343,245..348,961]` | **389,139** `[375,418..413,368]` | **+12.4%** | +12.6% | 3.96× |

Repeated rounds during `0a37dd8` before/after comparison: 14 before (5 workload, 9 stream), 28 after (20 workload, 8 stream).

---

## Larger Possible Improvements (Largest Gain First)

### In `crucible-blood`

1. **Eliminate intermediate `std.json.Value` AST / triple-clone in generated `to_json` (`codegen/blood/models.blood` + `runtime/server`):** `GetCityOutput.to_json` and `write_forecast` still account for `858 µs` and `9,022` allocations per 100 KB response because `BTreeMap.entries_cloned()` clones the map and `std.json.ObjectBuilder.push` clones `value` twice. Using `BTreeMap.for_each` plus direct `std.json.Value.Object` construction (or encoding straight to `std.bytes.Bytes` via `std.json.Writer`, skipping the DOM AST entirely) is estimated to yield **+40–65% on `large`** (putting 1-core Blood at or ahead of Rust) and **+15–25% on `read`/`write`**.
2. **Decode and validate request inputs once (`runtime/server/pipeline.blood` + `codegen/blood`):** Today `Dispatcher.check` decodes the JSON input into a typed struct, validates it, and drops it, and then `Dispatcher.dispatch` decodes the exact same JSON input a second time. Combining decode + validate into a single pass is estimated to gain **+15–25% on `write`** and **+10–15% on `read`**.
3. **Remove per-request `Mutex<ContextState>` in `RequestContext` (`runtime/server/context.blood`):** On Blood's single-threaded host, `RequestContext` allocates and locks/unlocks a mutex 6–10× per request. Replacing it with a plain mutable struct or host-local cell is estimated to gain **+10–15% on `read`, `write`, and `refused`**.
4. **Stream SSE frames directly into `mut out: std.bytes.Bytes` and index `HostState.pulls` by `request_id` (`runtime/server/stream.blood`, `http_host.blood`, `runtime/wire/framing.blood`):** Eliminates per-event `std.json.Value` -> `str` -> `str` -> `Vec<u8>` allocations (~13 allocs / 1.2 KiB per 49 B event) and O(N) scan of active streams. Estimated **+15–25% on `stream`** today, rising to **3–5×** once paired with `pkg/http` write batching.
5. **Precompiled route trie + fast-path `ServiceLog` check (`runtime/server/routing.blood`, `service_log.blood`):** Avoid linear route scans, per-request `path_segments` allocations, and formatting structured log fields when `std.Log` is disabled (`std.Log.Null`). Estimated **+8–15% on `read`, `write`, and `refused`**.

### In the Blood Toolchain

1. **`pkg/http` SSE flush & write batching (`pkg/http/server/exchange.blood`):** Flush the response head + first event immediately on Turn 0 instead of blocking up to `EXCHANGE_MAX_SYNC_PULLS = 1024` pulls (estimated **5–6× lower TTFE**, ~394 µs -> ~65 µs), and coalesce ready Turn 1+ pulls into ~16-event / ~8–16 KiB socket writes instead of one `send()` per event (estimated **3–4× higher SSE throughput**, especially on long streams).
2. **`std.json.ObjectBuilder.push_move` (`std/json/dom.blood`):** Adding a `move value: std.json.Value` overload removes deep-tree clones whenever nested JSON values are assembled into objects.
3. **Cold CLI incremental build memory (`blood build`):** Avoid loading and re-checking the full workspace graph (~1.0–1.8 GiB RSS, 49% wall time) for a 1-line edit when `BLOOD_DAEMON=1` is not enabled (e.g., per-package cached check summaries or default resident daemon).
4. **Multi-threaded reactor in `pkg/http`:** Removes the need for 4 `SO_REUSEPORT` processes on 4 cores, cutting summed RSS on minimal services (`streams`) by ~3.5× while preserving shared-heap caching across cores.

"""The benchmark modes: calibration, startup and rest, server load, and steady memory."""

from __future__ import annotations

import json
import os
import shutil
import socket
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from bench_common import (
    CONCURRENCIES,
    MemorySampler,
    clk_tck,
    pick_free_port,
    read_proc_stat,
    say,
    sum_rss_pss_kib,
    summarize,
    wait_for_quiet,
)
from bench_servers import (
    RunningServer,
    loadgen_cmd,
    measure_one_server_cell,
    measure_one_stream_cell,
    start_server,
    workload_specs,
)

# ---------- Mode 1: Calibration (proving loadgen is not the bottleneck) ----------

def run_calibration(loadgen: Path, layout: dict) -> dict:
    say("\n=== Calibration: load generator vs trivial epoll C server ===")
    results = {}
    dummy_spec = {
        "method": "GET",
        "path": "/cities/c-00000050",
        "headers": [],
        "body": None,
        "expect_status": 200,
        "expect_headers": ["content-type: application/json"],
        "expect_contains": ['"id":"c-00000050"'],
        "expect_min_bytes": 90,
        "expect_max_bytes": 200,
        "expect_json_object": True,
    }
    for cores in (1, 4):
        cpus = layout["server_1"] if cores == 1 else layout["server_4"]
        actual_cores = len(cpus)
        ckey = f"{actual_cores}c"
        if ckey in results:
            say(f"  [skipping duplicate {ckey} calibration on {layout['physical_cores']}-core host]")
            continue
        if actual_cores != cores:
            say(f"  [WARNING: requested {cores}c calibration but host layout provides {actual_cores} server core(s) {cpus}]")
        port = pick_free_port()
        procs: list[subprocess.Popen] = []
        try:
            for cpu in cpus:
                p = subprocess.Popen(
                    ["taskset", "-c", str(cpu), str(loadgen), "--dummy-server", str(port)],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                    start_new_session=True,
                )
                line = p.stdout.readline()
                if not line.startswith("listening on "):
                    raise RuntimeError(f"dummy server failed: {line!r}")
                procs.append(p)
            per_conn = {}
            for c in CONCURRENCIES:
                cmd = loadgen_cmd(loadgen, port, dummy_spec, c, 0.3, 2.0, layout, min_reqs=100)
                res = subprocess.run(cmd, capture_output=True, text=True, check=True)
                lg = json.loads(res.stdout)
                per_conn[str(c)] = {
                    "rps": lg["rps"],
                    "p50_us": lg["latency_us"]["p50"],
                    "p99_us": lg["latency_us"]["p99"],
                    "loadgen_cpu_pct": lg["cpu_pct"],
                }
                say(f"  dummy {ckey} c={c:<3d}: {lg['rps']:>9.0f} req/s  p50={lg['latency_us']['p50']:.1f}us  gen_cpu={lg['cpu_pct']:.1f}%")
            results[ckey] = per_conn
        finally:
            RunningServer(procs, port, []).stop()
    return results


# ---------- Mode 2: Startup Time & Binary Size + Resting Memory ----------

def binary_sizes(path: Path) -> dict:
    raw_bytes = path.stat().st_size
    stripped_bytes = raw_bytes
    with tempfile.NamedTemporaryFile(delete=True) as tmp:
        shutil.copy2(path, tmp.name)
        r = subprocess.run(["strip", tmp.name], capture_output=True)
        if r.returncode == 0:
            stripped_bytes = os.path.getsize(tmp.name)
    return {
        "bytes": raw_bytes,
        "mib": round(raw_bytes / (1024 * 1024), 2),
        "stripped_bytes": stripped_bytes,
        "stripped_mib": round(stripped_bytes / (1024 * 1024), 2),
    }


def measure_startup_once(side: str, binary: Path, layout: dict) -> float:
    """Returns milliseconds from Popen to first verified 200 OK HTTP response."""
    port = pick_free_port()
    addr = f"127.0.0.1:{port}"
    cpu = str(layout["server_1"][0])
    env = {**os.environ}
    if side == "rust":
        env["BENCH_WORKERS"] = "1"
    req = (
        f"GET /cities/c-00000050 HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")

    t0 = time.perf_counter_ns()
    p = subprocess.Popen(
        ["taskset", "-c", cpu, str(binary), "weather", addr],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, env=env,
    )
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1.0)
            try:
                s.connect(("127.0.0.1", port))
                s.sendall(req)
                chunks = []
                while True:
                    b = s.recv(4096)
                    if not b:
                        break
                    chunks.append(b)
                resp = b"".join(chunks)
                t1 = time.perf_counter_ns()
                if b"200 OK" in resp and b'"id":"c-00000050"' in resp:
                    return (t1 - t0) / 1e6
                raise RuntimeError(f"bad startup response: {resp[:200]!r}")
            except OSError:
                time.sleep(0.0005)
            finally:
                s.close()
        raise RuntimeError(f"{side} startup timed out")
    finally:
        RunningServer([p], port, []).stop()


def run_start_and_rest(blood_bin: Path, rust_bin: Path, layout: dict, rounds: int) -> dict:
    say("\n=== Startup time, binary size, and resting RSS ===")
    start_rounds = max(rounds * 2, 11)
    start_ms = {"blood": [], "rust": []}
    repeated = 0
    sibs = layout["server_1_phys_siblings"]
    for r in range(start_rounds):
        for side, binary in (("blood", blood_bin), ("rust", rust_bin)):
            for attempt in range(4):
                ext_srv, ext_tot = wait_for_quiet(sibs, max_wait=6.0)
                if ext_srv > 0.35 and attempt < 3:
                    repeated += 1
                    time.sleep(0.3)
                    continue
                ms = measure_startup_once(side, binary, layout)
                # Verify machine wasn't spiking right after either.
                s0 = read_proc_stat()
                time.sleep(0.05)
                s1 = read_proc_stat()
                hz = clk_tck()
                post_srv = sum((s1[f"cpu{c}"][0] - s0[f"cpu{c}"][0]) for c in sibs if f"cpu{c}" in s1) / (0.05 * hz)
                if post_srv > 0.60 and attempt < 3:
                    repeated += 1
                    time.sleep(0.3)
                    continue
                start_ms[side].append(ms)
                break
        say(f"  start r={r+1}/{start_rounds}: blood={start_ms['blood'][-1]:.2f}ms  rust={start_ms['rust'][-1]:.2f}ms")

    rest: dict = {}
    for cores in (1, 4):
        cpus = layout["server_1"] if cores == 1 else layout["server_4"]
        actual_cores = len(cpus)
        key = f"{actual_cores}c"
        if key in rest:
            say(f"  [skipping duplicate {key} resting memory on {layout['physical_cores']}-core host]")
            continue
        if actual_cores != cores:
            say(f"  [WARNING: requested {cores}c resting memory but host layout provides {actual_cores} server core(s) {cpus}; using {actual_cores} worker(s) on both sides]")
        rest[key] = {"actual_cores": actual_cores}
        for side, binary in (("blood", blood_bin), ("rust", rust_bin)):
            rss_vals, pss_vals = [], []
            for _ in range(rounds):
                srv = start_server(side, binary, "weather", cores, layout, None)
                try:
                    time.sleep(1.0)
                    r, p = sum_rss_pss_kib(srv.pids)
                    rss_vals.append(float(r))
                    pss_vals.append(float(p))
                finally:
                    srv.stop()
            rest[key][side] = {
                "rss_kib": summarize(rss_vals),
                "pss_kib": summarize(pss_vals),
            }
            say(f"  rest {key} {side:<5s}: RSS={statistics.median(rss_vals)/1024:.2f} MiB  PSS={statistics.median(pss_vals)/1024:.2f} MiB")

    out = {
        "binary_size": {
            "blood": binary_sizes(blood_bin),
            "rust": binary_sizes(rust_bin),
        },
        "startup_ms": {
            "blood": summarize(start_ms["blood"]),
            "rust": summarize(start_ms["rust"]),
            "repeated_rounds": repeated,
        },
        "resting_memory": rest,
    }
    say(f"  binary size: blood={out['binary_size']['blood']['mib']} MiB (stripped {out['binary_size']['blood']['stripped_mib']} MiB), "
        f"rust={out['binary_size']['rust']['mib']} MiB (stripped {out['binary_size']['rust']['stripped_mib']} MiB)")
    say(f"  startup ms:  blood={out['startup_ms']['blood']['median']} ms [{out['startup_ms']['blood']['min']}..{out['startup_ms']['blood']['max']}], "
        f"rust={out['startup_ms']['rust']['median']} ms [{out['startup_ms']['rust']['min']}..{out['startup_ms']['rust']['max']}] (repeated={repeated})")
    return out


# ---------- Mode 3: Full Server Throughput, Latency & Peak RSS ----------

def run_server_benchmarks(
    loadgen: Path,
    blood_bin: Path,
    rust_bin: Path,
    layout: dict,
    jwks_path: Path,
    jwt_token: str,
    cores_list: list[int],
    rounds: int,
    warmup: float,
    duration: float,
    workloads_filter: list[str] | None = None,
) -> dict:
    specs = workload_specs(jwt_token)
    selected = list(specs.keys()) if workloads_filter is None else workloads_filter
    results: dict = {"workloads": {}, "stream": {}, "repeated_rounds": 0, "disturbed_kept": 0}
    total_repeated = 0
    total_disturbed_kept = 0

    for cores in cores_list:
        cpus = layout["server_1"] if cores == 1 else layout["server_4"]
        actual_cores = len(cpus)
        ckey = f"{actual_cores}c"
        if ckey in results["workloads"]:
            say(f"\n[skipping duplicate {ckey} server benchmark on {layout['physical_cores']}-core host]")
            continue
        if actual_cores != cores:
            say(f"\n[WARNING: requested {cores}c but host layout provides {actual_cores} server core(s) {cpus}; running both Blood and Rust with {actual_cores} worker(s)]")
        results["workloads"][ckey] = {}
        for wname in selected:
            spec = specs[wname]
            results["workloads"][ckey][wname] = {}
            for conns in CONCURRENCIES:
                say(f"\n--- {ckey} | {wname} | c={conns} ({rounds} alternating rounds) ---")
                raw: dict[str, list[dict]] = {"blood": [], "rust": []}
                cell_repeated = 0
                cell_disturbed_kept = 0
                for r in range(rounds):
                    for side, binary in (("blood", blood_bin), ("rust", rust_bin)):
                        chosen = None
                        for attempt in range(6):
                            rec, disturbed = measure_one_server_cell(
                                loadgen, side, binary, spec, cores, conns, warmup, duration, layout, jwks_path,
                            )
                            if disturbed and attempt < 5:
                                cell_repeated += 1
                                total_repeated += 1
                                say(f"  [disturbed r={r+1} {side} ext_srv={rec['ext_srv_cores']} ext_tot={rec['ext_total_cores']}, retrying]")
                                time.sleep(1.0)
                                continue
                            if disturbed:
                                cell_disturbed_kept += 1
                                total_disturbed_kept += 1
                                say(f"  [WARNING: keeping disturbed r={r+1} {side} after 5 retries (ext_srv={rec['ext_srv_cores']} ext_tot={rec['ext_total_cores']})]")
                            chosen = rec
                            break
                        assert chosen is not None
                        raw[side].append(chosen)
                        say(
                            f"  r={r+1} {side:<5s}: {chosen['rps']:>9.1f} req/s | "
                            f"p50={chosen['p50_us']:>7.1f}us p95={chosen['p95_us']:>7.1f}us p99={chosen['p99_us']:>8.1f}us | "
                            f"rss={chosen['peak_rss_kib']/1024:>5.1f}MiB | "
                            f"cpu srv={chosen['server_cpu_pct']:>5.1f}% gen={chosen['loadgen_cpu_pct']:>5.1f}%"
                        )

                cell_summary = {"repeated_rounds": cell_repeated, "disturbed_kept": cell_disturbed_kept}
                for side in ("blood", "rust"):
                    rows = raw[side]
                    cell_summary[side] = {
                        "rps": summarize([x["rps"] for x in rows]),
                        "p50_us": summarize([x["p50_us"] for x in rows]),
                        "p95_us": summarize([x["p95_us"] for x in rows]),
                        "p99_us": summarize([x["p99_us"] for x in rows]),
                        "peak_rss_kib": summarize([float(x["peak_rss_kib"]) for x in rows]),
                        "peak_pss_kib": summarize([float(x["peak_pss_kib"]) for x in rows]),
                        "server_cpu_pct": summarize([x["server_cpu_pct"] for x in rows]),
                        "loadgen_cpu_pct": summarize([x["loadgen_cpu_pct"] for x in rows]),
                        "rounds": rows,
                    }
                results["workloads"][ckey][wname][str(conns)] = cell_summary

        # Streamed answer (SSE)
        say(f"\n--- {ckey} | stream (POST /watch, 2000 events x 10 streams, {rounds} alternating rounds) ---")
        sraw: dict[str, list[dict]] = {"blood": [], "rust": []}
        s_repeated = 0
        s_disturbed_kept = 0
        for r in range(rounds):
            for side, binary in (("blood", blood_bin), ("rust", rust_bin)):
                chosen = None
                for attempt in range(6):
                    rec, disturbed = measure_one_stream_cell(loadgen, side, binary, cores, 10, 2000, layout)
                    if disturbed and attempt < 5:
                        s_repeated += 1
                        total_repeated += 1
                        say(f"  [disturbed stream r={r+1} {side}, retrying]")
                        time.sleep(1.0)
                        continue
                    if disturbed:
                        s_disturbed_kept += 1
                        total_disturbed_kept += 1
                        say(f"  [WARNING: keeping disturbed stream r={r+1} {side} after 5 retries]")
                    chosen = rec
                    break
                assert chosen is not None
                sraw[side].append(chosen)
                say(
                    f"  r={r+1} {side:<5s}: ttfe_p50={chosen['ttfe_p50_us']:>6.1f}us p95={chosen['ttfe_p95_us']:>6.1f}us p99={chosen['ttfe_p99_us']:>6.1f}us | "
                    f"{chosen['events_per_sec']:>9.0f} ev/s | rss={chosen['peak_rss_kib']/1024:>5.1f}MiB"
                )
        s_summary = {
            "repeated_rounds": s_repeated,
            "disturbed_kept": s_disturbed_kept,
            "events_per_stream": 2000,
            "streams_per_round": 10,
        }
        for side in ("blood", "rust"):
            rows = sraw[side]
            s_summary[side] = {
                "ttfe_p50_us": summarize([x["ttfe_p50_us"] for x in rows]),
                "ttfe_p95_us": summarize([x["ttfe_p95_us"] for x in rows]),
                "ttfe_p99_us": summarize([x["ttfe_p99_us"] for x in rows]),
                "events_per_sec": summarize([x["events_per_sec"] for x in rows]),
                "peak_rss_kib": summarize([float(x["peak_rss_kib"]) for x in rows]),
                "peak_pss_kib": summarize([float(x["peak_pss_kib"]) for x in rows]),
                "rounds": rows,
            }
        results["stream"][ckey] = s_summary

    results["repeated_rounds"] = total_repeated
    results["disturbed_kept"] = total_disturbed_kept
    return results


# ---------- Mode 4: 10-Minute Steady Load Memory Soak ----------

def run_steady_memory(
    loadgen: Path,
    blood_bin: Path,
    rust_bin: Path,
    layout: dict,
    minutes: float,
    jwt_token: str,
) -> dict:
    say(f"\n=== Steady load memory soak ({minutes:.1f} min per server, 1 core, 64 conns, validated POST /cities) ===")
    spec = workload_specs(jwt_token)["write"]
    duration = minutes * 60.0
    out = {"duration_sec": duration, "workload": "write", "cores": 1, "conns": 64}

    for side, binary in (("blood", blood_bin), ("rust", rust_bin)):
        say(f"  starting {side} steady load for {duration:.0f}s ...")
        srv = start_server(side, binary, spec["mode"], 1, layout, None)
        try:
            time.sleep(1.0)
            rest_rss, rest_pss = sum_rss_pss_kib(srv.pids)
            sampler = MemorySampler(pids=srv.pids, interval=5.0)
            sampler.start()

            cmd = loadgen_cmd(loadgen, srv.port, spec, 64, 5.0, duration, layout, steady=True, min_reqs=100)
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            sampler.stop()
            end_rss, end_pss = sum_rss_pss_kib(srv.pids)

            lg = json.loads(res.stdout) if res.stdout.strip() else {"ok": False, "error_sample": res.stderr}
            if not lg.get("ok"):
                raise RuntimeError(f"steady load failed on {side}: {lg}")

            # Fit linear slope over samples after the first 60s warmup to separate steady growth from initial arena fill.
            steady_pts = [(t, r) for (t, r, _p) in sampler.samples if t >= min(60.0, duration * 0.2)]
            slope_kib_per_min = 0.0
            if len(steady_pts) >= 2:
                xs = [pt[0] / 60.0 for pt in steady_pts]
                ys = [float(pt[1]) for pt in steady_pts]
                mx = sum(xs) / len(xs)
                my = sum(ys) / len(ys)
                denom = sum((x - mx) ** 2 for x in xs)
                if denom > 0:
                    slope_kib_per_min = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom

            rss_at_60s = steady_pts[0][1] if steady_pts else rest_rss
            rss_at_end = steady_pts[-1][1] if steady_pts else end_rss
            growth_kib = rss_at_end - rss_at_60s
            keeps_growing = (slope_kib_per_min > 32.0 and growth_kib > 256)

            out[side] = {
                "requests": lg["requests"],
                "errors": lg["errors"],
                "rps": lg["rps"],
                "p50_us": lg["latency_us"]["p50"],
                "p99_us": lg["latency_us"]["p99"],
                "rest_rss_kib": rest_rss,
                "rss_after_60s_kib": rss_at_60s,
                "end_rss_kib": end_rss,
                "peak_rss_kib": max(rest_rss, end_rss, sampler.peak_rss_kib),
                "growth_after_60s_kib": growth_kib,
                "slope_kib_per_min": round(slope_kib_per_min, 2),
                "keeps_growing": keeps_growing,
                "samples": sampler.samples,
            }
            say(
                f"  {side:<5s} done: {lg['requests']} reqs ({lg['rps']:.0f} req/s), "
                f"rest={rest_rss/1024:.2f}MiB -> 60s={rss_at_60s/1024:.2f}MiB -> end={end_rss/1024:.2f}MiB "
                f"(peak={out[side]['peak_rss_kib']/1024:.2f}MiB, slope={slope_kib_per_min:+.1f} KiB/min, growing={keeps_growing})"
            )
        finally:
            srv.stop()
    return out

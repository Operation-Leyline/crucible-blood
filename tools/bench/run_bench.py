#!/usr/bin/env python3
"""Benchmarks the Blood Crucible server and CLI against the Rust reference.

Usage:
    python3 tools/bench/run_bench.py [--mode all|calibrate|start|server|steady|builds]
                                     [--rounds 5] [--cores 1,4] [--duration 3.0]
                                     [--steady-minutes 10] [--rust-repo PATH]
                                     [--out tools/bench/.work/results.json]

Generated code and binaries stay under tools/bench/.work/
(never modifying the read-only Rust checkout).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from bench_common import (
    HERE, REPO, WORK, reference, verify, mirror, put_if_changed, SERVER_CORES_1, SERVER_CORES_4,
    LOADGEN_CORES, CONCURRENCIES, BUILD_JOBS, say, get_blood_slot, detect_cpu_layout,
    rust_checkout_commit, machine_info, read_loadavg, read_cgroup_throttled_usec, read_proc_stat,
    clk_tck, proc_cpu_ticks, proc_rss_pss_kib, pids_in_pgid, sum_rss_pss_kib, MemorySampler,
    wait_for_quiet, pick_free_port, summarize, b64url, ensure_auth_fixtures,
)
from bench_servers import (
    run_blood, build_loadgen, generator_source_stamp, ensure_generator, prepare_blood_workspace,
    build_blood_bench_server, prepare_rust_overlay, build_rust_bench_server, RunningServer,
    start_server, workload_specs, loadgen_cmd, preflight_verify, measure_one_server_cell,
    measure_one_stream_cell,
)
from bench_modes import (
    run_calibration, binary_sizes, measure_startup_once, run_start_and_rest, run_server_benchmarks,
    run_steady_memory,
)
from bench_builds import (
    parse_cargo_finished_sec, run_timed_build, prepare_blood_service_build_dir,
    prepare_blood_cli_build_dir, prepare_rust_cli_build_dir, prepare_rust_service_build_dir,
    blood_build_env, run_build_benchmarks, measure_builds,
)

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", default="all", choices=["all", "calibrate", "start", "server", "stream", "steady", "builds"])
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--cores", default="1,4")
    parser.add_argument("--warmup", type=float, default=0.5)
    parser.add_argument("--duration", type=float, default=3.0)
    parser.add_argument("--steady-minutes", type=float, default=10.0)
    parser.add_argument("--workloads", default="", help="comma-separated subset of read,write,large,auth,refused")
    parser.add_argument("--no-rebuild", action="store_true", help="reuse already-built binaries in .work/bin")
    parser.add_argument("--rust-repo", default=str(reference.CHECKOUT))
    parser.add_argument("--out", default=str(WORK / "results.json"))
    args = parser.parse_args()

    rust_repo = Path(args.rust_repo).resolve()
    problem = reference.problem(rust_repo)
    if problem:
        say(f"WARNING: Rust reference check: {problem}")

    WORK.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = json.loads(out_path.read_text()) if out_path.is_file() else {}

    meta = machine_info(rust_repo)
    layout = meta["layout"]
    data["meta"] = meta
    say(f"machine: {meta['physical_cores']} physical cores ({meta['logical_cpus']} logical, cgroup={meta['cgroup_cpus']}), "
        f"RAM={meta['host_memory_gib']} GiB (cgroup={meta['cgroup_memory_gib']} GiB)")
    say(f"pinning: 1c={layout['server_1']}, 4c={layout['server_4']}, loadgen={layout['loadgen']}")

    cores_list = [int(c) for c in args.cores.split(",") if c.strip()]
    workloads_filter = [w.strip() for w in args.workloads.split(",") if w.strip()] or None

    loadgen = build_loadgen()
    jwks_path, jwt_token = ensure_auth_fixtures()

    need_servers = args.mode in ("all", "start", "server", "stream", "steady")
    blood_bin = WORK / "bin/blood_bench_server"
    rust_bin = WORK / "bin/rust_bench_server"
    if need_servers and not (args.no_rebuild and blood_bin.is_file() and rust_bin.is_file()):
        blood_bin = build_blood_bench_server(rust_repo)
        rust_bin = build_rust_bench_server(rust_repo)

    if need_servers:
        preflight_verify(loadgen, blood_bin, rust_bin, layout, jwks_path, jwt_token)

    def save() -> None:
        out_path.write_text(json.dumps(data, indent=2))

    if args.mode in ("all", "calibrate"):
        data["calibrate"] = run_calibration(loadgen, layout)
        save()
    if args.mode in ("all", "start"):
        data["start"] = run_start_and_rest(blood_bin, rust_bin, layout, args.rounds)
        save()
    if args.mode in ("all", "server", "stream"):
        wfilt = [] if args.mode == "stream" else workloads_filter
        srv_res = run_server_benchmarks(
            loadgen, blood_bin, rust_bin, layout, jwks_path, jwt_token,
            cores_list, args.rounds, args.warmup, args.duration, wfilt,
        )
        prev = data.setdefault("server", {"workloads": {}, "stream": {}, "repeated_rounds": 0, "disturbed_kept": 0})
        for ckey, wmap in srv_res["workloads"].items():
            prev.setdefault("workloads", {}).setdefault(ckey, {}).update(wmap)
        for ckey, sdata in srv_res["stream"].items():
            prev.setdefault("stream", {})[ckey] = sdata
        prev["repeated_rounds"] = sum(
            cell.get("repeated_rounds", 0)
            for wmap in prev["workloads"].values()
            for cmap in wmap.values()
            for cell in cmap.values()
        ) + sum(s.get("repeated_rounds", 0) for s in prev["stream"].values())
        prev["disturbed_kept"] = sum(
            cell.get("disturbed_kept", 0)
            for wmap in prev["workloads"].values()
            for cmap in wmap.values()
            for cell in cmap.values()
        ) + sum(s.get("disturbed_kept", 0) for s in prev["stream"].values())
        save()
    if args.mode in ("all", "steady"):
        data["steady"] = run_steady_memory(loadgen, blood_bin, rust_bin, layout, args.steady_minutes, jwt_token)
        save()
    if args.mode in ("all", "builds"):
        def save_builds(partial):
            data["builds"] = partial
            save()
        data["builds"] = run_build_benchmarks(rust_repo, args.rounds, on_progress=save_builds)
        save()

    say(f"\nresults written to {out_path}")


if __name__ == "__main__":
    main()

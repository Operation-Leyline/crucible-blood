"""Clean and incremental build-time and memory measurements."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from bench_common import (
    BUILD_JOBS,
    REPO,
    WORK,
    clk_tck,
    get_blood_slot,
    mirror,
    pids_in_pgid,
    put_if_changed,
    read_loadavg,
    read_proc_stat,
    say,
    sum_rss_pss_kib,
    summarize,
    verify,
)
from bench_modes import binary_sizes
from bench_servers import ensure_generator, run_blood

# ---------- Mode 5: Build Time & Peak Memory (Clean & 1-line Handler Edit) ----------

def parse_cargo_finished_sec(stderr: str) -> float | None:
    """Extracts Cargo's own `Finished ... target(s) in ...` duration in seconds."""
    m = re.search(r"Finished\s+.*?target\(s\)\s+in\s+(?:(\d+)m\s+)?(\d+(?:\.\d+)?)s", stderr)
    if not m:
        return None
    mins = int(m.group(1)) if m.group(1) else 0
    return round(mins * 60.0 + float(m.group(2)), 3)


def run_timed_build(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    wait_for_exes: tuple[str, ...] = (),
) -> dict:
    """Runs a build command in its own process group and tracks wall time, exact CPU time, and tree peak RSS."""
    t_submit = time.monotonic()
    with tempfile.TemporaryFile("w+") as out_f, tempfile.TemporaryFile("w+") as err_f:
        p = subprocess.Popen(
            cmd, cwd=cwd, env=env,
            stdout=out_f, stderr=err_f, text=True,
            start_new_session=True,
        )
        pgid = p.pid

        # Wait until the real compiler/cargo binary actually starts (ignoring blood-slot/cargo-queue
        # bash/env wrappers) so queue wait time never pollutes wall_sec or load measurements.
        # Use os.wait4(WNOHANG) rather than p.poll() so an early exit is reaped exactly once.
        t_start = t_submit
        reaped = False
        status = 0
        rusage = None
        if wait_for_exes:
            started = False
            while True:
                wpid, st, ru = os.wait4(p.pid, os.WNOHANG)
                if wpid == p.pid:
                    status, rusage = st, ru
                    reaped = True
                    break
                for pid in pids_in_pgid(pgid):
                    try:
                        exe_name = os.path.basename(os.path.realpath(f"/proc/{pid}/exe"))
                        if exe_name in wait_for_exes:
                            t_start = time.monotonic()
                            started = True
                            break
                    except OSError:
                        continue
                if started:
                    break
                time.sleep(0.01)

        load_before = read_loadavg()[0]
        stat0 = read_proc_stat()
        peak_rss_kib = 0
        peak_pss_kib = 0
        while not reaped:
            wpid, st, ru = os.wait4(p.pid, os.WNOHANG)
            if wpid == p.pid:
                status, rusage = st, ru
                reaped = True
                break
            pids = pids_in_pgid(pgid)
            if pids:
                r, ps = sum_rss_pss_kib(pids)
                if r > peak_rss_kib:
                    peak_rss_kib = r
                if ps > peak_pss_kib:
                    peak_pss_kib = ps
            time.sleep(0.02)
        assert rusage is not None

        t_end = time.monotonic()
        stat1 = read_proc_stat()
        load_after = read_loadavg()[0]
        p.returncode = os.waitstatus_to_exitcode(status)
        out_f.seek(0)
        err_f.seek(0)
        stdout = out_f.read()
        stderr = err_f.read()

        if p.returncode != 0:
            raise RuntimeError(f"build failed ({p.returncode}): {' '.join(cmd)}\n{(stdout + stderr)[-4000:]}")

        wall = max(t_end - t_start, 0.001)
        queue_wait = max(0.0, t_start - t_submit)
        build_cpu_sec = round(rusage.ru_utime + rusage.ru_stime, 2)
        hz = clk_tck()
        sys_busy_sec = (stat1["cpu"][0] - stat0["cpu"][0]) / hz
        ext_total_cores = max(0.0, (sys_busy_sec - build_cpu_sec) / wall)
        cargo_sec = parse_cargo_finished_sec(stderr)
        return {
            "wall_sec": round(wall, 3),
            "cargo_reported_sec": cargo_sec,
            "cpu_sec": build_cpu_sec,
            "queue_wait_sec": round(queue_wait, 2),
            "peak_rss_kib": peak_rss_kib,
            "peak_pss_kib": peak_pss_kib,
            "peak_rss_mib": round(peak_rss_kib / 1024.0, 1),
            "load_before": load_before,
            "load_after": load_after,
            "ext_total_cores": round(ext_total_cores, 2),
        }


def prepare_blood_service_build_dir(rust_repo: Path, dst: Path) -> Path:
    """Prepare a clean e2e/weather_service workspace and fetch any missing packages."""
    driver = ensure_generator()
    gen_dir = driver.parent
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)

    # Generate weather, shop, runner_service (exact deps of e2e/weather_service).
    for pkg_name, model_rel, opts in (
        ("weather", "tests/models/weather", ["mcp", "explorer"]),
        ("shop", "e2e/weather-service/versioned", ["mcp"]),
        ("runner_service", "tests/models/runner-channel", []),
    ):
        out = WORK / "out" / f"build_{pkg_name}"
        shutil.rmtree(out, ignore_errors=True)
        ok, said = verify.generate(str(gen_dir), "server", str(rust_repo / model_rel), str(out), opts)
        if not ok:
            raise SystemExit(f"generate {pkg_name} failed: {said}")
        src_file = out / "crucible_service.blood"
        text = src_file.read_text()
        root_ns = re.search(r"(?m)^namespace ([\w.]+)$", text).group(1)
        put_if_changed(src_file, verify.renamed(text, root_ns, pkg_name))
        put_if_changed(out / "package.blood", verify.manifest(pkg_name, verify.SERVER_CAPS, verify.SERVER_DEPS))
        shutil.rmtree(out / "snippets", ignore_errors=True)
        mirror(out, dst / "gen" / pkg_name)

    mirror(REPO / "runtime", dst / "runtime", lambda rel: rel.endswith("_tests.blood"))
    for folder in ("ir", "lang", "revision"):
        mirror(REPO / "compiler" / folder, dst / "compiler" / folder, lambda rel: rel.endswith("_tests.blood"))
    mirror(REPO / "tools/host_support", dst / "tools/host_support")
    for pkg in ("hosting", "weather_service"):
        mirror(REPO / "e2e" / pkg, dst / "e2e" / pkg)

    root_ws = (REPO / "workspace.blood").read_text()
    ws_text = re.sub(
        r"(?s)members: \[.*?\]",
        'members: [\n        "compiler/*"\n        "runtime/*"\n        "tools/host_support"\n        "gen/*"\n        "e2e/*"\n    ]',
        root_ws,
        count=1,
    )
    put_if_changed(dst / "workspace.blood", ws_text)
    shutil.copy(REPO / "package.lock", dst / "package.lock")
    run_blood(dst, "pkg", "fetch")
    run_blood(dst, "pkg", "lock")
    return dst


def prepare_blood_cli_build_dir(dst: Path) -> Path:
    """Clean workspace copy of crucible-blood CLI with pre-fetched pkgs."""
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)
    for folder in ("compiler", "codegen", "runtime", "apps", "tools/sdk_release", "tools/host_support"):
        shutil.copytree(REPO / folder, dst / folder)
    shutil.copy(REPO / "workspace.blood", dst / "workspace.blood")
    shutil.copy(REPO / "package.lock", dst / "package.lock")
    run_blood(dst, "pkg", "fetch")
    return dst


def prepare_rust_cli_build_dir(rust_repo: Path, dst: Path) -> Path:
    """Overlay copy of Rust crucible for CLI builds (never writes to rust_repo)."""
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "crates").mkdir()
    for entry in os.listdir(rust_repo / "crates"):
        src_entry = rust_repo / "crates" / entry
        dst_entry = dst / "crates" / entry
        if entry == "crucible-cli":
            shutil.copytree(src_entry, dst_entry)
        else:
            os.symlink(src_entry, dst_entry)
    for entry in ("tests", "docs", "LICENSE", "README.md"):
        if (rust_repo / entry).exists():
            os.symlink(rust_repo / entry, dst / entry)
    for entry in ("Cargo.toml", "Cargo.lock"):
        shutil.copy(rust_repo / entry, dst / entry)
    return dst


def prepare_rust_service_build_dir(rust_repo: Path, dst: Path) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)
    for entry in ("crates", "tests", "docs", "LICENSE", "README.md"):
        if (rust_repo / entry).exists():
            os.symlink(rust_repo / entry, dst / entry)
    for entry in ("Cargo.toml", "Cargo.lock"):
        shutil.copy(rust_repo / entry, dst / entry)
    e2e_src = rust_repo / "e2e"
    e2e_dst = dst / "e2e"
    for folder, names, files in os.walk(e2e_src):
        names[:] = [n for n in names if n not in ("target", "node_modules", "generated")]
        for fname in files:
            p = Path(folder) / fname
            put_if_changed(e2e_dst / p.relative_to(e2e_src), p.read_bytes())
    return dst


def blood_build_env(store: Path, *, clean: bool) -> dict[str, str]:
    """Only the incremental rounds reuse the last clean build's store."""
    env = {**os.environ, "BLOOD_JOBS": str(BUILD_JOBS), "BLOOD_DB": str(store)}
    if clean:
        if store.exists():
            shutil.rmtree(store)
        env["BLOOD_OBJ_CACHE"] = "0"
    return env


def run_build_benchmarks(rust_repo: Path, rounds: int, on_progress=None) -> dict:
    # Use a private store so a clean round cannot reuse the previous build.
    with tempfile.TemporaryDirectory(prefix="crucible-bench-") as scratch:
        return measure_builds(rust_repo, rounds, Path(scratch) / "store", on_progress)


def measure_builds(rust_repo: Path, rounds: int, store: Path, on_progress) -> dict:
    say(f"\n=== Build time & peak memory (release, jobs={BUILD_JOBS}, {rounds} alternating rounds) ===")
    slot = get_blood_slot()
    build_root = WORK / "builds"
    shutil.rmtree(build_root, ignore_errors=True)
    build_root.mkdir(parents=True, exist_ok=True)

    results: dict = {"jobs": BUILD_JOBS, "rounds": rounds}
    rust_env = {**os.environ, "CARGO_BUILD_JOBS": str(BUILD_JOBS), "RUSTC_WRAPPER": ""}
    rust_env.pop("CARGO_TARGET_DIR", None)

    def summarize_builds(rows: list[dict]) -> dict:
        return {
            "wall_sec": summarize([r["wall_sec"] for r in rows]),
            "cpu_sec": summarize([r["cpu_sec"] for r in rows]),
            "peak_rss_mib": summarize([r["peak_rss_mib"] for r in rows]),
            "peak_pss_mib": summarize([round(r["peak_pss_kib"] / 1024.0, 1) for r in rows]),
            "rounds": rows,
        }

    # --- 1. Service clean builds (alternating A B A B); keep the last round's workspace for incremental ---
    say("\n--- Weather service: clean release build ---")
    svc_clean = {"blood": [], "rust": []}
    b_inc_dir = build_root / "blood_svc_clean"
    r_inc_dir = build_root / "rust_svc_clean"
    b_inc_out = build_root / "blood_svc_bin"
    for r in range(rounds):
        bdir = prepare_blood_service_build_dir(rust_repo, b_inc_dir)
        rec_b = run_timed_build(
            [*slot, "blood", "build", "--release", "weather_service.main", "-o", str(b_inc_out)],
            bdir, blood_build_env(store, clean=True), wait_for_exes=("blood",),
        )
        svc_clean["blood"].append(rec_b)
        say(f"  clean svc r={r+1} blood: {rec_b['wall_sec']:.2f}s cpu={rec_b['cpu_sec']:.1f}s (wait={rec_b['queue_wait_sec']:.1f}s)  peak_rss={rec_b['peak_rss_mib']:.0f} MiB  load={rec_b['load_before']:.1f}->{rec_b['load_after']:.1f}")
        if r < rounds - 1:
            shutil.rmtree(bdir, ignore_errors=True)
            b_inc_out.unlink(missing_ok=True)

        rdir = prepare_rust_service_build_dir(rust_repo, r_inc_dir)
        rec_r = run_timed_build(
            ["cargo", "build", "--release", "--locked", "--offline", "-p", "weather-service", "--bin", "weather-service"],
            rdir / "e2e", rust_env, wait_for_exes=("cargo", "rustup"),
        )
        svc_clean["rust"].append(rec_r)
        say(f"  clean svc r={r+1} rust : {rec_r['wall_sec']:.2f}s (cargo={rec_r['cargo_reported_sec']}s) cpu={rec_r['cpu_sec']:.1f}s (wait={rec_r['queue_wait_sec']:.1f}s)  peak_rss={rec_r['peak_rss_mib']:.0f} MiB  load={rec_r['load_before']:.1f}->{rec_r['load_after']:.1f}")
        if r < rounds - 1:
            shutil.rmtree(rdir, ignore_errors=True)

    results["service_clean"] = {s: summarize_builds(svc_clean[s]) for s in ("blood", "rust")}
    if on_progress:
        on_progress(results)

    # --- 2. Service 1-line handler edit builds (alternating A B A B, reusing warm workspace from round N) ---
    say("\n--- Weather service: 1-line handler edit release build ---")
    b_handler = b_inc_dir / "e2e/weather_service/operations.blood"
    r_handler = r_inc_dir / "e2e/weather-service/src/operations/city/get_city.rs"
    b_orig = b_handler.read_text()
    r_orig = r_handler.read_text()
    svc_needle = '"req-from-server"'
    if svc_needle not in b_orig or svc_needle not in r_orig:
        raise RuntimeError(f"expected handler needle {svc_needle} not found in weather service sources")

    svc_inc = {"blood": [], "rust": []}
    edit_seq = 0
    for r in range(rounds):
        edit_seq += 1
        b_handler.write_text(b_orig.replace('"req-from-server"', f'"req-from-server-e{edit_seq}"', 1))
        rec_b = run_timed_build(
            [*slot, "blood", "build", "--release", "weather_service.main", "-o", str(b_inc_out)],
            b_inc_dir, blood_build_env(store, clean=False), wait_for_exes=("blood",),
        )
        svc_inc["blood"].append(rec_b)
        say(f"  1-line svc r={r+1} blood: {rec_b['wall_sec']:.2f}s cpu={rec_b['cpu_sec']:.1f}s (wait={rec_b['queue_wait_sec']:.1f}s)  peak_rss={rec_b['peak_rss_mib']:.0f} MiB  load={rec_b['load_before']:.1f}->{rec_b['load_after']:.1f}")

        edit_seq += 1
        r_handler.write_text(r_orig.replace('"req-from-server"', f'"req-from-server-e{edit_seq}"', 1))
        rec_r = run_timed_build(
            ["cargo", "build", "--release", "--locked", "--offline", "-p", "weather-service", "--bin", "weather-service"],
            r_inc_dir / "e2e", rust_env, wait_for_exes=("cargo", "rustup"),
        )
        svc_inc["rust"].append(rec_r)
        say(f"  1-line svc r={r+1} rust : {rec_r['wall_sec']:.2f}s (cargo={rec_r['cargo_reported_sec']}s) cpu={rec_r['cpu_sec']:.1f}s (wait={rec_r['queue_wait_sec']:.1f}s)  peak_rss={rec_r['peak_rss_mib']:.0f} MiB  load={rec_r['load_before']:.1f}->{rec_r['load_after']:.1f}")

    results["service_incremental"] = {s: summarize_builds(svc_inc[s]) for s in ("blood", "rust")}
    shutil.rmtree(b_inc_dir, ignore_errors=True)
    shutil.rmtree(r_inc_dir, ignore_errors=True)
    b_inc_out.unlink(missing_ok=True)
    if on_progress:
        on_progress(results)

    # --- 3. CLI clean builds (alternating A B A B); keep last round's workspace for incremental ---
    say("\n--- Crucible CLI: clean release build ---")
    cli_clean = {"blood": [], "rust": []}
    b_cli_dir = build_root / "blood_cli_clean"
    r_cli_dir = build_root / "rust_cli_clean"
    b_cli_out = build_root / "blood_cli_bin"
    for r in range(rounds):
        bdir = prepare_blood_cli_build_dir(b_cli_dir)
        rec_b = run_timed_build(
            [*slot, "blood", "build", "--release", "crucible.cli.main", "-o", str(b_cli_out)],
            bdir, blood_build_env(store, clean=True), wait_for_exes=("blood",),
        )
        if "cli_binary_size_blood" not in results:
            results["cli_binary_size_blood"] = binary_sizes(b_cli_out)
        cli_clean["blood"].append(rec_b)
        say(f"  clean cli r={r+1} blood: {rec_b['wall_sec']:.2f}s cpu={rec_b['cpu_sec']:.1f}s (wait={rec_b['queue_wait_sec']:.1f}s)  peak_rss={rec_b['peak_rss_mib']:.0f} MiB  load={rec_b['load_before']:.1f}->{rec_b['load_after']:.1f}")
        if r < rounds - 1:
            shutil.rmtree(bdir, ignore_errors=True)
            b_cli_out.unlink(missing_ok=True)

        rdir = prepare_rust_cli_build_dir(rust_repo, r_cli_dir)
        rec_r = run_timed_build(
            ["cargo", "build", "--release", "--locked", "--offline", "-p", "crucible-cli"],
            rdir, rust_env, wait_for_exes=("cargo", "rustup"),
        )
        if "cli_binary_size_rust" not in results:
            results["cli_binary_size_rust"] = binary_sizes(rdir / "target/release/crucible")
        cli_clean["rust"].append(rec_r)
        say(f"  clean cli r={r+1} rust : {rec_r['wall_sec']:.2f}s (cargo={rec_r['cargo_reported_sec']}s) cpu={rec_r['cpu_sec']:.1f}s (wait={rec_r['queue_wait_sec']:.1f}s)  peak_rss={rec_r['peak_rss_mib']:.0f} MiB  load={rec_r['load_before']:.1f}->{rec_r['load_after']:.1f}")
        if r < rounds - 1:
            shutil.rmtree(rdir, ignore_errors=True)

    results["cli_clean"] = {s: summarize_builds(cli_clean[s]) for s in ("blood", "rust")}
    if on_progress:
        on_progress(results)

    # --- 4. CLI 1-line edit builds (alternating A B A B, reusing warm workspace from round N) ---
    say("\n--- Crucible CLI: 1-line edit release build ---")
    b_cli_file = b_cli_dir / "apps/cli/cli.blood"
    r_cli_file = r_cli_dir / "crates/crucible-cli/src/main.rs"
    b_cli_orig = b_cli_file.read_text()
    r_cli_orig = r_cli_file.read_text()

    cli_inc = {"blood": [], "rust": []}
    b_needle = '.Version => return .Answer(done("crucible ${crucible.revision.display_version()}\\n")),'
    r_needle = 'Some(revision) => format!("{} ({revision})", env!("CARGO_PKG_VERSION")),'
    if b_needle not in b_cli_orig or r_needle not in r_cli_orig:
        raise RuntimeError("expected version handler line not found in CLI source")
    for r in range(rounds):
        edit_seq += 1
        b_cli_file.write_text(b_cli_orig.replace(
            b_needle,
            f'.Version => return .Answer(done("crucible ${{crucible.revision.display_version()}}-e{edit_seq}\\n")),',
            1,
        ))
        rec_b = run_timed_build(
            [*slot, "blood", "build", "--release", "crucible.cli.main", "-o", str(b_cli_out)],
            b_cli_dir, blood_build_env(store, clean=False), wait_for_exes=("blood",),
        )
        cli_inc["blood"].append(rec_b)
        say(f"  1-line cli r={r+1} blood: {rec_b['wall_sec']:.2f}s cpu={rec_b['cpu_sec']:.1f}s (wait={rec_b['queue_wait_sec']:.1f}s)  peak_rss={rec_b['peak_rss_mib']:.0f} MiB  load={rec_b['load_before']:.1f}->{rec_b['load_after']:.1f}")

        edit_seq += 1
        r_cli_file.write_text(r_cli_orig.replace(
            r_needle,
            f'Some(revision) => format!("{{}} ({{revision}}-e{edit_seq})", env!("CARGO_PKG_VERSION")),',
            1,
        ))
        rec_r = run_timed_build(
            ["cargo", "build", "--release", "--locked", "--offline", "-p", "crucible-cli"],
            r_cli_dir, rust_env, wait_for_exes=("cargo", "rustup"),
        )
        cli_inc["rust"].append(rec_r)
        say(f"  1-line cli r={r+1} rust : {rec_r['wall_sec']:.2f}s (cargo={rec_r['cargo_reported_sec']}s) cpu={rec_r['cpu_sec']:.1f}s (wait={rec_r['queue_wait_sec']:.1f}s)  peak_rss={rec_r['peak_rss_mib']:.0f} MiB  load={rec_r['load_before']:.1f}->{rec_r['load_after']:.1f}")

    results["cli_incremental"] = {s: summarize_builds(cli_inc[s]) for s in ("blood", "rust")}
    shutil.rmtree(build_root, ignore_errors=True)
    return results

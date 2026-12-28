"""Building and running the load generator and benchmark servers, and measuring one cell."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

from bench_common import (
    BUILD_JOBS,
    HERE,
    MemorySampler,
    REPO,
    WORK,
    clk_tck,
    get_blood_slot,
    mirror,
    pick_free_port,
    proc_cpu_ticks,
    put_if_changed,
    read_cgroup_throttled_usec,
    read_loadavg,
    read_proc_stat,
    say,
    sum_rss_pss_kib,
    verify,
    wait_for_quiet,
)

# ---------- Building Loadgen & Benchmark Servers ----------

def run_blood(cwd: Path, *args: str, env_extra: dict[str, str] | None = None) -> str:
    env = {**os.environ, **(env_extra or {})}
    cmd = [*get_blood_slot(), "blood", *args]
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"command failed ({res.returncode}): {' '.join(cmd)}\n{(res.stdout + res.stderr)[-6000:]}")
    return res.stdout + res.stderr


def build_loadgen() -> Path:
    src = HERE / "loadgen.c"
    out = WORK / "bin/loadgen"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    say("compiling tools/bench/loadgen.c ...")
    subprocess.run(
        ["clang", "-O3", "-Wall", "-Wextra", "-pthread", "-o", str(out), str(src)],
        check=True,
    )
    return out


def generator_source_stamp() -> str:
    """SHA-256 digest of every source file that `verify.prepare` copies into the codegen driver."""
    h = hashlib.sha256()
    for folder in ("compiler", "codegen", "runtime", "apps/cli", "tools/sdk_release", "tools/host_support"):
        root = REPO / folder
        for fdir, names, files in os.walk(root):
            names[:] = sorted(n for n in names if n != "e2e")
            for fname in sorted(files):
                if fname.endswith("_tests.blood"):
                    continue
                p = Path(fdir) / fname
                h.update(str(p.relative_to(REPO)).encode())
                h.update(b"\0")
                h.update(p.read_bytes())
                h.update(b"\0")
    for rel in ("workspace.blood", "package.lock", "codegen/blood/e2e/driver.blood.txt"):
        p = REPO / rel
        if p.is_file():
            h.update(rel.encode())
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def ensure_generator() -> Path:
    """Builds the Blood codegen driver once (cached by source digest)."""
    gen_dir = WORK / "gen"
    stamp = generator_source_stamp()
    stamp_file = gen_dir / "stamp"
    driver = gen_dir / "driver"
    if driver.is_file() and stamp_file.is_file() and stamp_file.read_text() == stamp:
        return driver
    say("building Blood codegen driver ...")
    shutil.rmtree(gen_dir, ignore_errors=True)
    gen_dir.mkdir(parents=True, exist_ok=True)
    verify.prepare(str(gen_dir))
    run_blood(gen_dir, "pkg", "fetch")
    run_blood(gen_dir, "pkg", "lock")
    run_blood(gen_dir, "build", "--dev", "crucible.cli.main", "-o", str(driver),
              env_extra={"BLOOD_JOBS": str(BUILD_JOBS)})
    stamp_file.write_text(stamp)
    return driver


def prepare_blood_workspace(rust_repo: Path) -> Path:
    """Prepares WORK/blood with generated weather+streams, runtime, and bench_server."""
    driver = ensure_generator()
    gen_dir = driver.parent
    work = WORK / "blood"
    work.mkdir(parents=True, exist_ok=True)

    for pkg_name, model_rel, opts in (
        ("weather", "tests/models/weather", ["mcp", "explorer"]),
        ("streams", "tests/models/versioned-stream", []),
    ):
        out = WORK / "out" / pkg_name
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
        mirror(out, work / "gen" / pkg_name)

    mirror(REPO / "runtime", work / "runtime", lambda rel: rel.endswith("_tests.blood"))
    for folder in ("ir", "lang", "revision"):
        mirror(REPO / "compiler" / folder, work / "compiler" / folder, lambda rel: rel.endswith("_tests.blood"))
    mirror(REPO / "tools/host_support", work / "tools/host_support")

    # Copy bench_server Blood source and synthesize its package.blood inside WORK/blood.
    mirror(HERE / "blood_src", work / "bench_server")
    bench_pkg = (
        'Package {\n'
        '    name: "bench_server"\n'
        '    version: "0.1.0"\n'
        '    entry: "bench_server.main"\n'
        '    caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]\n'
        '    deps: [\n'
        '        Dep { name: "crucible.auth", caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }\n'
        '        Dep { name: "crucible.compat", caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }\n'
        '        Dep { name: "crucible.compat_pure" }\n'
        '        Dep { name: "crucible.server", caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }\n'
        '        Dep { name: "crucible.wire" }\n'
        '        Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }\n'
        '        Dep { name: "weather", caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }\n'
        '        Dep { name: "streams", caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }\n'
        '    ]\n'
        '}\n'
    )
    put_if_changed(work / "bench_server/package.blood", bench_pkg)

    root_ws = (REPO / "workspace.blood").read_text()
    ws_text = re.sub(
        r"(?s)members: \[.*?\]",
        'members: [\n        "compiler/*"\n        "runtime/*"\n        "tools/host_support"\n        "gen/*"\n        "bench_server"\n    ]',
        root_ws,
        count=1,
    )
    put_if_changed(work / "workspace.blood", ws_text)
    put_if_changed(work / "package.lock", (REPO / "package.lock").read_bytes())
    run_blood(work, "pkg", "fetch")
    run_blood(work, "pkg", "lock")
    return work


def build_blood_bench_server(rust_repo: Path) -> Path:
    work = prepare_blood_workspace(rust_repo)
    out = WORK / "bin/blood_bench_server"
    out.parent.mkdir(parents=True, exist_ok=True)
    say("building Blood bench_server (--release) ...")
    run_blood(
        work, "build", "--release", "bench_server.main", "-o", str(out),
        env_extra={"BLOOD_JOBS": str(BUILD_JOBS)},
    )
    return out


def prepare_rust_overlay(rust_repo: Path) -> Path:
    """Prepares WORK/rust overlay (symlinking read-only Rust repo, copying e2e/)."""
    work = WORK / "rust"
    work.mkdir(parents=True, exist_ok=True)
    for entry in ("crates", "tests", "docs", "LICENSE", "README.md"):
        link = work / entry
        target = rust_repo / entry
        if link.is_symlink() and Path(os.readlink(link)) != target:
            link.unlink()
            shutil.rmtree(work / "e2e/target", ignore_errors=True)
        if not link.exists():
            os.symlink(target, link)
    for entry in ("Cargo.toml", "Cargo.lock"):
        put_if_changed(work / entry, (rust_repo / entry).read_bytes())

    e2e_src = rust_repo / "e2e"
    e2e_dst = work / "e2e"
    for folder, names, files in os.walk(e2e_src):
        names[:] = [n for n in names if n not in ("target", "node_modules", "generated")]
        for fname in files:
            p = Path(folder) / fname
            rel = p.relative_to(e2e_src)
            put_if_changed(e2e_dst / rel, p.read_bytes())

    put_if_changed(e2e_dst / "weather-service/examples/bench_server.rs", (HERE / "rust_server.rs").read_bytes())
    return work


def build_rust_bench_server(rust_repo: Path) -> Path:
    work = prepare_rust_overlay(rust_repo)
    say("building Rust bench_server (--release) ...")
    env = {**os.environ, "CARGO_BUILD_JOBS": str(BUILD_JOBS)}
    env.pop("CARGO_TARGET_DIR", None)
    subprocess.run(
        ["cargo", "build", "--release", "--locked", "-p", "weather-service", "--example", "bench_server"],
        cwd=work / "e2e",
        env=env,
        check=True,
    )
    bin_path = work / "e2e/target/release/examples/bench_server"
    out = WORK / "bin/rust_bench_server"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bin_path, out)
    return out


# ---------- Server Process Management ----------

class RunningServer:
    def __init__(self, procs: list[subprocess.Popen], port: int, log_files: list):
        self.procs = procs
        self.port = port
        self.log_files = log_files

    @property
    def pids(self) -> list[int]:
        return [p.pid for p in self.procs]

    def total_cpu_ticks(self) -> int:
        return sum(proc_cpu_ticks(p.pid) for p in self.procs)

    def stop(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            alive = [p for p in self.procs if p.poll() is None]
            if not alive:
                break
            for p in alive:
                try:
                    os.killpg(p.pid, sig)
                except ProcessLookupError:
                    pass
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if all(p.poll() is not None for p in self.procs):
                    break
                time.sleep(0.02)
        for p in self.procs:
            try:
                p.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        for lf in self.log_files:
            try:
                lf.close()
            except OSError:
                pass


def start_server(
    side: str,
    binary: Path,
    mode: str,
    cores: int,
    layout: dict,
    jwks_path: Path | None = None,
) -> RunningServer:
    port = pick_free_port()
    addr = f"127.0.0.1:{port}"
    env = {**os.environ}
    if jwks_path is not None:
        env["BENCH_JWKS_FILE"] = str(jwks_path)

    procs: list[subprocess.Popen] = []
    log_files = []
    cpus = layout["server_1"] if cores == 1 else layout["server_4"]
    actual_workers = len(cpus)
    try:
        if side == "blood" and actual_workers > 1:
            for idx, cpu in enumerate(cpus):
                lf = open(WORK / f"srv-{side}-{mode}-{idx}.log", "w")
                log_files.append(lf)
                cmd = ["taskset", "-c", str(cpu), str(binary), mode, addr, "--reuseport"]
                p = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=lf, text=True,
                    start_new_session=True, env=env,
                )
                procs.append(p)
        else:
            cpu_list = ",".join(str(c) for c in cpus)
            if side == "rust":
                env["BENCH_WORKERS"] = str(actual_workers)
            lf = open(WORK / f"srv-{side}-{mode}.log", "w")
            log_files.append(lf)
            cmd = ["taskset", "-c", cpu_list, str(binary), mode, addr]
            p = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=lf, text=True,
                start_new_session=True, env=env,
            )
            procs.append(p)

        for idx, p in enumerate(procs):
            line = p.stdout.readline() if p.stdout else ""
            if not line.startswith("listening on "):
                log_path = WORK / (f"srv-{side}-{mode}-{idx}.log" if (side == "blood" and actual_workers > 1) else f"srv-{side}-{mode}.log")
                err = log_path.read_text()[-2000:] if log_path.is_file() else ""
                raise RuntimeError(f"{side} {mode} failed to start: {line!r}\n{err}")
        return RunningServer(procs, port, log_files)
    except Exception:
        RunningServer(procs, port, log_files).stop()
        raise


# ---------- Workloads Definition ----------

def workload_specs(jwt_token: str) -> dict[str, dict]:
    return {
        "read": {
            "label": "Small read (GET /cities/c-00000050)",
            "mode": "weather",
            "method": "GET",
            "path": "/cities/c-00000050",
            "headers": [],
            "body": None,
            "expect_status": 200,
            "expect_headers": ["content-type: application/json", "x-request-id: req-from-server"],
            "expect_contains": ['"id":"c-00000050"', '"name":"city-49"', '"population":49'],
            "expect_min_bytes": 90,
            "expect_max_bytes": 250,
            "expect_json_object": True,
        },
        "write": {
            "label": "Validated write (POST /cities replay)",
            "mode": "weather",
            "method": "POST",
            "path": "/cities",
            "headers": [
                "Content-Type: application/json",
                "X-Expected-Revision: 7",
            ],
            "body": '{"name":"city-7","clientToken":"token-7","location":{"coordinates":{"latitude":1.5,"longitude":2.5}}}',
            "expect_status": 201,
            "expect_headers": ["content-type: application/json", "x-request-id:"],
            "expect_contains": ['"id":"c-00000008"', '"name":"city-7"', '"population":7'],
            "expect_min_bytes": 90,
            "expect_max_bytes": 250,
            "expect_json_object": True,
        },
        "large": {
            "label": "Large JSON (~100 KB GET /cities/c-00000100)",
            "mode": "weather",
            "method": "GET",
            "path": "/cities/c-00000100",
            "headers": [],
            "body": None,
            "expect_status": 200,
            "expect_headers": ["content-type: application/json", "x-request-id: req-from-server"],
            "expect_contains": [
                '"id":"c-00000100"',
                '"station":"c-00000100"',
                '"clear sky over coastal station 000"',
                '"clear sky over coastal station 999"',
            ],
            "expect_min_bytes": 95000,
            "expect_max_bytes": 120000,
            "expect_json_object": True,
        },
        "auth": {
            "label": "Bearer RS256 JWT (GET /cities/c-00000050)",
            "mode": "weather-auth",
            "method": "GET",
            "path": "/cities/c-00000050",
            "headers": [f"Authorization: Bearer {jwt_token}"],
            "body": None,
            "expect_status": 200,
            "expect_headers": ["content-type: application/json", "x-request-id: req-from-server"],
            "expect_contains": ['"id":"c-00000050"', '"name":"city-49"'],
            "expect_min_bytes": 90,
            "expect_max_bytes": 250,
            "expect_json_object": True,
        },
        "refused": {
            "label": "Refused request (GET /cities/not-an-id -> 400)",
            "mode": "weather",
            "method": "GET",
            "path": "/cities/not-an-id",
            "headers": [],
            "body": None,
            "expect_status": 400,
            "expect_headers": ["content-type: application/json", "x-crucible-error: ValidationError"],
            "expect_contains": ['"ValidationError"', "cityId"],
            "expect_min_bytes": 80,
            "expect_max_bytes": 800,
            "expect_json_object": True,
        },
    }


def loadgen_cmd(
    loadgen: Path,
    port: int,
    spec: dict,
    conns: int,
    warmup: float,
    duration: float,
    layout: dict,
    steady: bool = False,
    min_reqs: int = 50,
) -> list[str]:
    gen_cpus = ",".join(str(c) for c in layout["loadgen"])
    threads = min(conns, len(layout["loadgen"]))
    cmd = [
        "taskset", "-c", gen_cpus,
        str(loadgen),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--conns", str(conns),
        "--threads", str(threads),
        "--warmup", f"{warmup:.2f}",
        "--duration", f"{duration:.2f}",
        "--max-duration", f"{max(duration + 12.0, 15.0):.2f}",
        "--min-reqs", str(min_reqs),
        "--method", spec["method"],
        "--path", spec["path"],
        "--expect-status", str(spec["expect_status"]),
        "--expect-min-bytes", str(spec["expect_min_bytes"]),
        "--expect-max-bytes", str(spec["expect_max_bytes"]),
    ]
    if spec.get("expect_json_object"):
        cmd.append("--expect-json-object")
    if steady:
        cmd.append("--steady")
    for h in spec["headers"]:
        cmd.extend(["--header", h])
    if spec["body"] is not None:
        cmd.extend(["--body", spec["body"]])
    for eh in spec["expect_headers"]:
        cmd.extend(["--expect-header", eh])
    for ec in spec["expect_contains"]:
        cmd.extend(["--expect-contains", ec])
    return cmd


# ---------- Pre-flight Verification ----------

def preflight_verify(
    loadgen: Path,
    blood_bin: Path,
    rust_bin: Path,
    layout: dict,
    jwks_path: Path,
    jwt_token: str,
) -> None:
    say("running pre-flight parity and correctness verification ...")
    specs = workload_specs(jwt_token)
    for side, binary in (("blood", blood_bin), ("rust", rust_bin)):
        for mode in ("weather", "weather-auth", "streams"):
            srv = start_server(side, binary, mode, 1, layout, jwks_path)
            try:
                if mode == "streams":
                    gen_cpus = ",".join(str(c) for c in layout["loadgen"])
                    cmd = [
                        "taskset", "-c", gen_cpus, str(loadgen),
                        "--host", "127.0.0.1", "--port", str(srv.port),
                        "--sse", "--streams", "2", "--expect-events", "200",
                        "--method", "POST", "--path", "/watch",
                        "--header", "Content-Type: application/json",
                        "--header", "Crucible-Version: v3",
                        "--body", '{"choice":"200"}',
                        "--expect-status", "200",
                    ]
                    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                    data = json.loads(res.stdout) if res.stdout.strip() else {"ok": False, "error_sample": res.stderr}
                    if not data.get("ok"):
                        raise SystemExit(f"preflight failed on {side} streams: {data}")
                else:
                    for wname, spec in specs.items():
                        if spec["mode"] != mode:
                            continue
                        cmd = loadgen_cmd(loadgen, srv.port, spec, 1, 0.0, 0.2, layout, min_reqs=5)
                        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                        data = json.loads(res.stdout) if res.stdout.strip() else {"ok": False, "error_sample": res.stderr}
                        if not data.get("ok"):
                            raise SystemExit(f"preflight failed on {side} {wname}: {data}")
                    if mode == "weather-auth":
                        # Verify missing token is actually rejected with 401!
                        no_auth = {
                            "method": "GET",
                            "path": "/cities/c-00000050",
                            "headers": [],
                            "body": None,
                            "expect_status": 401,
                            "expect_headers": ["www-authenticate:"],
                            "expect_contains": [],
                            "expect_min_bytes": 0,
                            "expect_max_bytes": 1000,
                            "expect_json_object": False,
                        }
                        cmd = loadgen_cmd(loadgen, srv.port, no_auth, 1, 0.0, 0.1, layout, min_reqs=2)
                        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                        data = json.loads(res.stdout) if res.stdout.strip() else {"ok": False}
                        if not data.get("ok"):
                            raise SystemExit(f"preflight 401 auth check failed on {side}: {data}")
                        # Also verify a tampered JWT signature is rejected with 401 (proving real crypto verification).
                        # Flip a character in the middle of the base64url signature segment rather than the
                        # trailing character, whose lower 4 bits are padding on a 256-byte RSA-2048 signature.
                        hdr_b64, pay_b64, sig_b64 = jwt_token.split(".")
                        mid = len(sig_b64) // 2
                        flipped = "B" if sig_b64[mid] != "B" else "A"
                        bad_tok = f"{hdr_b64}.{pay_b64}.{sig_b64[:mid]}{flipped}{sig_b64[mid + 1:]}"
                        bad_auth = {**no_auth, "headers": [f"Authorization: Bearer {bad_tok}"]}
                        cmd = loadgen_cmd(loadgen, srv.port, bad_auth, 1, 0.0, 0.1, layout, min_reqs=2)
                        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
                        data = json.loads(res.stdout) if res.stdout.strip() else {"ok": False}
                        if not data.get("ok"):
                            raise SystemExit(f"preflight tampered-JWT 401 check failed on {side}: {data}")
            finally:
                srv.stop()
    say("pre-flight verification passed on both servers (all workloads + 401 refusal + SSE)")


# ---------- Single Measurement Execution with Disturbance Detection ----------

def measure_one_server_cell(
    loadgen: Path,
    side: str,
    binary: Path,
    spec: dict,
    cores: int,
    conns: int,
    warmup: float,
    duration: float,
    layout: dict,
    jwks_path: Path,
) -> tuple[dict, bool]:
    """Runs one cell; returns (measurement_dict, disturbed)."""
    srv_sibs = layout["server_1_phys_siblings"] if cores == 1 else layout["server_4_phys_siblings"]
    wait_for_quiet(srv_sibs, max_wait=12.0)

    srv = start_server(side, binary, spec["mode"], cores, layout, jwks_path)
    try:
        # Brief settle for resting memory snapshot (also warms process pages).
        time.sleep(0.05)
        rest_rss, rest_pss = sum_rss_pss_kib(srv.pids)
        sampler = MemorySampler(pids=srv.pids, interval=0.05)
        sampler.start()

        load_before = read_loadavg()[0]
        stat0 = read_proc_stat()
        throt0 = read_cgroup_throttled_usec()
        srv_ticks0 = srv.total_cpu_ticks()
        t0 = time.monotonic()

        cmd = loadgen_cmd(loadgen, srv.port, spec, conns, warmup, duration, layout, min_reqs=50)
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)

        t1 = time.monotonic()
        srv_ticks1 = srv.total_cpu_ticks()
        throt1 = read_cgroup_throttled_usec()
        stat1 = read_proc_stat()
        load_after = read_loadavg()[0]
        sampler.stop()

        if not res.stdout.strip():
            raise RuntimeError(f"loadgen empty stdout (rc={res.returncode}): {res.stderr}")
        lg = json.loads(res.stdout)
        if not lg.get("ok"):
            raise RuntimeError(f"validation/run error on {side} {spec['label']} c={conns}: {lg}")

        wall = max(t1 - t0, 1e-6)
        hz = clk_tck()
        srv_cpu_sec = (srv_ticks1 - srv_ticks0) / hz
        gen_cpu_sec = lg["cpu_user_sec"] + lg["cpu_sys_sec"]
        total_sys_busy_sec = (stat1["cpu"][0] - stat0["cpu"][0]) / hz
        ext_total_cores = max(0.0, (total_sys_busy_sec - srv_cpu_sec - gen_cpu_sec) / wall)

        srv_phys_busy_sec = sum(
            (stat1[f"cpu{c}"][0] - stat0[f"cpu{c}"][0]) for c in srv_sibs if f"cpu{c}" in stat1
        ) / hz
        ext_srv_cores = max(0.0, (srv_phys_busy_sec - srv_cpu_sec) / wall)
        throttled_ms = (throt1 - throt0) / 1000.0

        disturbed = (ext_srv_cores > 0.30) or (ext_total_cores > 6.5) or (throttled_ms > 50.0)
        rec = {
            "rps": lg["rps"],
            "requests": lg["requests"],
            "errors": lg["errors"],
            "p50_us": lg["latency_us"]["p50"],
            "p95_us": lg["latency_us"]["p95"],
            "p99_us": lg["latency_us"]["p99"],
            "mean_us": lg["latency_us"]["mean"],
            "rest_rss_kib": rest_rss,
            "rest_pss_kib": rest_pss,
            "peak_rss_kib": max(rest_rss, sampler.peak_rss_kib),
            "peak_pss_kib": max(rest_pss, sampler.peak_pss_kib),
            "server_cpu_pct": round(100.0 * srv_cpu_sec / wall, 1),
            "loadgen_cpu_pct": round(lg["cpu_pct"], 1),
            "load_before": load_before,
            "load_after": load_after,
            "ext_srv_cores": round(ext_srv_cores, 3),
            "ext_total_cores": round(ext_total_cores, 3),
            "disturbed": disturbed,
        }
        return rec, disturbed
    finally:
        srv.stop()


def measure_one_stream_cell(
    loadgen: Path,
    side: str,
    binary: Path,
    cores: int,
    streams_count: int,
    events_per_stream: int,
    layout: dict,
) -> tuple[dict, bool]:
    srv_sibs = layout["server_1_phys_siblings"] if cores == 1 else layout["server_4_phys_siblings"]
    wait_for_quiet(srv_sibs, max_wait=12.0)

    srv = start_server(side, binary, "streams", cores, layout, None)
    try:
        time.sleep(0.05)
        rest_rss, rest_pss = sum_rss_pss_kib(srv.pids)
        sampler = MemorySampler(pids=srv.pids, interval=0.05)
        sampler.start()

        load_before = read_loadavg()[0]
        stat0 = read_proc_stat()
        throt0 = read_cgroup_throttled_usec()
        srv_ticks0 = srv.total_cpu_ticks()
        t0 = time.monotonic()

        gen_cpus = ",".join(str(c) for c in layout["loadgen"])
        cmd = [
            "taskset", "-c", gen_cpus, str(loadgen),
            "--host", "127.0.0.1", "--port", str(srv.port),
            "--sse", "--conn-close", "--streams", str(streams_count),
            "--expect-events", str(events_per_stream),
            "--max-duration", "60",
            "--method", "POST", "--path", "/watch",
            "--header", "Content-Type: application/json",
            "--header", "Crucible-Version: v3",
            "--body", f'{{"choice":"{events_per_stream}"}}',
            "--expect-status", "200",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=90)

        t1 = time.monotonic()
        srv_ticks1 = srv.total_cpu_ticks()
        throt1 = read_cgroup_throttled_usec()
        stat1 = read_proc_stat()
        load_after = read_loadavg()[0]
        sampler.stop()

        if not res.stdout.strip():
            raise RuntimeError(f"sse loadgen empty stdout (rc={res.returncode}): {res.stderr}")
        lg = json.loads(res.stdout)
        if not lg.get("ok"):
            raise RuntimeError(f"sse validation error on {side}: {lg}")

        wall = max(t1 - t0, 1e-6)
        hz = clk_tck()
        srv_cpu_sec = (srv_ticks1 - srv_ticks0) / hz
        gen_cpu_sec = lg["cpu_user_sec"] + lg["cpu_sys_sec"]
        total_sys_busy_sec = (stat1["cpu"][0] - stat0["cpu"][0]) / hz
        ext_total_cores = max(0.0, (total_sys_busy_sec - srv_cpu_sec - gen_cpu_sec) / wall)
        srv_phys_busy_sec = sum(
            (stat1[f"cpu{c}"][0] - stat0[f"cpu{c}"][0]) for c in srv_sibs if f"cpu{c}" in stat1
        ) / hz
        ext_srv_cores = max(0.0, (srv_phys_busy_sec - srv_cpu_sec) / wall)
        throttled_ms = (throt1 - throt0) / 1000.0
        disturbed = (ext_srv_cores > 0.30) or (ext_total_cores > 6.5) or (throttled_ms > 50.0)

        rec = {
            "ttfe_p50_us": lg["ttfe_us"]["p50"],
            "ttfe_p95_us": lg["ttfe_us"]["p95"],
            "ttfe_p99_us": lg["ttfe_us"]["p99"],
            "events_per_sec": lg["events_per_sec"]["overall"],
            "events_per_sec_median_stream": lg["events_per_sec"]["median"],
            "total_events": lg["total_events"],
            "peak_rss_kib": max(rest_rss, sampler.peak_rss_kib),
            "peak_pss_kib": max(rest_pss, sampler.peak_pss_kib),
            "server_cpu_pct": round(100.0 * srv_cpu_sec / wall, 1),
            "loadgen_cpu_pct": round(lg["cpu_pct"], 1),
            "load_before": load_before,
            "load_after": load_after,
            "ext_srv_cores": round(ext_srv_cores, 3),
            "ext_total_cores": round(ext_total_cores, 3),
            "disturbed": disturbed,
        }
        return rec, disturbed
    finally:
        srv.stop()

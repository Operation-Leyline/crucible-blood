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
import base64
import hashlib
import json
import math
import os
import platform
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
WORK = HERE / ".work"

sys.path[:0] = [str(REPO / "codegen/blood/e2e"), str(REPO / "tools/parity")]
import reference  # noqa: E402
import verify  # noqa: E402

# Physical core layout (discovered dynamically in detect_cpu_layout, with fallback).
SERVER_CORES_1 = [0]
SERVER_CORES_4 = [0, 1, 2, 3]
LOADGEN_CORES = [4, 5, 6, 7]

CONCURRENCIES = [1, 16, 64, 256]
BUILD_JOBS = 6


def say(msg: str) -> None:
    print(msg, flush=True)


def get_blood_slot() -> list[str]:
    env = os.environ.get("BLOOD_SLOT", "").strip()
    return env.split() if env else []


def detect_cpu_layout() -> dict:
    """Groups logical CPUs by physical core id so server and loadgen never share a core or SMT sibling."""
    by_core: dict[int, list[int]] = {}
    cpu_dir = Path("/sys/devices/system/cpu")
    for p in sorted(cpu_dir.glob("cpu[0-9]*")):
        cid_file = p / "topology/core_id"
        if not cid_file.is_file():
            continue
        cpu = int(p.name[3:])
        core = int(cid_file.read_text().strip())
        by_core.setdefault(core, []).append(cpu)
    cores = [sorted(v) for _, v in sorted(by_core.items())]
    if len(cores) >= 8:
        srv1 = [cores[0][0]]
        srv1_sibs = list(cores[0])
        srv4 = [cores[i][0] for i in range(4)]
        srv4_sibs = [c for i in range(4) for c in cores[i]]
        gen = [cores[i][0] for i in range(4, 8)]
    elif len(cores) >= 2:
        half = max(1, len(cores) // 2)
        srv1 = [cores[0][0]]
        srv1_sibs = list(cores[0])
        srv4 = [cores[i][0] for i in range(min(4, half))]
        srv4_sibs = [c for i in range(min(4, half)) for c in cores[i]]
        gen = [cores[i][0] for i in range(half, len(cores))]
    else:
        srv1, srv1_sibs = [0], [0]
        srv4, srv4_sibs = [0], [0]
        gen = [0]
    return {
        "physical_cores": len(cores),
        "logical_cpus": sum(len(v) for v in cores) or (os.cpu_count() or 1),
        "server_1": srv1,
        "server_1_phys_siblings": srv1_sibs,
        "server_4": srv4,
        "server_4_phys_siblings": srv4_sibs,
        "loadgen": gen,
    }


def rust_checkout_commit(rust_repo: Path) -> str:
    """Actual git commit (plus `-dirty` on tracked changes) of the Rust checkout being built."""
    head = reference.git(rust_repo, "rev-parse", "--short=12", "HEAD")
    if not head:
        return reference.COMMIT[:12]
    changed = reference.git(rust_repo, "status", "--porcelain=v1", "--untracked-files=no")
    return f"{head}-dirty" if changed else head


def machine_info(rust_repo: Path) -> dict:
    layout = detect_cpu_layout()
    mem_total_kib = 0
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            mem_total_kib = int(line.split()[1])
            break
    cgroup_mem = None
    cg_mem_path = Path("/sys/fs/cgroup/memory.max")
    if cg_mem_path.is_file():
        raw = cg_mem_path.read_text().strip()
        if raw.isdigit():
            cgroup_mem = int(raw)
    cgroup_cpus = None
    cg_cpu_path = Path("/sys/fs/cgroup/cpu.max")
    if cg_cpu_path.is_file():
        parts = cg_cpu_path.read_text().strip().split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            cgroup_cpus = round(int(parts[0]) / int(parts[1]), 2)
    cpu_model = ""
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            cpu_model = line.split(":", 1)[1].strip()
            break
    blood_ver = subprocess.run(
        ["blood", "--version"], capture_output=True, text=True, check=False
    ).stdout.strip()
    rustc_ver = subprocess.run(
        ["rustc", "--version"], capture_output=True, text=True, check=False
    ).stdout.strip()
    git_head = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    return {
        "date_utc": time.strftime("%Y-%m-%d", time.gmtime()),
        "crucible_blood_commit": git_head,
        "rust_reference_commit": rust_checkout_commit(rust_repo),
        "rust_pinned_commit": reference.COMMIT[:12],
        "cpu_model": cpu_model,
        "physical_cores": layout["physical_cores"],
        "logical_cpus": layout["logical_cpus"],
        "cgroup_cpus": cgroup_cpus,
        "host_memory_gib": round(mem_total_kib / (1024 * 1024), 2),
        "cgroup_memory_gib": round(cgroup_mem / (1024 ** 3), 2) if cgroup_mem else None,
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "blood_version": blood_ver,
        "rustc_version": rustc_ver,
        "layout": layout,
    }


# ---------- /proc CPU, Loadavg, and Memory Helpers ----------

def read_loadavg() -> tuple[float, float, float]:
    parts = Path("/proc/loadavg").read_text().split()
    return float(parts[0]), float(parts[1]), float(parts[2])


def read_cgroup_throttled_usec() -> int:
    try:
        for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines():
            if line.startswith("throttled_usec "):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def read_proc_stat() -> dict[str, tuple[int, int]]:
    """Returns {cpu_name: (busy_ticks, total_ticks)} from /proc/stat."""
    out: dict[str, tuple[int, int]] = {}
    for line in Path("/proc/stat").read_text().splitlines():
        if not line.startswith("cpu"):
            break
        parts = line.split()
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        out[parts[0]] = (total - idle, total)
    return out


def clk_tck() -> int:
    return os.sysconf(os.sysconf_names["SC_CLK_TCK"])


def proc_cpu_ticks(pid: int) -> int:
    """Total utime + stime + cutime + cstime ticks for pid."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
        rparen = data.rfind(")")
        fields = data[rparen + 2:].split()
        return int(fields[11]) + int(fields[12]) + int(fields[13]) + int(fields[14])
    except OSError:
        return 0


def proc_rss_pss_kib(pid: int) -> tuple[int, int]:
    """Returns (VmRSS_kib, Pss_kib) for a single pid."""
    rss = 0
    pss = 0
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Rss:"):
                rss = int(line.split()[1])
            elif line.startswith("Pss:"):
                pss = int(line.split()[1])
        return rss, pss
    except OSError:
        pass
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
                break
    except OSError:
        pass
    return rss, rss


def pids_in_pgid(pgid: int) -> list[int]:
    """Every live PID belonging to process group `pgid`."""
    found: list[int] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            if os.getpgid(pid) == pgid:
                found.append(pid)
        except OSError:
            continue
    return found


def sum_rss_pss_kib(pids: list[int]) -> tuple[int, int]:
    rss_total = 0
    pss_total = 0
    for pid in pids:
        r, p = proc_rss_pss_kib(pid)
        rss_total += r
        pss_total += p
    return rss_total, pss_total


class MemorySampler:
    """Polls RSS/PSS of a set of PIDs (or process group) at fixed intervals."""

    def __init__(self, pids: list[int] | None = None, pgid: int | None = None, interval: float = 0.05):
        self.pids = pids
        self.pgid = pgid
        self.interval = interval
        self.peak_rss_kib = 0
        self.peak_pss_kib = 0
        self.samples: list[tuple[float, int, int]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._t0 = time.monotonic()

    def start(self) -> None:
        self._t0 = time.monotonic()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            pids = pids_in_pgid(self.pgid) if self.pgid is not None else (self.pids or [])
            if pids:
                rss, pss = sum_rss_pss_kib(pids)
                if rss > self.peak_rss_kib:
                    self.peak_rss_kib = rss
                if pss > self.peak_pss_kib:
                    self.peak_pss_kib = pss
                self.samples.append((round(time.monotonic() - self._t0, 2), rss, pss))
            self._stop.wait(self.interval)


def wait_for_quiet(server_sibs: list[int], max_wait: float = 15.0) -> tuple[float, float]:
    """Waits briefly until our server cores and machine aren't heavily saturated."""
    t0 = time.monotonic()
    hz = clk_tck()
    while True:
        s0 = read_proc_stat()
        time.sleep(0.2)
        s1 = read_proc_stat()
        ext_total = (s1["cpu"][0] - s0["cpu"][0]) / (0.2 * hz)
        ext_srv = sum((s1[f"cpu{c}"][0] - s0[f"cpu{c}"][0]) for c in server_sibs if f"cpu{c}" in s1) / (0.2 * hz)
        # Allow background agent activity on other cores, as long as our server's physical cores are mostly clear
        # and the machine isn't overloaded (> 6 busy CPUs out of 16).
        if ext_srv < 0.30 and ext_total < 6.0:
            return ext_srv, ext_total
        if time.monotonic() - t0 >= max_wait:
            return ext_srv, ext_total
        time.sleep(0.4)


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def summarize(values: list[float]) -> dict:
    if not values:
        return {"median": 0.0, "min": 0.0, "max": 0.0, "p25": 0.0, "p75": 0.0, "n": 0, "values": []}
    s = sorted(values)
    n = len(s)
    return {
        "median": round(statistics.median(s), 2),
        "min": round(s[0], 2),
        "max": round(s[-1], 2),
        "p25": round(s[n // 4], 2),
        "p75": round(s[(3 * n) // 4], 2),
        "n": n,
        "values": [round(v, 2) for v in values],
    }


# ---------- Ephemeral RS256 JWKS & JWT Generation via OpenSSL ----------

def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def ensure_auth_fixtures() -> tuple[Path, str]:
    """Generates a fresh RSA-2048 JWKS + valid 24h RS256 JWT under WORK/."""
    jwks_path = WORK / "jwks.json"
    jwt_path = WORK / "jwt.txt"
    key_path = WORK / "rsa2048.pem"
    if jwks_path.is_file() and jwt_path.is_file():
        # Refresh if older than 6 hours.
        if time.time() - jwt_path.stat().st_mtime < 6 * 3600:
            return jwks_path, jwt_path.read_text().strip()

    WORK.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_path)],
        check=True, capture_output=True,
    )
    mod_out = subprocess.run(
        ["openssl", "rsa", "-in", str(key_path), "-modulus", "-noout"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    mod_hex = mod_out.split("=", 1)[1].strip()
    n_bytes = bytes.fromhex(mod_hex)
    e_bytes = (65537).to_bytes(3, "big")
    jwks = {
        "keys": [{
            "kty": "RSA",
            "kid": "bench-1",
            "alg": "RS256",
            "use": "sig",
            "n": b64url(n_bytes),
            "e": b64url(e_bytes),
        }]
    }
    jwks_path.write_text(json.dumps(jwks))

    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": "bench-1"}
    claims = {
        "iss": "https://cognito-idp.us-east-1.amazonaws.com/bench-pool",
        "sub": "bench-user",
        "aud": "bench-client",
        "token_use": "id",
        "iat": now - 60,
        "exp": now + 86400,
    }
    signing_input = f"{b64url(json.dumps(header, separators=(',', ':')).encode())}.{b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    sig = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
        input=signing_input.encode("ascii"),
        check=True, capture_output=True,
    ).stdout
    token = f"{signing_input}.{b64url(sig)}"
    jwt_path.write_text(token)
    key_path.unlink(missing_ok=True)
    return jwks_path, token


# ---------- Building Loadgen & Benchmark Servers ----------

def put_if_changed(path: Path, data: bytes | str) -> None:
    raw = data.encode() if isinstance(data, str) else data
    if path.is_file() and path.read_bytes() == raw:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def mirror(src: Path, dst: Path, skip=lambda _rel: False) -> None:
    wanted: set[str] = set()
    for folder, _, files in os.walk(src):
        for fname in files:
            p = Path(folder) / fname
            rel = str(p.relative_to(src))
            if skip(rel):
                continue
            wanted.add(rel)
            put_if_changed(dst / rel, p.read_bytes())
    if dst.is_dir():
        for folder, _, files in os.walk(dst):
            for fname in files:
                p = Path(folder) / fname
                rel = str(p.relative_to(dst))
                if rel not in wanted:
                    p.unlink()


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

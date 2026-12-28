"""Paths, constants and host measurements shared by the benchmark modules."""

from __future__ import annotations

import base64
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
WORK = HERE / ".work"

sys.path[:0] = [str(REPO / "codegen/blood/e2e"), str(REPO / "tools/parity")]
import reference  # noqa: E402
import verify  # noqa: E402
from workspace_files import mirror, put as put_if_changed  # noqa: E402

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

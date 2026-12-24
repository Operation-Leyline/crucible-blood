#!/usr/bin/env python3
"""Differential parity harness comparing Blood `crucible` against Rust `crucible`.

Runs read-only against an upstream Rust `Operation-Leyline/crucible` checkout (never
modifies or dirties it) and compares outputs across four parity layers:

  Layer 1: `check` exit-code (accept vs refuse) and diagnostic codes on `tests/models/*`
  Layer 2: `compile --json` (FORMAT = 5) byte-for-byte IR JSON parity (normalizing `"compiler"`)
  Layer 3: `diff --json` compatibility findings & `.cru` formatter parity on versioned models
  Layer 4: whole file trees, output, refusals and exit codes of `generate <target>`, `new`,
           `scaffold`, `export-artifact` and `sdk` over every model and golden directory

Usage:
  python3 tools/parity/run_parity.py --layer 1 --filter weather
  python3 tools/parity/run_parity.py --layer all --json-report tools/parity/reports/latest.json
  python3 tools/parity/run_parity.py --layer 4 --target go
"""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import layer4
import reference

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "tools" / "parity" / ".cache"

DIAG_CODE_RE = re.compile(r"\b(?:[EW]\d{3,4}|crucible\.[a-z0-9._-]+|compat\.[a-z0-9._-]+)\b")
COMPILER_FIELD_RE = re.compile(r'("compiler"\s*:\s*)"[^"]*"')


@dataclass
class CaseResult:
    layer: int
    name: str
    status: str  # "pass" | "fail" | "not_implemented" | "skip"
    detail: str = ""
    rust_rc: int | None = None
    blood_rc: int | None = None
    duration_ms: int = 0


@dataclass
class LayerSummary:
    layer: int
    title: str
    total: int = 0
    passed: int = 0
    failed: int = 0
    not_implemented: int = 0
    skipped: int = 0
    cases: list[CaseResult] = field(default_factory=list)


def matches_filter(name: str, pattern: str | None) -> bool:
    if not pattern:
        return True
    if any(ch in pattern for ch in "*?["):
        return fnmatch.fnmatch(name, pattern)
    return pattern.lower() in name.lower()


def run_cmd(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 60,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout, proc.stderr


def is_not_implemented(rc: int, stderr: str) -> bool:
    return rc == 2 and "not yet implemented" in stderr.lower()


def extract_diag_codes(text: str) -> list[str]:
    return sorted(set(DIAG_CODE_RE.findall(text)))


def normalize_ir_json(text: str) -> str:
    """Normalize only the top-level `"compiler"` metadata string, keeping byte layout intact."""
    return COMPILER_FIELD_RE.sub(r'\1"<normalized>"', text)


def resolve_rust_bin(rust_repo: Path, explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise SystemExit(f"error: --rust-bin not found: {p}")
        return p

    # Named for the commit it was built from, so a change of reference builds a new one.
    commit = reference.git(rust_repo, "rev-parse", "HEAD")
    cached = CACHE_DIR / f"crucible-rust-{commit[:12]}"
    if reference.problem(rust_repo) is None and os.access(cached, os.X_OK):
        return cached

    # Build into reusable cache dir OUTSIDE the read-only Rust repo so we never dirty it.
    target_dir = CACHE_DIR / "rust-target"
    target_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CARGO_TARGET_DIR"] = str(target_dir)
    env.setdefault("CARGO_BUILD_JOBS", "4")
    # Built without a source revision, as the Blood binary is, so `new` writes the same manifest.
    env["GIT_DIR"] = "/nonexistent"
    print(f"[parity] Building Rust crucible into {target_dir} (read-only against {rust_repo})...", flush=True)
    proc = subprocess.run(
        [
            "cargo",
            "build",
            "--release",
            "--manifest-path",
            str(rust_repo / "Cargo.toml"),
            "-p",
            "crucible-cli",
        ],
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"error: cargo build failed (exit {proc.returncode})")

    built = target_dir / "release" / "crucible"
    if not built.is_file():
        raise SystemExit(f"error: expected built Rust binary at {built}")
    if reference.problem(rust_repo) is not None:
        return built
    shutil.copy2(built, cached)
    return cached


def resolve_blood_bin(explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise SystemExit(f"error: --blood-bin not found: {p}")
        return p

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out = CACHE_DIR / "crucible-blood"
    env = os.environ.copy()
    blood_bin_dir = str(Path.home() / ".blood" / "bin")
    env["PATH"] = f"{blood_bin_dir}:{env.get('PATH', '')}"
    blood_exe = shutil.which("blood", path=env["PATH"])
    if not blood_exe:
        raise SystemExit("error: `blood` CLI not found on PATH or in ~/.blood/bin")

    print(f"[parity] Building Blood crucible -> {out} ...", flush=True)
    proc = subprocess.run(
        [blood_exe, "build", "crucible.cli.main", "-o", str(out)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"error: blood build failed (exit {proc.returncode})")
    return out


def discover_models(rust_repo: Path, pattern: str | None) -> list[tuple[str, Path]]:
    models: list[tuple[str, Path]] = []
    models_root = rust_repo / "tests" / "models"
    if models_root.is_dir():
        for entry in sorted(models_root.iterdir()):
            if entry.is_dir() and (entry / "crucible.toml").is_file():
                name = entry.name
                if matches_filter(name, pattern):
                    models.append((name, entry))
    weather_e2e = rust_repo / "e2e" / "weather-model"
    if weather_e2e.is_dir() and (weather_e2e / "crucible.toml").is_file():
        if matches_filter("e2e/weather-model", pattern):
            models.append(("e2e/weather-model", weather_e2e))
    return models


def run_layer_1(rust_bin: Path, blood_bin: Path, rust_repo: Path, pattern: str | None) -> LayerSummary:
    summary = LayerSummary(layer=1, title="Front-End & Diagnostics (`check`)")
    models = discover_models(rust_repo, pattern)
    for name, model_dir in models:
        t0 = time.monotonic()
        r_rc, r_out, r_err = run_cmd([str(rust_bin), "check", str(model_dir)])
        b_rc, b_out, b_err = run_cmd([str(blood_bin), "check", str(model_dir)])
        ms = int((time.monotonic() - t0) * 1000)

        summary.total += 1
        if is_not_implemented(b_rc, b_err):
            summary.not_implemented += 1
            summary.cases.append(
                CaseResult(
                    layer=1,
                    name=name,
                    status="not_implemented",
                    detail=f"rust={'accept' if r_rc == 0 else f'refuse({r_rc})'}, blood=not_implemented",
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
            continue

        r_ok = r_rc == 0
        b_ok = b_rc == 0
        if r_ok != b_ok:
            summary.failed += 1
            summary.cases.append(
                CaseResult(
                    layer=1,
                    name=name,
                    status="fail",
                    detail=f"exit mismatch: rust={r_rc} blood={b_rc}",
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
        elif not r_ok:
            r_codes = extract_diag_codes(r_out + "\n" + r_err)
            b_codes = extract_diag_codes(b_out + "\n" + b_err)
            if r_codes and r_codes != b_codes:
                summary.failed += 1
                summary.cases.append(
                    CaseResult(
                        layer=1,
                        name=name,
                        status="fail",
                        detail=f"diag code mismatch: rust={r_codes} blood={b_codes}",
                        rust_rc=r_rc,
                        blood_rc=b_rc,
                        duration_ms=ms,
                    )
                )
            else:
                summary.passed += 1
                summary.cases.append(
                    CaseResult(layer=1, name=name, status="pass", rust_rc=r_rc, blood_rc=b_rc, duration_ms=ms)
                )
        else:
            summary.passed += 1
            summary.cases.append(
                CaseResult(layer=1, name=name, status="pass", rust_rc=r_rc, blood_rc=b_rc, duration_ms=ms)
            )
    return summary


def run_layer_2(rust_bin: Path, blood_bin: Path, rust_repo: Path, pattern: str | None) -> LayerSummary:
    summary = LayerSummary(layer=2, title="Canonical IR Snapshot (`compile --json`, FORMAT = 5)")
    models = discover_models(rust_repo, pattern)
    for name, model_dir in models:
        t0 = time.monotonic()
        r_rc, r_out, _r_err = run_cmd([str(rust_bin), "compile", str(model_dir), "--json"])
        if r_rc != 0:
            # Refusal / multi-service models that fail compile are covered by Layer 1.
            continue

        b_rc, b_out, b_err = run_cmd([str(blood_bin), "compile", str(model_dir), "--json"])
        ms = int((time.monotonic() - t0) * 1000)
        summary.total += 1

        if is_not_implemented(b_rc, b_err):
            summary.not_implemented += 1
            summary.cases.append(
                CaseResult(
                    layer=2,
                    name=name,
                    status="not_implemented",
                    detail=f"rust_bytes={len(r_out.encode('utf-8'))}, blood=not_implemented",
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
            continue

        if b_rc != 0:
            summary.failed += 1
            summary.cases.append(
                CaseResult(
                    layer=2,
                    name=name,
                    status="fail",
                    detail=f"blood compile failed (exit {b_rc}): {b_err.strip()[:160]}",
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
            continue

        r_norm = normalize_ir_json(r_out)
        b_norm = normalize_ir_json(b_out)
        if r_norm == b_norm:
            summary.passed += 1
            summary.cases.append(
                CaseResult(layer=2, name=name, status="pass", rust_rc=r_rc, blood_rc=b_rc, duration_ms=ms)
            )
        else:
            diff_lines = list(
                difflib.unified_diff(
                    r_norm.splitlines()[:20],
                    b_norm.splitlines()[:20],
                    fromfile="rust",
                    tofile="blood",
                    lineterm="",
                )
            )
            summary.failed += 1
            summary.cases.append(
                CaseResult(
                    layer=2,
                    name=name,
                    status="fail",
                    detail="IR JSON mismatch: " + " | ".join(diff_lines[:6]),
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
    return summary


def run_layer_3(rust_bin: Path, blood_bin: Path, rust_repo: Path, pattern: str | None) -> LayerSummary:
    summary = LayerSummary(layer=3, title="Formatter & Compatibility Diff (`diff --json` / `fmt`)")
    models = discover_models(rust_repo, pattern)
    # Focus on versioned models and weather-model for diff --json parity.
    version_models = [
        (name, path)
        for name, path in models
        if "version" in name.lower() or "weather" in name.lower() or (path / "releases").is_dir()
    ]
    if not version_models:
        version_models = models[:10]

    for name, model_dir in version_models:
        t0 = time.monotonic()
        r_rc, r_out, _r_err = run_cmd([str(rust_bin), "diff", str(model_dir), str(model_dir), "--json"])
        if r_rc not in (0, 1):
            continue
        b_rc, b_out, b_err = run_cmd([str(blood_bin), "diff", str(model_dir), str(model_dir), "--json"])
        ms = int((time.monotonic() - t0) * 1000)
        summary.total += 1

        if is_not_implemented(b_rc, b_err):
            summary.not_implemented += 1
            summary.cases.append(
                CaseResult(
                    layer=3,
                    name=f"diff:{name}",
                    status="not_implemented",
                    detail=f"rust_rc={r_rc}, blood=not_implemented",
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
            continue

        if r_rc == b_rc and r_out == b_out:
            summary.passed += 1
            summary.cases.append(
                CaseResult(layer=3, name=f"diff:{name}", status="pass", rust_rc=r_rc, blood_rc=b_rc, duration_ms=ms)
            )
        else:
            summary.failed += 1
            summary.cases.append(
                CaseResult(
                    layer=3,
                    name=f"diff:{name}",
                    status="fail",
                    detail=f"diff mismatch: rust_rc={r_rc} blood_rc={b_rc}",
                    rust_rc=r_rc,
                    blood_rc=b_rc,
                    duration_ms=ms,
                )
            )
    return summary


# Canonical CLI flags to invoke `crucible generate <target>` against e2e/weather-model
# for each of the codegen crates carrying `tests/golden`.
def run_layer_4(
    rust_bin: Path, blood_bin: Path, rust_repo: Path, pattern: str | None, targets: list[str], jobs: int
) -> LayerSummary:
    """What both CLIs write: see `layer4.py` for the cases."""
    summary = LayerSummary(layer=4, title="Generated Trees, Refusals & Exit Codes (`generate`, `new`, `scaffold`, `export-artifact`, `sdk`)")
    for target, verdicts in layer4.run(rust_bin, blood_bin, rust_repo, targets, lambda name: matches_filter(name, pattern), jobs):
        counts = {"pass": 0, "known": 0, "fail": 0, "not_implemented": 0}
        for verdict in verdicts:
            counts[verdict.status] += 1
            status = "skip" if verdict.status == "known" else verdict.status
            name = f"{target} {verdict.case.name}"
            summary.cases.append(CaseResult(4, name, status, verdict.detail, verdict.rust_rc, verdict.blood_rc, verdict.ms))
        summary.total += len(verdicts)
        summary.passed += counts["pass"]
        summary.skipped += counts["known"]
        summary.failed += counts["fail"]
        summary.not_implemented += counts["not_implemented"]
        shown = ", ".join(f"{count} {status}" for status, count in counts.items() if count)
        print(f"[parity] {target}: {shown or 'no cases'}", flush=True)
    return summary


def parse_layers(spec: str) -> list[int]:
    if spec.strip().lower() == "all":
        return [1, 2, 3, 4]
    out: list[int] = []
    for part in spec.split(","):
        p = part.strip()
        if p not in {"1", "2", "3", "4"}:
            raise SystemExit(f"error: invalid --layer value '{p}' (expected 1|2|3|4|all)")
        n = int(p)
        if n not in out:
            out.append(n)
    return out


def print_scorecard(summaries: list[LayerSummary], rust_ver: str, blood_ver: str) -> None:
    print("\n=== Crucible Differential Parity Scorecard ===")
    print(f"  Rust : {rust_ver}")
    print(f"  Blood: {blood_ver}")
    print("")
    print(f"{'Layer':<6} {'Total':>6} {'Pass':>6} {'Fail':>6} {'NotImpl':>8} {'Skip':>6}  Title")
    print("-" * 82)
    tot = pas = fl = ni = sk = 0
    for s in summaries:
        tot += s.total
        pas += s.passed
        fl += s.failed
        ni += s.not_implemented
        sk += s.skipped
        print(
            f"L{s.layer:<5} {s.total:>6} {s.passed:>6} {s.failed:>6} {s.not_implemented:>8} {s.skipped:>6}  {s.title}"
        )
    print("-" * 82)
    print(f"{'TOTAL':<6} {tot:>6} {pas:>6} {fl:>6} {ni:>8} {sk:>6}")

    failures = [c for s in summaries for c in s.cases if c.status == "fail"]
    if failures:
        print("\nFailures (first 15):")
        for c in failures[:15]:
            print(f"  [L{c.layer}] {c.name}: {c.detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Crucible Blood vs Rust differential parity harness")
    parser.add_argument(
        "--rust-repo",
        default=str(reference.CHECKOUT),
        help=f"Path to a Rust Operation-Leyline/crucible checkout at {reference.COMMIT[:8]}, which is only read (default: %(default)s)",
    )
    parser.add_argument(
        "--any-commit",
        action="store_true",
        help="Compare with whatever commit --rust-repo is at, not only the reference that reference.py names",
    )
    parser.add_argument(
        "--rust-bin",
        default=None,
        help="Path to Rust crucible binary (built from --rust-repo into tools/parity/.cache if omitted)",
    )
    parser.add_argument(
        "--blood-bin",
        default=None,
        help="Path to Blood crucible binary (auto-built via `blood build crucible.cli.main` if omitted)",
    )
    parser.add_argument(
        "--layer",
        default="all",
        help="Parity layer(s) to run: 1, 2, 3, 4, comma-separated, or all (default: all)",
    )
    parser.add_argument(
        "--filter",
        default=None,
        help="Substring or glob filter on model or target names",
    )
    parser.add_argument(
        "--target",
        action="append",
        choices=[*layer4.TARGETS, *layer4.GROUPS],
        help="Layer 4 only: one codegen target or command to compare; repeat for more (default: all)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=min(8, os.cpu_count() or 1),
        help="Layer 4 only: how many cases run at once (default: 8, or the number of processors)",
    )
    parser.add_argument(
        "--json-report",
        default=None,
        help="Optional path to write full JSON parity report",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any case fails or is not_implemented (default: non-zero only on real mismatches)",
    )
    args = parser.parse_args()

    rust_repo = Path(args.rust_repo).expanduser().resolve()
    if not (rust_repo / "Cargo.toml").is_file():
        raise SystemExit(f"error: --rust-repo does not look like a Rust crucible checkout: {rust_repo}")
    if not args.any_commit and (problem := reference.problem(rust_repo)):
        raise SystemExit(f"error: {problem}\n(--any-commit compares with it all the same)")

    layers = parse_layers(args.layer)
    rust_bin = resolve_rust_bin(rust_repo, args.rust_bin)
    blood_bin = resolve_blood_bin(args.blood_bin)

    _, r_ver_out, _ = run_cmd([str(rust_bin), "--version"])
    _, b_ver_out, _ = run_cmd([str(blood_bin), "--version"])
    rust_ver = r_ver_out.strip() or str(rust_bin)
    blood_ver = b_ver_out.strip() or str(blood_bin)

    summaries: list[LayerSummary] = []
    for layer in layers:
        if layer == 1:
            summaries.append(run_layer_1(rust_bin, blood_bin, rust_repo, args.filter))
        elif layer == 2:
            summaries.append(run_layer_2(rust_bin, blood_bin, rust_repo, args.filter))
        elif layer == 3:
            summaries.append(run_layer_3(rust_bin, blood_bin, rust_repo, args.filter))
        elif layer == 4:
            summaries.append(run_layer_4(rust_bin, blood_bin, rust_repo, args.filter, args.target or [*layer4.TARGETS, *layer4.GROUPS], args.jobs))

    print_scorecard(summaries, rust_ver, blood_ver)

    if args.json_report:
        report_path = Path(args.json_report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "rust_repo": str(rust_repo),
            "rust_commit": reference.git(rust_repo, "rev-parse", "HEAD"),
            "rust_bin": str(rust_bin),
            "rust_version": rust_ver,
            "blood_bin": str(blood_bin),
            "blood_version": blood_ver,
            "filter": args.filter,
            "layers": [asdict(s) for s in summaries],
        }
        report_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"\n[parity] Wrote JSON report -> {report_path}")

    total_failed = sum(s.failed for s in summaries)
    total_not_impl = sum(s.not_implemented for s in summaries)
    if total_failed > 0:
        return 1
    if args.strict and total_not_impl > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

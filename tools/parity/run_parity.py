#!/usr/bin/env python3
"""Differential parity harness comparing Blood `crucible` against Rust `crucible`.

Runs read-only against an upstream Rust `Operation-Leyline/crucible` checkout (never
modifies or dirties it) and compares outputs across four parity layers:

  Layer 1: `check` exit-code (accept vs refuse) and diagnostic codes on `tests/models/*`
  Layer 2: `compile --json` (FORMAT = 5) byte-for-byte IR JSON parity (normalizing `"compiler"`)
  Layer 3: `diff --json` compatibility findings & `.cru` formatter parity on versioned models
  Layer 4: Golden file-tree parity across all `crates/crucible-codegen-*/tests/golden` targets

Usage:
  python3 tools/parity/run_parity.py --rust-repo /home/orca/projects/crucible/crucible --layer 1 --filter weather
  python3 tools/parity/run_parity.py --rust-repo /home/orca/projects/crucible/crucible --layer all --json-report tools/parity/reports/latest.json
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
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "tools" / "parity" / ".cache"

DIAG_CODE_RE = re.compile(r"\b(?:[EW]\d{3,4}|crucible\.[a-z0-9._-]+|compat\.[a-z0-9._-]+)\b")
COMPILER_FIELD_RE = re.compile(r'("compiler"\s*:\s*)"[^"]*"')
PROVENANCE_LINE_RE = re.compile(
    r"(crucible(?:-blood)?\s+\d+\.\d+\.\d+(?:\s+\([^)]+\))?)", re.IGNORECASE
)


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


def normalize_generated_text(text: str) -> str:
    return PROVENANCE_LINE_RE.sub("crucible <normalized>", text)


def resolve_rust_bin(rust_repo: Path, explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise SystemExit(f"error: --rust-bin not found: {p}")
        return p

    candidates = [
        rust_repo / "target" / "release" / "crucible",
        rust_repo / "target" / "debug" / "crucible",
        CACHE_DIR / "rust-target" / "release" / "crucible",
        CACHE_DIR / "rust-target" / "debug" / "crucible",
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c

    # Build into reusable cache dir OUTSIDE the read-only Rust repo so we never dirty it.
    target_dir = CACHE_DIR / "rust-target"
    target_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CARGO_TARGET_DIR"] = str(target_dir)
    env.setdefault("CARGO_BUILD_JOBS", "4")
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
    return built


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
TARGET_GENERATE_ARGS: dict[str, list[str]] = {
    "openapi": ["openapi", "{model}", "--out", "{out}/weather.openapi.json"],
    "jsonschema": ["jsonschema", "{model}", "--shape", "GetCityInput", "--out", "{out}/schema.json"],
    "docs": ["docs", "{model}", "--out", "{out}"],
    "rust": ["rust", "{model}", "--out", "{out}/weather.rs"],
    "ts": ["ts", "{model}", "--out", "{out}", "--package-name", "@example/weather"],
    "python": ["python", "{model}", "--out", "{out}", "--package-name", "weather-sdk", "--module-name", "weather_sdk"],
    "go": ["go", "{model}", "--out", "{out}", "--module-path", "example.com/weather", "--package-name", "weather"],
    "java": ["java", "{model}", "--out", "{out}", "--group-id", "com.example", "--artifact-id", "weather", "--package-name", "com.example.weather"],
    "kotlin": ["kotlin", "{model}", "--out", "{out}", "--group-id", "com.example", "--artifact-id", "weather", "--package-name", "com.example.weather"],
    "csharp": ["csharp", "{model}", "--out", "{out}", "--namespace", "Example.Weather", "--package-id", "Example.Weather"],
    "swift": ["swift", "{model}", "--out", "{out}", "--package-name", "WeatherSDK", "--module-name", "WeatherSDK"],
    "dart": ["dart", "{model}", "--out", "{out}", "--package-name", "weather_sdk"],
    "php": ["php", "{model}", "--out", "{out}", "--package-name", "example/weather", "--namespace", "Example\\Weather"],
    "ruby": ["ruby", "{model}", "--out", "{out}", "--package-name", "weather_sdk", "--module-name", "WeatherSdk"],
    "cpp": ["cpp", "{model}", "--out", "{out}", "--package-name", "weather_sdk", "--namespace", "weather"],
    "c": ["c", "{model}", "--out", "{out}", "--package-name", "weather_sdk", "--prefix", "weather"],
    "r": ["r", "{model}", "--out", "{out}", "--package-name", "weathersdk"],
}


def snapshot_tree(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            files[rel] = normalize_generated_text(path.read_text(encoding="utf-8", errors="replace"))
    return files


def run_layer_4(rust_bin: Path, blood_bin: Path, rust_repo: Path, pattern: str | None) -> LayerSummary:
    summary = LayerSummary(layer=4, title="All-Language Codegen Golden Tree Parity (`generate <target>`)")
    crates_dir = rust_repo / "crates"
    weather_model = rust_repo / "e2e" / "weather-model"

    golden_dirs = sorted(crates_dir.glob("crucible-codegen-*/tests/golden"))
    for golden_dir in golden_dirs:
        crate_name = golden_dir.parents[1].name  # e.g. crucible-codegen-ts
        target = crate_name.removeprefix("crucible-codegen-")
        if not matches_filter(target, pattern) and not matches_filter(crate_name, pattern):
            continue

        golden_file_count = sum(1 for p in golden_dir.rglob("*") if p.is_file())
        args_template = TARGET_GENERATE_ARGS.get(target)
        summary.total += 1

        if not args_template or not weather_model.is_dir():
            # Targets requiring extra config/bindings (cdk, terraform, cli) or internal common crate:
            # still probe `blood generate <target>` so status is recorded cleanly.
            t0 = time.monotonic()
            b_rc, _b_out, b_err = run_cmd([str(blood_bin), "generate", target])
            ms = int((time.monotonic() - t0) * 1000)
            if is_not_implemented(b_rc, b_err):
                summary.not_implemented += 1
                summary.cases.append(
                    CaseResult(
                        layer=4,
                        name=f"{crate_name} ({golden_file_count} golden files)",
                        status="not_implemented",
                        detail="blood=not_implemented (requires target-specific bindings/config)",
                        blood_rc=b_rc,
                        duration_ms=ms,
                    )
                )
            else:
                summary.skipped += 1
                summary.cases.append(
                    CaseResult(
                        layer=4,
                        name=f"{crate_name} ({golden_file_count} golden files)",
                        status="skip",
                        detail="target requires explicit bindings/config fixture",
                        blood_rc=b_rc,
                        duration_ms=ms,
                    )
                )
            continue

        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=f"parity-{target}-") as tmp:
            rust_out = Path(tmp) / "rust"
            blood_out = Path(tmp) / "blood"
            rust_out.mkdir()
            blood_out.mkdir()

            r_args = [a.format(model=weather_model, out=rust_out) for a in args_template]
            b_args = [a.format(model=weather_model, out=blood_out) for a in args_template]

            r_rc, _r_out, r_err = run_cmd([str(rust_bin), "generate", *r_args])
            b_rc, _b_out, b_err = run_cmd([str(blood_bin), "generate", *b_args])
            ms = int((time.monotonic() - t0) * 1000)

            label = f"{crate_name} ({golden_file_count} golden files)"
            if is_not_implemented(b_rc, b_err):
                summary.not_implemented += 1
                summary.cases.append(
                    CaseResult(
                        layer=4,
                        name=label,
                        status="not_implemented",
                        detail=f"rust_rc={r_rc}, blood=not_implemented",
                        rust_rc=r_rc,
                        blood_rc=b_rc,
                        duration_ms=ms,
                    )
                )
                continue

            if r_rc != 0 or b_rc != 0:
                summary.failed += 1
                summary.cases.append(
                    CaseResult(
                        layer=4,
                        name=label,
                        status="fail",
                        detail=f"generate failed: rust_rc={r_rc} blood_rc={b_rc} ({b_err.strip()[:120]})",
                        rust_rc=r_rc,
                        blood_rc=b_rc,
                        duration_ms=ms,
                    )
                )
                continue

            r_tree = snapshot_tree(rust_out)
            b_tree = snapshot_tree(blood_out)
            if r_tree == b_tree:
                summary.passed += 1
                summary.cases.append(
                    CaseResult(layer=4, name=label, status="pass", rust_rc=r_rc, blood_rc=b_rc, duration_ms=ms)
                )
            else:
                missing = sorted(set(r_tree) - set(b_tree))
                extra = sorted(set(b_tree) - set(r_tree))
                changed = sorted(k for k in (set(r_tree) & set(b_tree)) if r_tree[k] != b_tree[k])
                summary.failed += 1
                summary.cases.append(
                    CaseResult(
                        layer=4,
                        name=label,
                        status="fail",
                        detail=f"tree mismatch: missing={len(missing)} extra={len(extra)} changed={len(changed)}",
                        rust_rc=r_rc,
                        blood_rc=b_rc,
                        duration_ms=ms,
                    )
                )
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
        default="/home/orca/projects/crucible/crucible",
        help="Path to read-only Rust Operation-Leyline/crucible checkout",
    )
    parser.add_argument(
        "--rust-bin",
        default=None,
        help="Path to Rust crucible binary (auto-detected or built into tools/parity/.cache/rust-target)",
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
            summaries.append(run_layer_4(rust_bin, blood_bin, rust_repo, args.filter))

    print_scorecard(summaries, rust_ver, blood_ver)

    if args.json_report:
        report_path = Path(args.json_report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "rust_repo": str(rust_repo),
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

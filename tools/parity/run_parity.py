#!/usr/bin/env python3
"""Compares the Blood `crucible` and `crucible-lsp` with the Rust ones, which are only read.

README.md, beside this file, says what each layer runs and compares.

Usage:
  python3 tools/parity/run_parity.py --layer 1 --filter weather
  python3 tools/parity/run_parity.py --layer all --json-report tools/parity/reports/latest.json
  python3 tools/parity/run_parity.py --layer 4 --target go
  python3 tools/parity/run_parity.py --layer 5,6 --long
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import commands
import judging
import language_server
import layer4
import mutations
import reference

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "tools" / "parity" / ".cache"

# The seed of a routine run, and how much longer a long one is.
SEED = 1
LONG = 10
TITLES = {
    1: "Checks (`check`)",
    2: "Compiled models (`compile`)",
    3: "Releases (`diff`, `upgrade-guide`, `freeze`)",
    4: "Generated trees (`generate`, `new`, `scaffold`, `export-artifact`, `sdk`) and help",
    5: "Language server sessions and `fmt`",
    6: "Changed and random inputs",
}


@dataclass
class CaseResult:
    layer: int
    name: str
    status: str  # "pass" | "fail" | "not_implemented" | "skip"
    detail: str = ""
    rust_rc: int | None = None
    blood_rc: int | None = None
    duration_ms: int = 0
    # Why the difference is accepted, where it is.
    reasons: list[str] = field(default_factory=list)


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


def given(option: str, explicit: str) -> Path:
    path = Path(explicit).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"error: {option} not found: {path}")
    return path


def resolve_rust_bin(rust_repo: Path, option: str, explicit: str | None, package: str, binary: str) -> Path:
    if explicit:
        return given(option, explicit)

    # Named for the commit it was built from, so a change of reference builds a new one.
    commit = reference.git(rust_repo, "rev-parse", "HEAD")
    cached = CACHE_DIR / f"{binary.replace('crucible', 'crucible-rust', 1)}-{commit[:12]}"
    # The CLI says its own: one built without a revision writes other output.
    if reference.problem(rust_repo) is None and os.access(cached, os.X_OK):
        if package != "crucible-cli" or f"({commit})" in run_cmd([str(cached), "--version"])[1]:
            return cached

    # Build into reusable cache dir OUTSIDE the read-only Rust repo so we never dirty it.
    target_dir = CACHE_DIR / "rust-target"
    target_dir.mkdir(parents=True, exist_ok=True)
    env = {"CARGO_BUILD_JOBS": "4", **os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    print(f"[parity] Building Rust {package} into {target_dir} (read-only against {rust_repo})...", flush=True)
    proc = subprocess.run(["cargo", "build", "--release", "--manifest-path", str(rust_repo / "Cargo.toml"), "-p", package], env=env, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"error: cargo build failed (exit {proc.returncode})")

    built = target_dir / "release" / binary
    if not built.is_file():
        raise SystemExit(f"error: expected built Rust binary at {built}")
    if reference.problem(rust_repo) is not None:
        return built
    shutil.copy2(built, cached)
    return cached


def resolve_blood_bin(option: str, explicit: str | None, name: str, build: list[str]) -> Path:
    """Runs `build` with the path to write as its last argument, unless a binary was named."""
    if explicit:
        return given(option, explicit)

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out = CACHE_DIR / name
    env = {**os.environ, "PATH": os.pathsep.join((os.environ.get("PATH", os.defpath), str(Path.home() / ".blood" / "bin")))}
    print(f"[parity] Building Blood {name} -> {out} ...", flush=True)
    proc = subprocess.run([*build, str(out)], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"error: {build[0]} failed (exit {proc.returncode})")
    return out


def run_layer(layer: int, groups: Iterable[tuple[str, list[judging.Verdict]]], whole: bool) -> LayerSummary:
    """Counts a layer's verdicts. After a `whole` run, a listed difference no case showed fails."""
    summary = LayerSummary(layer=layer, title=TITLES[layer])
    for group, verdicts in groups:
        if whole:
            verdicts = [*verdicts, *judging.unseen(group, verdicts)]
        counts = {"pass": 0, "known": 0, "fail": 0, "not_implemented": 0}
        for verdict in verdicts:
            counts[verdict.status] += 1
            status = "skip" if verdict.status == "known" else verdict.status
            name = f"{group} {verdict.case.name}"
            reasons = [known.reason for known in verdict.known] if status == "skip" else []
            summary.cases.append(CaseResult(layer, name, status, verdict.detail, verdict.rust_rc, verdict.blood_rc, verdict.ms, reasons))
        summary.total += len(verdicts)
        summary.passed += counts["pass"]
        summary.skipped += counts["known"]
        summary.failed += counts["fail"]
        summary.not_implemented += counts["not_implemented"]
        shown = ", ".join(f"{count} {status}" for status, count in counts.items() if count)
        print(f"[parity] {group}: {shown or 'no cases'}", flush=True)
    return summary


def parse_layers(spec: str) -> list[int]:
    if spec.strip().lower() == "all":
        return list(TITLES)
    out: list[int] = []
    for part in spec.split(","):
        p = part.strip()
        if p not in map(str, TITLES):
            raise SystemExit(f"error: invalid --layer value '{p}' (expected {'|'.join(map(str, TITLES))}|all)")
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

    accepted = Counter(reason for s in summaries for c in s.cases for reason in c.reasons)
    if accepted:
        print("\nAccepted differences, and the cases that show them:")
        for reason, count in accepted.most_common():
            print(f"  {count:>6}  {reason}")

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
        help="Path to Blood crucible binary (auto-built via `tools/build_cli.sh` if omitted)",
    )
    parser.add_argument(
        "--layer",
        default="all",
        help="Layer(s) to run: 1 to 6, comma-separated, or all (default: all)",
    )
    parser.add_argument(
        "--filter",
        default=None,
        help="Run only the cases whose name holds this text or matches this glob; a name is a group and a case, as the report shows them",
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
        help="How many cases run at once (default: 8, or the number of processors)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=SEED,
        help="Where the random choices of layers 3, 5 and 6 start (default: %(default)s)",
    )
    parser.add_argument(
        "--long",
        action="store_true",
        help=f"Make {LONG} times as many random choices",
    )
    parser.add_argument(
        "--rust-lsp",
        default=None,
        help="Layer 5 only: path to the Rust crucible-lsp binary (built from --rust-repo if omitted)",
    )
    parser.add_argument(
        "--blood-lsp",
        default=None,
        help="Layer 5 only: path to the Blood crucible-lsp binary (built if omitted)",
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
    rust_bin = resolve_rust_bin(rust_repo, "--rust-bin", args.rust_bin, "crucible-cli", "crucible")
    blood_bin = resolve_blood_bin("--blood-bin", args.blood_bin, "crucible-blood", ["tools/build_cli.sh"])

    _, r_ver_out, _ = run_cmd([str(rust_bin), "--version"])
    _, b_ver_out, _ = run_cmd([str(blood_bin), "--version"])
    rust_ver = r_ver_out.strip() or str(rust_bin)
    blood_ver = b_ver_out.strip() or str(blood_bin)

    scale = LONG if args.long else 1
    # Only then must every listed difference turn up.
    whole = args.filter is None and args.seed == SEED and not args.any_commit

    def matches(name: str) -> bool:
        return matches_filter(name, args.filter)

    def judged(layer: int) -> Iterable[tuple[str, list[judging.Verdict]]]:
        if layer == 4:
            return layer4.run(rust_bin, blood_bin, rust_repo, args.target or [*layer4.TARGETS, *layer4.GROUPS], matches, args.jobs)
        if layer == 5:
            servers = [
                resolve_rust_bin(rust_repo, "--rust-lsp", args.rust_lsp, "crucible-lsp", "crucible-lsp"),
                resolve_blood_bin("--blood-lsp", args.blood_lsp, "crucible-blood-lsp", ["blood", "build", "crucible.lsp.main", "-o"]),
            ]
            return language_server.run(servers, blood_bin, rust_repo, matches, args.jobs, args.seed, scale)
        source = mutations if layer == 6 else commands
        names = mutations.SIZES if layer == 6 else commands.LAYERS[layer]
        groups = ((name, source.cases(name, rust_repo, args.seed, scale)) for name in names)
        return judging.run(groups, rust_bin, blood_bin, matches, args.jobs)

    summaries = [run_layer(layer, judged(layer), whole) for layer in layers]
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

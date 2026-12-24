#!/usr/bin/env python3
"""Run the Rust repository's own consumer suites on packages the Blood CLI generated.

Each suite of `tools/test-*` generates packages with the `crucible` CLI, then builds them and
uses them over HTTP. Here a suite runs in a copy of the reference checkout with the Blood CLI in
place of the Rust one, and every call of the CLI is written down, so a suite that never reached
the Blood CLI is not counted as passed. A suite that fails runs again with the Rust CLI: only
what fails with Blood alone is a difference between the two.

    python3 tools/parity/consumers.py python ts
    python3 tools/parity/consumers.py --table tools/parity/reports/consumers
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import reference

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".cache"


@dataclass(frozen=True)
class Suite:
    script: str
    args: tuple[str, ...] = ()
    # Why the suite never calls the CLI: what it tests instead.
    no_cli: str = ""


SUITES = {
    "api-policy": Suite("test-api-policy.py", no_cli="runs the crucible-build crate in a build script"),
    "c": Suite("test-c.py"),
    "cdk": Suite("test-cdk.py", ("--language", "all")),
    "cli": Suite("test-cli.py"),
    "consumers": Suite("test-consumers.py"),
    "cpp": Suite("test-cpp.py"),
    "csharp": Suite("test-csharp.py"),
    "dart": Suite("test-dart.py"),
    "docs-site": Suite("test-docs-site.sh"),
    "e2e": Suite("test-e2e.sh"),
    "go": Suite("test-go.py"),
    "java": Suite("test-java.py"),
    "kotlin": Suite("test-kotlin.py"),
    "kotlin-android": Suite("test-kotlin-android.py"),
    "kotlin-multiplatform": Suite("test-kotlin-multiplatform.py"),
    "onboarding": Suite("test-onboarding.py"),
    "php": Suite("test-php.py"),
    "python": Suite("test-python.py"),
    "r": Suite("test-r.py"),
    "ruby": Suite("test-ruby.py"),
    "streaming-browser": Suite("test-streaming-browser.py"),
    "swift": Suite("test-swift.py"),
    "terraform": Suite("test-terraform.py"),
    "ts": Suite("test-ts.sh"),
}

# Suites that are not run by themselves.
ELSEWHERE = {
    "test-csharp-streaming.py": "part of csharp",
    "test-native-streaming.py": "part of python and go",
    "test-rust-streaming.py": "part of consumers",
    "test-streaming.py": "part of ts",
    "test-streaming-cloud.py": "deploys to an AWS account",
}

PASSED, BOTH, ONLY_BLOOD = "passed", "failed on both", "failed only with Blood"
# No result, or none that compares the two: a run was killed or did not use its CLI, or the run
# with Rust that should have told whose failure it is did not finish.
BROKEN = "not run"

# The reference documents the docs-site suite renders that are a model's plain output, as
# `golden: (model, audience)`. The others are of models its Rust test edits first.
DOCS = {
    "catalog-external": ("service-docs", "external"),
    "catalog-internal": ("service-docs", "internal"),
    "links-external": ("doc-links", "external"),
    "links-internal": ("doc-links", "internal"),
    "roles-granted-by-external": ("roles-granted-by", "external"),
    "roles-granted-by-internal": ("roles-granted-by", "internal"),
    "roles-leyline-external": ("roles-leyline", "external"),
    "roles-leyline-internal": ("roles-leyline", "internal"),
    "samples-external": ("samples", "external"),
    "sender-external": ("sender-signed", "external"),
    "server-stream": ("server-stream", "external"),
    "weather-external": ("service-docs-weather", "external"),
    "weather-internal": ("service-docs-weather", "internal"),
}

# How a suite reports that a build it started was killed: Bash, Python and Cargo in turn.
KILLED = re.compile(r"line \d+: +\d+ Killed\b|exit status 137\b|SIGKILL")

CRUCIBLE = """#!/usr/bin/env bash
printf '%s\\n' "${{*@Q}}" >> {log}
exec {binary} "$@"
"""

# Suites that do not know CRUCIBLE_BIN build or run the CLI with Cargo, and the Terraform suite
# takes its provider from a Rust test. Everything else goes to the real Cargo.
CARGO = """#!/usr/bin/env bash
set -euo pipefail
crucible={crucible}
package=
for ((i = 1; i < $#; i++)); do
  [ "${{!i}}" != -- ] || break
  if [ "${{!i}}" = -p ]; then
    next=$((i + 1))
    package="${{!next}}"
  fi
done
case "${{1:-}} $package" in
  "run crucible-cli")
    while [ "$1" != -- ]; do shift; done
    shift
    exec "$crucible" "$@" ;;
  "build crucible-cli")
    target="${{CARGO_TARGET_DIR:-target}}/debug"
    mkdir -p "$target"
    cp -f "$crucible" "$target/crucible"
    exit 0 ;;
  "test crucible-codegen-terraform")
    crate=crates/crucible-codegen-terraform/tests
    out="$CRUCIBLE_TERRAFORM_OUT"
    rm -rf "$out" "$out-channels"
    mkdir -p "$out"
    provider=(--module-path example.com/terraform-provider-inventory --provider-name inventory
      --provider-address registry.terraform.io/example/inventory)
    "$crucible" generate terraform tests/models/terraform-inventory \\
      --bindings "$crate/fixtures/bindings.json" "${{provider[@]}}" --out "$out"
    echo '{{"resources": {{}}}}' > "$out-channels.json"
    "$crucible" generate terraform tests/models/channels \\
      --bindings "$out-channels.json" "${{provider[@]}}" --out "$out-channels"
    cp -R "$out-channels/websocket" "$out/websocket"
    exit 0 ;;
esac
exec {cargo} "$@"
"""


class Workspace:
    """A copy of the reference checkout, and the directories suites write to."""

    def __init__(self, checkout: Path, root: Path):
        self.root = root.resolve()
        self.checkout = self.root / "crucible"
        self.target = self.root / "target"
        self.bin = self.root / "bin"
        if not (self.checkout / ".git").is_dir():
            self.checkout.mkdir(parents=True, exist_ok=True)
            self.git("init", "-q")
        if self.git("rev-parse", "-q", "--verify", "HEAD", check=False) != reference.COMMIT:
            self.git("fetch", "-q", "--depth", "1", str(checkout.resolve()), reference.COMMIT)
            self.git("checkout", "-q", "--force", "--detach", "FETCH_HEAD")

    def git(self, *args: str, check: bool = True) -> str:
        done = subprocess.run(["git", *args], cwd=self.checkout, stdout=subprocess.PIPE, text=True, check=check)
        return done.stdout.strip()

    def clean(self) -> None:
        """Undo what the last suite left in the copy; Cargo's output is kept."""
        self.git("reset", "-q", "--hard", reference.COMMIT)
        self.git("clean", "-qffdx")

    def environment(self, binary: Path, log: Path) -> dict[str, str]:
        cargo = shutil.which("cargo")
        shutil.rmtree(self.bin, ignore_errors=True)
        self.bin.mkdir(parents=True)
        crucible = self.bin / "crucible"
        quote = shlex.quote
        scripts = {crucible: CRUCIBLE.format(log=quote(str(log)), binary=quote(str(binary)))}
        if cargo:
            scripts[self.bin / "cargo"] = CARGO.format(crucible=quote(str(crucible)), cargo=quote(cargo))
        for path, text in scripts.items():
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        # A virtual environment's tools need not be on PATH. A system Python's directory must not
        # be moved up: it holds other versions of the tools the caller chose.
        path = [str(self.bin)]
        if sys.prefix != sys.base_prefix:
            path.append(str(Path(sys.executable).parent))
        env = {
            "npm_config_cache": str(self.root / "npm"),
            "PIP_CACHE_DIR": str(self.root / "pip"),
            "CARGO_BUILD_JOBS": "2",
            # Smaller build output; the Rust repository's CI sets the same.
            "CARGO_INCREMENTAL": "0",
            "CARGO_PROFILE_DEV_DEBUG": "0",
            "CARGO_PROFILE_TEST_DEBUG": "0",
            **os.environ,
            "PATH": os.pathsep.join([*path, os.environ.get("PATH", "")]),
            "CARGO_TARGET_DIR": str(self.target),
            "CRUCIBLE_BIN": str(crucible),
        }
        return env


def docs_from(binary: Path, workspace: Workspace, sink) -> str:
    """The docs-site suite renders golden documents; put this CLI's in their place, or say why not."""
    golden = workspace.checkout / "crates/crucible-codegen-docs/tests/golden"
    for name, (model, audience) in DOCS.items():
        out = workspace.root / "docs" / name
        shutil.rmtree(out, ignore_errors=True)
        done = subprocess.run([str(binary), "generate", "docs", str(workspace.checkout / "tests/models" / model),
                               "--audience", audience, "--out", str(out)], stdout=sink, stderr=sink, check=False)
        if done.returncode:
            return f"generate docs {model}: exit code {done.returncode}"
        shutil.copyfile(out / "describe.json", golden / name / "describe.json")
    return ""


def run_suite(name: str, suite: Suite, cli: str, binary: Path, workspace: Workspace, report: Path,
              timeout: int) -> dict:
    """One run of `suite` with one CLI: whether it passed, and what it asked the CLI for."""
    workspace.clean()
    log = report / f"{name}-{cli}.calls"
    output = report / f"{name}-{cli}.log"
    log.write_text("", encoding="utf-8")
    env = workspace.environment(binary, log)
    script = Path("tools") / suite.script
    command = ["bash" if script.suffix == ".sh" else sys.executable, str(script), *suite.args]
    if name == "cdk":
        shutil.rmtree(workspace.root / "cdk", ignore_errors=True)
        command += ["--work-dir", str(workspace.root / "cdk")]
    # The Rust CLI leaves this behind when it is compiled, which no suite may do.
    fingerprints = workspace.target / "debug/.fingerprint"
    for old in fingerprints.glob("crucible-cli-*"):
        shutil.rmtree(old)
    start = time.monotonic()
    with output.open("w", encoding="utf-8") as sink:
        refused = docs_from(workspace.bin / "crucible", workspace, sink) if name == "docs-site" else ""
        process = subprocess.Popen(command, cwd=workspace.checkout, env=env, stdin=subprocess.DEVNULL,
                                   stdout=sink, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code: int | str = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = f"no result after {timeout} s"
        finally:
            # A suite that stopped early may leave a server behind.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    calls = Counter(command_of(line) for line in log.read_text(encoding="utf-8").splitlines())
    problem = refused or "" if code == 0 else f"exit code {code}" if isinstance(code, int) else code
    tail = output.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    unused = ""
    if code != 0 and (code in (137, -signal.SIGKILL) or any(KILLED.search(line) for line in tail)):
        unused = "it was killed, as when memory runs out; run it again"
    elif any(fingerprints.glob("crucible-cli-*")):
        unused = "it compiled the Rust CLI"
    elif not problem and not calls and not suite.no_cli:
        unused = "it passed without calling the CLI"
    problem = unused or problem
    return {
        "passed": not problem,
        "used": not unused,
        "finished": isinstance(code, int),
        "problem": problem,
        "seconds": round(time.monotonic() - start),
        "calls": dict(sorted(calls.items())),
        "tail": tail if problem else [],
    }


def verdict(blood: dict, rust: dict | None) -> str:
    """What the two runs say together; `rust` is None when Blood's needed no second one."""
    if blood["passed"]:
        return PASSED
    if not blood["used"] or rust is None:
        return BROKEN
    if rust["passed"]:
        return ONLY_BLOOD
    return BOTH if rust["used"] and rust["finished"] else BROKEN


def command_of(line: str) -> str:
    """`generate go` for a logged `'generate' 'go' 'tests/models/weather' …`."""
    words = [word for word in re.findall(r"'([^']*)'", line)[:2] if re.fullmatch(r"[a-z-]+", word)]
    return " ".join(words if words[:1] in (["generate"], ["sdk"]) else words[:1]) or "crucible"


def table(reports: list[dict]) -> str:
    lines = ["| Suite | Result | Calls of the Blood CLI | Seconds | Note |", "|---|---|---|---|---|"]
    for item in sorted(reports, key=lambda item: item["suite"]):
        blood = item.get("blood") or {}
        calls = ", ".join(f"{command} ×{count}" for command, count in blood.get("calls", {}).items())
        note = blood.get("problem") or SUITES[item["suite"]].no_cli
        if rust := (item.get("rust") or {}).get("problem"):
            note += f"; with Rust: {rust}"
        lines.append(f"| {item['suite']} | {item['result']} | {calls or '–'} | {blood.get('seconds', '–')} | {note} |")
    return "\n".join(lines)


def failed(reports: list[dict]) -> int:
    return 1 if any(item["result"] in (ONLY_BLOOD, BROKEN) for item in reports) else 0


def print_table(directory: Path, expected: list[str]) -> int:
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.rglob("*.json"))]
    missing = set(expected) - {item["suite"] for item in reports}
    reports += [{"suite": name, "result": BROKEN} for name in missing]
    print(table(reports))
    return failed(reports)


def unknown_suites(checkout: Path) -> list[str]:
    """Suites of the checkout this runner does not name, so a new one is not missed."""
    known = {suite.script for suite in SUITES.values()} | set(ELSEWHERE)
    return sorted(path.name for path in (checkout / "tools").glob("test-*") if path.name not in known)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("suites", nargs="*", metavar="SUITE", help="suites to run, in this order: " + ", ".join(SUITES))
    parser.add_argument("--checkout", type=Path, default=reference.CHECKOUT, help="Rust checkout, which is only read")
    parser.add_argument("--blood-bin", type=Path, default=CACHE / "crucible-blood")
    parser.add_argument("--rust-bin", type=Path, default=CACHE / f"crucible-rust-{reference.COMMIT[:12]}")
    parser.add_argument("--work", type=Path, default=CACHE / "consumers", help="where the copy and build output go")
    parser.add_argument("--report", type=Path, default=HERE / "reports/consumers", help="where results and logs go")
    parser.add_argument("--timeout", type=int, default=3600, help="seconds one run of a suite may take")
    parser.add_argument("--table", type=Path, metavar="DIR",
                        help="run nothing; print the results found under DIR (and `not run` for a named suite without one)")
    args = parser.parse_args()

    if unknown := set(args.suites) - SUITES.keys():
        parser.error(f"no such suite: {', '.join(sorted(unknown))}; there are {', '.join(SUITES)}")
    if args.table:
        return print_table(args.table, args.suites)
    if not args.suites:
        parser.error("name the suites to run")
    if new := unknown_suites(args.checkout):
        parser.error(f"{args.checkout} has suites this runner does not know: {', '.join(new)}")
    binaries = {"blood": args.blood_bin.resolve(), "rust": args.rust_bin.resolve()}
    for path in binaries.values():
        if not os.access(path, os.X_OK):
            parser.error(f"{path} is not there; `run_parity.py --layer 1` builds both CLIs")

    workspace = Workspace(args.checkout, args.work)
    report = args.report.resolve()
    report.mkdir(parents=True, exist_ok=True)
    results = []
    for name in args.suites:
        def attempt(cli: str) -> dict:
            print(f"[consumers] {name} with the {cli} CLI ...", flush=True)
            outcome = run_suite(name, SUITES[name], cli, binaries[cli], workspace, report, args.timeout)
            print(f"[consumers] {name}: {outcome['problem'] or PASSED} in {outcome['seconds']} s, "
                  f"{sum(outcome['calls'].values())} calls", flush=True)
            for line in outcome["tail"]:
                print(f"    {line}", flush=True)
            return outcome

        item = {"suite": name, "reference": reference.COMMIT, "blood": attempt("blood")}
        if not item["blood"]["passed"] and item["blood"]["used"]:
            item["rust"] = attempt("rust")
        item["result"] = verdict(item["blood"], item.get("rust"))
        (report / f"{name}.json").write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
        results.append(item)
    print(table(results))
    return failed(results)


if __name__ == "__main__":
    sys.exit(main())

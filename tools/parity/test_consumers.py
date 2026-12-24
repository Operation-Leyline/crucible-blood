"""Tests of consumers.py: which result two runs give, and how the Blood CLI gets into a suite."""

import os
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import consumers

PASS = {"passed": True, "used": True, "finished": True}
FAIL = {"passed": False, "used": True, "finished": True}
SLOW = {"passed": False, "used": True, "finished": False}
UNUSED = {"passed": False, "used": False, "finished": True}


def executable(path: Path, text: str) -> Path:
    path.write_text("#!/usr/bin/env bash\n" + text + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class Verdict(unittest.TestCase):
    def test_every_pair(self):
        for blood, rust, expected in [
            (PASS, None, consumers.PASSED),
            (FAIL, PASS, consumers.ONLY_BLOOD),
            (FAIL, FAIL, consumers.BOTH),
            (SLOW, PASS, consumers.ONLY_BLOOD),
            (SLOW, FAIL, consumers.BOTH),
            # The run with Rust says nothing, so it cannot excuse Blood's failure.
            (FAIL, UNUSED, consumers.BROKEN),
            (FAIL, SLOW, consumers.BROKEN),
            (SLOW, SLOW, consumers.BROKEN),
            (UNUSED, None, consumers.BROKEN),
        ]:
            with self.subTest(blood=blood, rust=rust):
                self.assertEqual(consumers.verdict(blood, rust), expected)

    def test_only_a_comparison_passes(self):
        for result, code in [(consumers.PASSED, 0), (consumers.BOTH, 0), (consumers.ONLY_BLOOD, 1), (consumers.BROKEN, 1)]:
            self.assertEqual(consumers.failed([{"result": consumers.PASSED}, {"result": result}]), code, result)


class Run(unittest.TestCase):
    """A run of a small suite; `$CRUCIBLE_BIN` is the logging script around the CLI."""

    def run_suite(self, script: str, timeout: int = 60) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tools").mkdir()
            executable(root / "tools/suite.sh", script)
            cli = executable(root / "cli", "exit 0")
            workspace = types.SimpleNamespace(root=root, checkout=root, target=root / "target", bin=root / "bin",
                                              clean=lambda: None)
            workspace.environment = lambda *args: consumers.Workspace.environment(workspace, *args)
            return consumers.run_suite("suite", consumers.Suite("suite.sh"), "blood", cli, workspace, root, timeout)

    def outcome(self, script: str, **options) -> dict:
        found = self.run_suite(script, **options)
        return {key: found[key] for key in ("passed", "used", "finished")}

    def test_a_suite_that_calls_the_cli(self):
        found = self.run_suite("$CRUCIBLE_BIN generate go tests/models/weather && crucible new x")
        self.assertTrue(found["passed"], found)
        self.assertEqual(found["calls"], {"generate go": 1, "new": 1})
        self.assertEqual(self.outcome("$CRUCIBLE_BIN check m; exit 3"), FAIL)

    def test_a_suite_that_says_nothing(self):
        self.assertEqual(self.outcome("exit 0"), UNUSED)
        self.assertEqual(self.outcome("$CRUCIBLE_BIN check m; exit 137"), UNUSED)
        self.assertEqual(self.outcome("$CRUCIBLE_BIN check m; kill -9 $$"), UNUSED)
        # A build inside the suite was killed, and the suite itself only failed.
        for line in [
            "bin/cargo: line 164: 1864207 Killed   ( exec cargo )",
            "subprocess.CalledProcessError: Command '['cargo']' returned non-zero exit status 137.",
            "subprocess.CalledProcessError: Command '['cargo']' died with <Signals.SIGKILL: 9>.",
            "process didn't exit successfully: `rustc` (signal: 9, SIGKILL: kill)",
        ]:
            with self.subTest(line=line):
                self.assertEqual(self.outcome(f"$CRUCIBLE_BIN check m; cat <<'END'\n{line}\nEND\nexit 1"), UNUSED)
                self.assertEqual(self.outcome(f"$CRUCIBLE_BIN check m; cat <<'END'\n{line}\nEND\nexit 0"), PASS)
        self.assertEqual(self.outcome("$CRUCIBLE_BIN check m; mkdir -p target/debug/.fingerprint/crucible-cli-1"), UNUSED)
        self.assertEqual(self.outcome("$CRUCIBLE_BIN check m; sleep 60", timeout=1), SLOW)


class Environment(unittest.TestCase):
    def test_the_callers_tools_come_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = types.SimpleNamespace(root=root, target=root / "target", bin=root / "bin")

            def path() -> list[str]:
                with mock.patch.dict(os.environ, PATH="/chosen:/usr/bin"):
                    return consumers.Workspace.environment(workspace, root / "cli", root / "log")["PATH"].split(":")

            with mock.patch.multiple(consumers.sys, executable="/usr/bin/python3", prefix="/usr", base_prefix="/usr"):
                self.assertEqual(path(), [str(root / "bin"), "/chosen", "/usr/bin"])
            with mock.patch.multiple(consumers.sys, executable="/venv/bin/python3", prefix="/venv", base_prefix="/usr"):
                self.assertEqual(path(), [str(root / "bin"), "/venv/bin", "/chosen", "/usr/bin"])


class Cargo(unittest.TestCase):
    def test_only_the_cli_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crucible = executable(root / "crucible", 'echo blood "$@"')
            real = executable(root / "real", 'echo cargo "$@"')
            script = consumers.CARGO.format(crucible=crucible, cargo=real)
            cargo = root / "cargo"
            cargo.write_text(script, encoding="utf-8")
            cargo.chmod(0o755)
            built = root / "target/debug/crucible"
            for line, output, builds in [
                ("run -q -p crucible-cli -- generate ts m --out o", "blood generate ts m --out o", False),
                ("run --locked -q -p crucible-cli -- sdk plan -- -p x", "blood sdk plan -- -p x", False),
                ("build -p crucible-cli --locked", "", True),
                ("build -q -p crucible-cli --locked", "", True),
                ("package --workspace --exclude crucible-cli", "cargo package --workspace --exclude crucible-cli", False),
                ("run -q -- -p crucible-cli", "cargo run -q -- -p crucible-cli", False),
                ("build -q -p weather-service", "cargo build -q -p weather-service", False),
                ("build", "cargo build", False),
                ("", "cargo", False),
            ]:
                with self.subTest(line=line), mock.patch.dict(os.environ, CARGO_TARGET_DIR=str(root / "target")):
                    done = subprocess.run([cargo, *line.split()], capture_output=True, text=True, check=True)
                    self.assertEqual(done.stdout.strip(), output)
                    self.assertEqual(built.exists(), builds)
                    built.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

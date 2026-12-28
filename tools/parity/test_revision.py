"""Tests of the two commits the Blood CLI carries: the reference's, and its own, which
`tools/build_cli.sh` stamps.

    python3 -m unittest discover -s tools/parity
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import reference
import run_parity

ROOT = Path(__file__).resolve().parents[2]
REVISION = Path("compiler/revision/revision.blood")
# "Builds" the source it is run on by copying the revision file, and its options beside it.
FAKE_BLOOD = f"""#!/bin/sh
[ "$1 $2 $3" = "build crucible.cli.main -o" ] || exit 9
cp {REVISION} "$4"
shift 4
echo "$*" > "$OPTIONS"
echo "$BLOOD_DB" > "$OPTIONS.db"
"""


class Reference(unittest.TestCase):
    def test_the_cli_and_the_harness_name_one_commit(self) -> None:
        named = re.findall(r'const REFERENCE_REVISION: str = "(.*)"', (ROOT / REVISION).read_text())
        self.assertEqual(named, [reference.COMMIT])

    def test_blood_pins_match_the_workspace(self) -> None:
        [version] = re.findall(r'toolchain: "([0-9.]+)"', (ROOT / "workspace.blood").read_text())
        self.assertIn(f'const BLOOD_TOOLCHAIN: str = "{version}"', (ROOT / REVISION).read_text())
        for workflow in ("ci", "consumers"):
            text = (ROOT / f".github/workflows/{workflow}.yml").read_text()
            self.assertIn(f'BLOOD_VERSION: "{version}"', text)
        self.assertIn(f"(Blood {version})", (ROOT / ".github/workflows/ci.yml").read_text())
        refs = re.findall(r'ref: "refs/tags/v([^"]+)"', (ROOT / "package.lock").read_text())
        self.assertEqual(set(refs), {version})


class Stamp(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.root = self.home / "checkout"
        for folder in ["codegen", "runtime", "apps", "tools/sdk_release", "tools/host_support", "docs"]:
            (self.root / folder).mkdir(parents=True)
            (self.root / folder / "a.blood").write_text("a\n")
        (self.root / REVISION).parent.mkdir(parents=True)
        for file in ["workspace.blood", "package.lock", str(REVISION), "tools/build_cli.sh"]:
            shutil.copy(ROOT / file, self.root / file)
        (self.home / "bin").mkdir()
        (self.home / "bin/blood").write_text(FAKE_BLOOD)
        (self.home / "bin/blood").chmod(0o755)

    def git(self, at: Path, *args: str) -> str:
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        return subprocess.run(["git", *identity, *args], cwd=at, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, at: Path) -> str:
        self.git(at, "init", "-q")
        self.git(at, "add", "-A")
        self.git(at, "commit", "-q", "-m", "x")
        return self.git(at, "rev-parse", "HEAD")

    def built(self, *options: str) -> str:
        """What the build script compiled into `BUILD_REVISION`."""
        out, given = self.home / "new/crucible", self.home / "options"
        env = {**os.environ, "PATH": f"{self.home}/bin:{os.environ['PATH']}", "OPTIONS": str(given)}
        subprocess.run([self.root / "tools/build_cli.sh", "new/crucible", *options], cwd=self.home, env=env, check=True, capture_output=True)
        self.assertEqual(given.read_text(), " ".join(options) + "\n")
        [value] = re.findall(r"const BUILD_REVISION: Option<str> = (.*)", out.read_text())
        return value

    def test_parity_build_prefers_the_selected_toolchain(self) -> None:
        default = self.home / ".blood/bin"
        default.mkdir(parents=True)
        (default / "blood").write_text("#!/bin/sh\nexit 1\n")
        (default / "blood").chmod(0o755)
        env = {"HOME": str(self.home), "PATH": f"{self.home}/bin:{os.environ['PATH']}", "OPTIONS": str(self.home / "options")}
        with mock.patch.dict(os.environ, env), mock.patch.object(run_parity, "CACHE_DIR", self.home / "cache"):
            built = run_parity.resolve_blood_bin("--blood-bin", None, "cli", ["blood", "build", "crucible.cli.main", "-o"])
        self.assertEqual(built.read_text(), (ROOT / REVISION).read_text())

    def test_committed_source_names_its_commit(self) -> None:
        commit = self.commit(self.root)
        self.assertEqual(self.built("--dev"), f'.Some("{commit}")')
        # What the CLI is not compiled from does not count, and the checkout stays as it was.
        (self.root / "docs/a.blood").write_text("b\n")
        self.assertEqual(self.built(), f'.Some("{commit}")')
        self.assertEqual(self.git(self.root, "status", "--porcelain"), "M docs/a.blood")

    def test_stamped_build_discards_its_temporary_store(self) -> None:
        self.commit(self.root)
        with (self.home / "bin/blood").open("a") as fake:
            fake.write('mkdir -p "$BLOOD_DB" && touch "$BLOOD_DB/compiled"\n')
        with mock.patch.dict(os.environ, BLOOD_DB="", TMPDIR=str(self.home)):
            self.built()
        store = (self.home / "options.db").read_text().strip()
        self.assertTrue(store)
        self.assertFalse(Path(store).exists())

    def test_uncommitted_source_names_none(self) -> None:
        self.commit(self.root)
        (self.root / "apps/new.blood").write_text("new\n")
        self.assertEqual(self.built("--dev"), ".None")
        (self.root / "apps/new.blood").unlink()
        (self.root / "apps/a.blood").write_text("changed\n")
        self.assertEqual(self.built(), ".None")

    def test_a_revision_file_without_the_declaration_stops_the_build(self) -> None:
        file = self.root / REVISION
        file.write_text(file.read_text().replace("BUILD_REVISION: Option<str> = .None", "BUILD_REVISION: std.Option<str> = .None"))
        self.commit(self.root)
        with self.assertRaises(subprocess.CalledProcessError) as stopped:
            self.built()
        self.assertIn(b"has no BUILD_REVISION to stamp", stopped.exception.stderr)
        self.assertFalse((self.home / "new/crucible").exists())

    def test_source_outside_its_own_repository_names_none(self) -> None:
        self.assertEqual(self.built(), ".None")
        self.commit(self.home)
        self.assertEqual(self.built(), ".None")


if __name__ == "__main__":
    unittest.main()

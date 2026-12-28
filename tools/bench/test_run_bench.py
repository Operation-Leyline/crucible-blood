"""The clean and incremental build measurements must use different cache policies."""

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import run_bench


class BuildStore(unittest.TestCase):
    def test_only_incremental_builds_reuse_the_store(self):
        with tempfile.TemporaryDirectory() as root:
            store = Path(root) / "store"
            foreign = Path(root) / "other"
            foreign.mkdir()
            with mock.patch.dict("os.environ", BLOOD_DB=str(foreign)):
                clean = run_bench.blood_build_env(store, clean=True)
                self.assertEqual(clean["BLOOD_DB"], str(store))
                self.assertEqual(clean["BLOOD_OBJ_CACHE"], "0")
                store.mkdir()
                (store / "compiled").touch()
                warm = run_bench.blood_build_env(store, clean=False)
                self.assertTrue((Path(warm["BLOOD_DB"]) / "compiled").exists())
                run_bench.blood_build_env(store, clean=True)
                self.assertFalse(store.exists())
                self.assertTrue(foreign.exists())


class Workspaces(unittest.TestCase):
    """Each benchmark workspace holds every Crucible package that one of its packages names."""

    def missing(self, prepare, *args):
        def generate(_work, _side, _model, out, _options):
            Path(out).mkdir(parents=True)
            (Path(out) / "crucible_service.blood").write_text("namespace model\n")
            return True, ""

        with tempfile.TemporaryDirectory() as root:
            faked = {"WORK": Path(root) / "work", "ensure_generator": lambda: Path(root) / "driver", "run_blood": lambda *_a, **_k: ""}
            with mock.patch.dict(prepare.__globals__, faked), mock.patch.object(run_bench.verify, "generate", generate):
                work = prepare(Path(root) / "rust", *[Path(root) / a for a in args])
            members = re.search(r"(?s)members: \[(.*?)\]", (work / "workspace.blood").read_text()).group(1)
            packages = [(f / "package.blood").read_text() for m in re.findall(r'"([^"]+)"', members) for f in work.glob(m) if (f / "package.blood").is_file()]
            held = {re.search(r'name: "([^"]+)"', text).group(1) for text in packages}
            named = {name for text in packages for name in re.findall(r'Dep \{ name: "(crucible\.[^"]+)"', text)}
            self.assertIn("crucible.server", held)
            return sorted(named - held)

    def test_the_server_workspace(self):
        self.assertEqual(self.missing(run_bench.prepare_blood_workspace), [])

    def test_the_build_workspace(self):
        self.assertEqual(self.missing(run_bench.prepare_blood_service_build_dir, "build"), [])


class Ports(unittest.TestCase):
    def test_a_free_port_is_picked(self):
        self.assertGreater(run_bench.pick_free_port(), 0)

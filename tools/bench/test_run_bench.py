"""The clean and incremental build measurements must use different cache policies."""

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

"""Tests for e2e/run.py's Tally per-pairing and overall totals."""

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "e2e") not in sys.path:
    sys.path.insert(0, str(REPO / "e2e"))
SPEC = importlib.util.spec_from_file_location("e2e_run", REPO / "e2e/run.py")
E2E_RUN = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(E2E_RUN)


class TallyTotals(unittest.TestCase):
    def test_sums_by_pairing_and_overall(self):
        tally = E2E_RUN.Tally()
        with contextlib.redirect_stdout(io.StringIO()):
            tally.group = "wire"
            tally.add("weather: answers of Rust and Blood compared", 4000, 0)
            tally.add("shop: answers of Rust and Blood compared", 381, 0)
            tally.group = "lambda"
            tally.add("weather_lambda: answers of Rust and Blood compared", 500, 0)
            tally.add("errors_lambda: answers of Rust and Blood compared", 240, 0)
            tally.group = "known-differences"
            tally.add("accepted differences from Rust that still show", 12, 0)
            tally.group = None

        self.assertEqual(
            tally.by_group(),
            [("wire", 4381, 0), ("lambda", 740, 0), ("known-differences", 12, 0)],
        )
        self.assertEqual(tally.totals(), (5133, 0))
        self.assertFalse(tally.failed())

        summary = tally.format_summary()
        self.assertIn(" 4381 passed   0 failed  pairing wire", summary)
        self.assertIn("  740 passed   0 failed  pairing lambda", summary)
        self.assertIn("   12 passed   0 failed  pairing known-differences", summary)
        self.assertIn(" 5133 passed   0 failed  overall", summary)

    def test_failed_counts_propagate_to_pairing_and_overall(self):
        tally = E2E_RUN.Tally()
        with contextlib.redirect_stdout(io.StringIO()):
            tally.group = "ts-blood"
            tally.add("weather", 10, 1, "boom")
            tally.add("runner", 5, 0)
            tally.group = None

        self.assertEqual(tally.by_group(), [("ts-blood", 15, 1)])
        self.assertEqual(tally.totals(), (15, 1))
        self.assertTrue(tally.failed())

    def test_empty_or_zero_passed_row_fails(self):
        empty = E2E_RUN.Tally()
        self.assertTrue(empty.failed())
        zero = E2E_RUN.Tally()
        with contextlib.redirect_stdout(io.StringIO()):
            zero.group = "shop"
            zero.add("shop-v1", 0, 0)
        self.assertTrue(zero.failed())

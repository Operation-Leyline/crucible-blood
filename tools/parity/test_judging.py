"""Tests of judging.py and run_parity.py: which differences pass, and that a listed one must show."""

import contextlib
import io
import random
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import commands
import judging
import language_server
import layer4
import mutations
import run_parity
from judging import Case, Known, Outcome, Verdict

CASE = Case("check", "weather", [["check"]])


def said(err: str, code: int = 1, tree: dict[str, bytes] | None = None) -> Outcome:
    return Outcome([code], [""], [err], tree or {})


def judged(rust: Outcome, blood: Outcome, *known: Known) -> Verdict:
    with mock.patch.object(judging, "KNOWN", list(known)):
        return judging.verdict(CASE, rust, blood, 0.0)


class Verdicts(unittest.TestCase):
    def test_every_part_is_compared(self):
        same = Outcome([1], ["out"], ["err"], {"file": b"text"})
        self.assertEqual(judged(same, same).status, "pass")
        for other in [
            Outcome([0], ["out"], ["err"], {"file": b"text"}),
            Outcome([1], ["other"], ["err"], {"file": b"text"}),
            Outcome([1], ["out"], ["other"], {"file": b"text"}),
            Outcome([1], ["out"], ["err"], {"file": b"other"}),
            Outcome([1], ["out"], ["err"], {}),
        ]:
            with self.subTest(other=other):
                self.assertEqual(judged(same, other).status, "fail")

    def test_a_listed_difference_must_explain_everything(self):
        known = Known("check", "*", "worded apart", r"(?<=error: ).*")
        self.assertEqual(judged(said("error: a"), said("error: b"), known).status, "known")
        self.assertEqual(judged(said("error: a\nx"), said("error: b\ny"), known).status, "fail")
        self.assertEqual(judged(said("error: a"), said("error: b", code=2), known).status, "fail")

    def test_it_belongs_to_its_cases(self):
        for known in [Known("diff", "*", "", "a|b"), Known("check", "other", "", "a|b")]:
            self.assertEqual(judged(said("a"), said("b"), known).status, "fail")

    def test_it_may_belong_to_one_side(self):
        known = Known("check", "*", "Rust stops", "stopped", "went on", only="rust")
        self.assertEqual(judged(said("stopped"), said("went on"), known).status, "known")
        self.assertEqual(judged(said("went on"), said("stopped"), known).status, "fail")

    def test_a_whole_case_differs_only_when_blood_says_so(self):
        known = Known("check", "*", "refused", when="too deep$")
        self.assertEqual(judged(said("", code=0), said("groups nest too deep"), known).status, "known")
        self.assertEqual(judged(said("", code=0), said("something else"), known).status, "fail")

    def test_only_what_differs_counts_as_shown(self):
        same = Known("check", "*", "on both sides", "crucible")
        apart = Known("check", "*", "apart", "a|b")
        self.assertEqual(judged(said("crucible a"), said("crucible b"), same, apart).known, [apart])


class Unseen(unittest.TestCase):
    def test_a_listed_difference_no_case_shows_fails(self):
        shown, gone = Known("check", "*", "shown", "a|b"), Known("check", "*", "gone", "c")
        elsewhere = Known("diff", "*", "of another group", "d")
        verdict = judged(said("a"), said("b"), shown)
        with mock.patch.object(judging, "KNOWN", [shown, gone, elsewhere]):
            failures = judging.unseen("check", [verdict])
            self.assertEqual([(f.status, "gone" in f.detail) for f in failures], [("fail", True)])
            for whole, failed in [(True, 1), (False, 0)]:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(run_parity.run_layer(1, [("check", [verdict])], whole).failed, failed)

    def test_every_listed_difference_belongs_to_a_group(self):
        groups = {
            *layer4.TARGETS, *layer4.GROUPS, *language_server.GROUPS, *mutations.SIZES,
            *(group for groups in commands.LAYERS.values() for group in groups),
        }
        for known in judging.KNOWN:
            self.assertIn(known.group, groups)
            self.assertTrue(known.reason)

    def test_toml_wording_hides_no_other_message(self):
        known = [known for known in judging.KNOWN if known.group == "mutated policies"]
        case = Case("mutated policies", "0: x", [])
        with mock.patch.object(judging, "KNOWN", known):
            for rust, blood, whole in [
                ("invalid key", "invalid character at the start of a key", True),
                ("invalid string\nexpected `\"`, `'`", "expected a value", True),
                ("", "expected a value", True),
                ("unknown field `x`, expected one of `rules`", "expected a value", False),
                ("invalid type: integer `5`, expected a string", "expected a value", False),
                ("invalid key", "`rules.naming` has no `x`", False),
            ]:
                with self.subTest(rust=rust, blood=blood):
                    sides = [said(f"p.toml: {text}\n") for text in (rust, blood)]
                    self.assertEqual(judging.explained(case, *sides)[1], whole)


class Mutations(unittest.TestCase):
    def test_cases_follow_from_the_seed(self):
        with tempfile.TemporaryDirectory() as repo:
            (Path(repo) / "crates/x").mkdir(parents=True)
            (Path(repo) / "crates/x/t.rs").write_text('let a = "operation A {}"; let b = r#"operation B {}"#;', encoding="utf-8")

            def names(group: str, seed: int, scale: int) -> list[str]:
                return [case.name for case in mutations.cases(group, Path(repo), seed, scale)]

            routine = names("patterns", 1, 1)
            self.assertEqual(routine, names("patterns", 1, 1))
            self.assertNotEqual(routine, names("patterns", 2, 1))
            # A longer run starts with the cases of a routine one.
            self.assertEqual(routine, names("patterns", 1, 2)[: len(routine)])
            self.assertEqual(len(names("texts of tests", 1, 1)), 4)

    def test_member_changes_compare_distinct_models_both_ways(self):
        def pairs(seed):
            result = {}
            for case in mutations.member_changes(seed):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    case.setup(root)
                    before, after = [(root / side / "shop.cru").read_text() for side in ("old", "new")]
                self.assertNotEqual(before, after)
                self.assertIn(["diff", "old", "new", "--json"], case.commands)
                self.assertIn(["diff", "new", "old", "--json"], case.commands)
                self.assertNotIn(case.name, result)
                result[case.name] = (before, after)
            return result

        self.assertEqual(pairs(1), pairs(1))
        self.assertNotEqual(pairs(1), pairs(2))

    def test_edits_count_utf16_units(self):
        place = {"start": {"line": 1, "character": 2}, "end": {"line": 1, "character": 3}}
        self.assertEqual(language_server.applied("a\n🦀b\n", [{"range": place, "newText": "c"}]), "a\n🦀c\n")
        whole = {"start": {"line": 0, "character": 0}, "end": {"line": 9, "character": 0}}
        self.assertEqual(language_server.applied("a\nb", [{"range": whole, "newText": "c\n"}]), "c\n")


# A language server that answers nothing to everything, but for what {when} does.
SERVER = """#!/usr/bin/env python3
import json, sys, time
def send(message):
    body = json.dumps(message).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body)
    sys.stdout.buffer.flush()
while header := sys.stdin.buffer.readline():
    sys.stdin.buffer.readline()
    asked = json.loads(sys.stdin.buffer.read(int(header.split(b":")[1])))
    method = asked["method"]
    {when}
    if "id" in asked:
        send({"id": asked["id"], "result": None})
    if method == "exit":
        sys.exit(0)
"""


class Sessions(unittest.TestCase):
    def test_session_preserves_a_sibling_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, types = root / "service", root / "types"
            model.mkdir()
            types.mkdir()
            manifest = '[model]\nnamespace = "shop"\n[model.dependencies]\nshared = { path = "../types" }\n'
            (model / "crucible.toml").write_text(manifest)
            (types / "crucible.toml").write_text('[model]\nnamespace = "shared"\n')
            (types / "name.cru").write_text("string Name\n")
            scratch = root / "session"
            scratch.mkdir()

            language_server.copy_session_model(model, scratch)
            self.assertEqual((scratch / "m/crucible.toml").read_text(), manifest)
            self.assertEqual((scratch / "types/name.cru").read_text(), "string Name\n")

    def held(self, when: str) -> Verdict:
        """A session of a server that behaves with one that also does `when`."""
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(language_server, "PATIENCE", 1.0):
            root = Path(directory)
            (root / "model").mkdir()
            (root / "model/crucible.toml").write_text(mutations.MANIFEST)
            (root / "model/a.cru").write_text("struct A {\n a: string\n}\n")
            for name, does in [("good", "pass"), ("odd", when)]:
                (root / name).write_text(SERVER.replace("{when}", does))
                (root / name).chmod(0o755)
            servers = [root / "good", root / "odd"]
            return language_server.hold_session(Case("sessions", "x", []), root / "model", random.Random(1), servers, root, Counter())

    def test_equal_servers_pass(self):
        self.assertEqual(self.held("pass").status, "pass")

    def test_a_server_that_ends_between_questions_fails(self):
        for method in ["initialized", "textDocument/didOpen", "textDocument/didChange"]:
            verdict = self.held(f'if method == "{method}": sys.exit(3)')
            self.assertEqual(verdict.status, "fail", method)
            self.assertIn("the server stopped with exit code 3", verdict.detail)

    def test_a_server_that_does_not_answer_or_never_rests_fails(self):
        for when, why in [
            ('if method == "textDocument/documentSymbol": continue', "did not answer textDocument/documentSymbol"),
            ('while method == "initialized": pass', "never came to rest"),
            ('while method == "initialized": send({"method": "window/logMessage"}); time.sleep(0.02)', "never came to rest"),
        ]:
            verdict = self.held(when)
            self.assertEqual(verdict.status, "fail", when)
            self.assertIn(why, verdict.detail)


if __name__ == "__main__":
    unittest.main()

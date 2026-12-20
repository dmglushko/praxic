"""Compiler feedback stays separate from proof acceptance and replay."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client as px
from praxic_evidence import lean_sandbox

TOOLCHAIN = os.environ.get("PRAXIC_LEAN_TOOLCHAIN")


class Drafts(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = px.open(home / "study")
        self.base = home / "src"
        self.base.mkdir()
        (self.base / "Data.lean").write_text("-- yes")

    def test_bad_inputs_and_existing_draft_are_left_alone(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            for candidates in ([], "a", [None], ["  "]):
                with self.subTest(candidates=candidates), self.assertRaises(px.Error):
                    self.p.lean.check_drafts(self.base, candidates, toolchain=self.base)
            path = self.base / "Draft.lean"
            path.write_text("original")
            with self.assertRaisesRegex(px.Error, "already exists"):
                self.p.lean.check_drafts(self.base, ["replacement"], toolchain=self.base)
            self.assertEqual(path.read_text(), "original")

    def run_batch(self, output):
        headers = b'{"imports":[{"errors":[],"result":{"imports":[]}}]}'
        candidates = ['#eval IO.print "ok"', "example : False := by decide"]
        with (
            patch("os.getuid", return_value=1000),
            patch("os.geteuid", return_value=1000),
            patch("subprocess.run") as run,
            patch.object(lean_sandbox, "inspector", side_effect=AssertionError("unexpected check")),
        ):
            run.side_effect = [
                subprocess.CompletedProcess([], 0, lean_sandbox.VERSION, b""),
                subprocess.CompletedProcess([], 0, headers, b""),
                output,
            ]
            reply = self.p.request(
                {
                    "schema": px.SCHEMA,
                    "operation": "lean.check_drafts",
                    "args": {
                        "directory": str(self.base),
                        "candidates": candidates,
                        "toolchain": str(self.base),
                    },
                }
            )
            self.assertEqual(run.call_count, 3)
            command = run.call_args.args[0]
            self.assertIn("--unshare-all", command)
            self.assertEqual(command[-4:], ["Data.lean", "--", ".drafts/0", ".drafts/1"])
            self.assertNotIn(candidates[0], command)
            return reply

    def test_single_sandbox_and_ordered_compiler_output(self):
        reply = self.run_batch(
            subprocess.CompletedProcess([], 0, b"\0".join([b"ok", b"0", b"error", b"1", b""]), b"")
        )
        self.assertEqual(reply.exit_code, 0)
        self.assertEqual(
            reply.result,
            [{"compiled": True, "output": "ok"}, {"compiled": False, "output": "error"}],
        )

    def test_no_partial_results_on_failure(self):
        for result, code in (
            (subprocess.TimeoutExpired("lean", 90), "lean_timeout"),
            (subprocess.CompletedProcess([], 1, b"", b"bad dependency"), "lean_import"),
            (
                subprocess.CompletedProcess(
                    [], 0, b"\0".join([b"extra", b"marker", b"0", b"error", b"1", b""]), b""
                ),
                "lean_import",
            ),
        ):
            with self.subTest(code=code):
                reply = self.run_batch(result)
                self.assertEqual(reply.causes[0].code, code)
                self.assertNotIn("result", reply)

    @unittest.skipUnless(TOOLCHAIN, "requires Lean")
    def test_feedback_then_one_clean_import_for_two_goals(self):
        p = self.p
        first = p.state("First", "True", scope="logic", lean=False)
        second = p.state("Second", "True ∧ True", scope="logic", lean=False)
        p.lean.export(self.base, targets={"one": first, "two": second})
        prefix = "import Praxic\nopen Praxic\ntheorem a : one := True.intro\ntheorem b : two := "
        sources = [prefix + term for term in ("a", "by sorry", "⟨a, a⟩")]
        pin = p.snapshot()
        before = {f: f.read_bytes() for f in self.base.iterdir()}
        results = p.lean.check_drafts(self.base, sources, toolchain=TOOLCHAIN)
        self.assertEqual([r.compiled for r in results], [False, True, True])
        self.assertIn("Draft.lean:4:", results[0].output)
        self.assertIn("sorry", results[1].output)
        self.assertEqual(results[2].output, "")
        self.assertEqual(p.snapshot(), pin)
        self.assertEqual({f: f.read_bytes() for f in self.base.iterdir()}, before)
        (self.base / "Draft.lean").write_text(sources[2])
        result = p.lean.import_project(self.base, toolchain=TOOLCHAIN)
        self.assertEqual(result.statements["a"].id, first.id)
        self.assertEqual(result.statements["b"].id, second.id)
        audit = p.verify(second, snapshot=p.snapshot(), require_fresh=True, lean=TOOLCHAIN)
        self.assertTrue(audit.replay.ok)
        self.assertEqual(audit.replay.lean_runs, 1)
        self.assertEqual(audit.replay.replayed_proofs, 2)

    @unittest.skipUnless(TOOLCHAIN, "requires Lean")
    def test_include_str_change_invalidates_feedback_at_import(self):
        # Claim reads Data without importing it. An import-graph cache missed this edit.
        (self.base / "Sub").mkdir()
        (self.base / "Sub/Claim.lean").write_text(
            'theorem claim : (include_str ".." / "Data.lean") = "-- yes" := by decide\n'
        )
        source = "import Sub.Claim\ntheorem derived : True := True.intro\n"
        (draft,) = self.p.lean.check_drafts(self.base, [source], toolchain=TOOLCHAIN)
        self.assertTrue(draft.compiled, draft.output)
        (self.base / "Data.lean").write_text("-- no")
        (self.base / "Draft.lean").write_text(source)
        with self.assertRaisesRegex(px.Error, "Claim.lean") as caught:
            self.p.lean.import_project(self.base, toolchain=TOOLCHAIN)
        self.assertEqual(caught.exception.code, "lean_import")

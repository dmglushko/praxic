"""Compiler feedback stays separate from proof acceptance and replay."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client as px
from praxic_evidence import lean_drafts, lean_sandbox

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

    def run_batch(self, outputs):
        candidates = ['#eval IO.print "ok"', "example : False := by decide"]
        with (
            patch("os.getuid", return_value=1000),
            patch("os.geteuid", return_value=1000),
            patch("subprocess.run") as run,
            patch.object(lean_sandbox, "inspector", side_effect=AssertionError("unexpected check")),
        ):

            def execute(cmd, *, stdout, stderr, **kwargs):
                self.assertIn("--unshare-all", cmd)
                self.assertNotIn("--bind", cmd)
                if "--version" in cmd:
                    stdout.write(lean_sandbox.VERSION)
                elif "--deps-json" in cmd:
                    stdout.write(b'{"imports":[{"errors":[],"result":{"imports":[]}}]}')
                elif "build" in cmd:
                    stdout.write(b"2\nab-\n-\n-\n1\ni")
                else:
                    self.assertIn("/tmp/project/Data.olean", cmd)
                    self.assertIn("/tmp/project/Draft.lean", cmd)
                    self.assertNotIn(candidates[0], cmd)
                    result = outputs.pop(0)
                    if isinstance(result, Exception):
                        stderr.write(b"Draft.lean:1:0: warning: before interruption")
                        raise result
                    stdout.write(result[0])
                    stderr.write(result[1])
                return subprocess.CompletedProcess(cmd, 0)

            run.side_effect = execute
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
            self.assertEqual(run.call_count, 5)
            return reply

    def test_one_build_separate_sandboxes_and_ordered_compiler_output(self):
        reply = self.run_batch([(b"0", b"ok\x00"), (b"1", b"error")])
        self.assertEqual(reply.exit_code, 0)
        self.assertEqual(
            reply.result,
            [{"compiled": True, "output": "ok\x00"}, {"compiled": False, "output": "error"}],
        )

    def test_no_partial_results_on_failure(self):
        for result, code in (
            (subprocess.TimeoutExpired("lean", 90), "lean_timeout"),
            ((b"139", b"compiler crash"), "lean_import"),
            (OSError("cannot start sandbox"), "lean_unavailable"),
        ):
            with self.subTest(code=code):
                reply = self.run_batch([(b"0", b""), result])
                cause = reply.causes[0]
                self.assertEqual(cause.code, code)
                self.assertIsNone(reply.result)
                if code == "lean_timeout":
                    self.assertEqual(cause.diagnostics.outcome, "timeout")
                    self.assertEqual(cause.diagnostics.messages[0].message, "before interruption")
                elif code == "lean_unavailable":
                    self.assertEqual(cause.diagnostics.outcome, "toolchain")
                else:
                    self.assertIn("139", cause.message)

    def test_long_build_failure_and_timeout_keep_the_first_error(self):
        files = {"Data.lean": b"theorem wrong : False := by decide\n"}
        log = (
            "praxic-stage: lean Data.lean\n"
            "Data.lean:1:25: error: unsolved goals\n"
            "⊢ False\n" + "π" * 9000 + "\nData.lean:2:0: error: another error"
        ).encode()

        def run(*args, stdout, stderr, **kwargs):
            stdout.write(b"partial binary artifact")
            stderr.write(log)
            if timeout:
                raise subprocess.TimeoutExpired("lean", 90)
            return subprocess.CompletedProcess(args, 1)

        for timeout in (False, True):
            with self.subTest(timeout=timeout), patch("subprocess.run", side_effect=run):
                with self.assertRaises(px.Error) as caught:
                    lean_drafts._run(["lean"], files, 90, stage="build")
                failure = caught.exception
                self.assertLessEqual(len(str(failure)), 8192)
                diagnostics = failure.diagnostics
                self.assertEqual(diagnostics["stage"], "lean")
                self.assertEqual(diagnostics["file"], "Data.lean")
                self.assertEqual(diagnostics["outcome"], "timeout" if timeout else "unsolved_goals")
                self.assertEqual(diagnostics["messages"][0]["near_declaration"], "wrong")
                self.assertNotIn("binary artifact", str(diagnostics))

    def test_reject_incomplete_or_extra_base_outputs(self):
        for data in (b"-\n", b"100\nab", b"0\n", b"2\nabextra", b"bad\n", b"9999999999\n"):
            with self.subTest(data=data), self.assertRaises(px.Error):
                lean_drafts._products(["Data.olean"], data)

    def test_missing_optional_products_only(self):
        optional = ["Data.olean.server", "Data.olean.private", "Data.ir"]
        self.assertEqual(lean_drafts._products(optional, b"-\n" * 3), {})
        with self.assertRaisesRegex(px.Error, "Data.ilean"):
            lean_drafts._products(["Data.ilean"], b"-\n")

    def test_output_limit(self):
        with patch.object(lean_sandbox, "FILE_LIMIT", 128):
            reply = self.run_batch([(b"0", b"ok"), (b"0", b"x" * 128)])
            self.assertEqual(reply.causes[0].code, "lean_output_limit")
            self.assertIn("draft stderr", reply.causes[0].message)

    def test_retargeted_toolchain_rebuilds_the_base(self):
        release = self.base.parent / "release"
        release.symlink_to(self.base, target_is_directory=True)
        with (
            patch.object(lean_drafts, "_build", return_value={}) as build,
            patch.object(lean_drafts, "_check", return_value=px.Report(compiled=True)),
            self.p.lean.draft_session(self.base, toolchain=release) as session,
        ):
            session.check("one")
            release.unlink()
            release.symlink_to(self.base.parent, target_is_directory=True)
            session.check("two")
            self.assertEqual(
                [call.args[0] for call in build.call_args_list], [self.base, self.base.parent]
            )

    def test_reuse_reset_close_and_recovery(self):
        with (
            patch.object(lean_drafts, "_build", return_value={}) as build,
            patch.object(lean_drafts, "_check", return_value=px.Report(compiled=True)) as check,
            self.p.lean.draft_session(self.base, toolchain=self.base) as session,
        ):
            session.check("one")
            with self.assertRaises(px.Error):
                session.check("")
            session.check_drafts(["two", "another"])
            self.assertEqual(build.call_count, 1)
            session.reset()
            session.check("three")
            self.assertEqual(build.call_count, 2)
            check.side_effect = px.Error("lean_timeout", "timeout")
            with self.assertRaises(px.Error) as caught:
                session.check("four")
            self.assertEqual(caught.exception.code, "lean_timeout")
            check.side_effect = None
            session.check("retry")
            self.assertEqual(build.call_count, 3)
            config = self.base / "lakefile.toml"
            config.write_text('name = "test"')
            session.check("new config")
            config.unlink()
            session.check("removed config")
            self.assertEqual(build.call_count, 5)
            library = self.base / ".lake/packages/sensor/.lake/build/lib/lean/Probe.olean"
            library.parent.mkdir(parents=True)
            for data in [b"v1", b"v1", b"v2"]:
                library.write_bytes(data)
                session.check("library")
            self.assertEqual(build.call_count, 7)
            draft = self.base / "Draft.lean"
            draft.write_text("external edit")
            with self.assertRaisesRegex(px.Error, "already exists"):
                session.check("collision")
            draft.unlink()
            session.check("after collision")
            self.assertEqual(build.call_count, 8)
        session.close()
        with self.assertRaisesRegex(px.Error, "closed"), session:
            self.fail("closed session reopened")
        with self.assertRaisesRegex(px.Error, "closed"):
            session.check("after exit")

    @unittest.skipUnless(TOOLCHAIN, "requires Lean")
    def test_sandbox_output_limit_applies_to_candidate_messages(self):
        with patch.object(lean_sandbox, "FILE_LIMIT", 128 * 1024):
            with self.assertRaisesRegex(px.Error, "draft stderr") as caught:
                self.p.lean.check_drafts(
                    self.base,
                    ["#eval IO.println (String.ofList (List.replicate 150000 'a'))"],
                    toolchain=TOOLCHAIN,
                )
            self.assertEqual(caught.exception.code, "lean_output_limit")

    @unittest.skipUnless(TOOLCHAIN, "requires Lean")
    def test_adaptive_checks_with_private_modules_and_a_real_draft_file(self):
        (self.base / "Data.lean").write_text(
            "module\nprivate def secret : Nat := 42\npublic def answer := secret\n"
        )
        prefix = "import Data\n"
        with (
            patch.object(lean_drafts, "_build", wraps=lean_drafts._build) as build,
            self.p.lean.draft_session(self.base, toolchain=TOOLCHAIN) as session,
        ):
            probe = session.check(
                prefix + '#eval answer\n#eval (System.FilePath.mk "Draft.lean").pathExists\n'
            )
            self.assertTrue(probe.compiled, probe.output)
            number, exists = probe.output.splitlines()
            self.assertEqual(exists, "true")
            result = session.check(prefix + f"theorem t : answer = {int(number)} := by decide\n")
            self.assertTrue(result.compiled, result.output)
            self.assertEqual(build.call_count, 1)
        self.assertFalse((self.base / "Draft.lean").exists())

    @unittest.skipUnless(TOOLCHAIN, "requires Lean")
    def test_rejected_drafts_cannot_leave_files_or_modify_the_base(self):
        candidates = [
            'import Data\n#eval IO.FS.writeFile "scratch" "yes"\nexample : False := True.intro',
            'import Data\n#eval IO.FS.readFile "scratch"',
            'import Data\n#eval IO.FS.writeFile "Data.olean" "overwrite"',
            "import Data\nexample : True := True.intro",
        ]
        batch = self.p.lean.check_drafts(self.base, candidates, toolchain=TOOLCHAIN)
        self.assertEqual([x.compiled for x in batch], [False, False, False, True])
        self.assertIn("scratch", batch[1].output)
        self.assertIn("Data.olean", batch[2].output)
        self.assertEqual(list(self.base.iterdir()), [self.base / "Data.lean"])

    @unittest.skipUnless(TOOLCHAIN, "requires Lean")
    def test_feedback_then_one_clean_import_for_two_goals(self):
        p = self.p
        first = p.state("First", "True", scope="logic", language="restricted")
        second = p.state("Second", "True ∧ True", scope="logic", language="restricted")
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
        audit = p.verify(second, snapshot=p.snapshot(), require_fresh=True, toolchain=TOOLCHAIN)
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
        path = self.base / "Data.lean"
        with self.p.lean.draft_session(self.base, toolchain=TOOLCHAIN) as session:
            self.assertTrue(session.check(source).compiled)
            st = path.stat()
            path.write_text("-- nay")
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            with self.assertRaisesRegex(px.Error, "Claim.lean") as caught:
                session.check(source)
            diagnostic = caught.exception.diagnostics
            self.assertEqual(diagnostic["file"], "Sub/Claim.lean")
            self.assertEqual(diagnostic["messages"][0]["near_declaration"], "claim")
            path.write_text("-- yes")
            self.assertTrue(session.check(source).compiled)
        path.write_text("-- no")
        (self.base / "Draft.lean").write_text(source)
        with self.assertRaisesRegex(px.Error, "Claim.lean") as caught:
            self.p.lean.import_project(self.base, toolchain=TOOLCHAIN)
        self.assertEqual(caught.exception.code, "lean_import")

"""Questions a researcher can ask without first learning the result names."""

import hashlib
import io
import json
import shlex
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from praxic import Error
from praxic.cli import main
from tests.helpers import StudyCase
from tests.unit.test_lean import HAVE_LEAN


class AccessCase(StudyCase):
    def cli(self, *args, code=0):
        out, err = io.TextIOWrapper(io.BytesIO()), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["--root", str(self.root), *args]), code, err.getvalue())
        out.flush()
        self.stderr = err.getvalue()
        if code == 2:
            self.assertEqual(out.buffer.getvalue(), b"")
            return err.getvalue()
        return out.buffer.getvalue().decode()

    def report(self, *args, code=0):
        return json.loads(self.cli("--json", *args, code=code))


class Names(AccessCase):
    def test_check_counts_names_and_verify_counts_unique_content(self):
        self.study.value("first", 7)
        self.study.value("second", 7)
        self.assertEqual(self.report("check")["counts"], {"current": 2})
        self.assertEqual(self.report("verify")["checked"], 1)
        self.assertIn("2 data names", self.cli("check"))
        self.assertIn("1 distinct stored copy", self.cli("verify"))

    def test_check_compares_the_written_claim_text_even_with_a_lean_statement(self):
        s = self.study
        s.claim("fact", "One is positive.", lean="0 < 1")
        report = s.save("out", ["fact"])
        self.assertEqual((self.root / "out/fact").read_bytes(), s.read("fact"))
        self.assertEqual(s.save("out", ["fact"], check=True)["differ"], [])
        self.assertEqual(report["digests"]["fact"], hashlib.sha256(s.read("fact")).hexdigest())
        self.assertNotEqual(report["digests"]["fact"], s.show("fact")["digest"])

    def test_save_reports_expected_hashes_with_source_suffixes_and_explicit_names(self):
        s = self.study
        self.write("input.txt", "ab")
        s.file("source", "input.txt")
        self.upper("source", "result")
        s.run()
        names = {"source": None, "result": "alias"}
        saved = s.save("out", names)
        expected = {"source": hashlib.sha256(b"ab").hexdigest(),
                    "result": hashlib.sha256(b"AB").hexdigest()}
        self.assertEqual(saved["files"], {"source": "source.txt", "result": "alias"})
        self.assertEqual(saved["digests"], expected)
        self.write("out/alias", "different")
        (self.root / "out/source.txt").unlink()
        checked = self.report("save", "out", "--check", "source=source.txt", "result=alias", code=1)
        self.assertEqual(checked["files"], saved["files"])
        self.assertEqual(checked["digests"], expected)
        self.assertEqual((checked["differ"], checked["missing"]), (["result"], ["source"]))
        self.assertEqual((self.root / "out/alias").read_text(), "different")
        self.assertFalse((self.root / "out/source.txt").exists())
        self.assertEqual(self.report("save", "other", "source")["files"], {"source": "source"})

    def test_one_result_and_a_template_with_the_same_name_as_the_operation(self):
        s = self.study
        s.template("count", "cp {x:path} {n}", outputs=["n"])
        s.use("count", name="count", inputs={"x": 4}, outputs={"n": "total"})
        self.upper("count")
        self.assertEqual(s.show("make-plot")["inputs"]["x"], "total")
        self.assertEqual(self.report("plan", "count"), s.plan("total"))
        self.assertEqual(self.report("run", "count")["ran"], ["count"])
        self.assertEqual(self.report("trace", "count"), s.trace("total"))
        self.assertEqual(self.report("affects", "count"), s.affects("total"))
        self.assertEqual(self.report("check", "count"), s.check("total"))
        self.assertTrue(self.report("compare", "count", "total")["same_content"])
        self.assertEqual(self.cli("read", "count"), "4")
        self.assertEqual(Path(self.cli("path", "count").strip()).read_text(), "4")
        self.assertEqual(self.report("save", "out", "count")["files"], {"total": "total"})
        self.assertEqual(self.report("export", "proof", "n=count")["names"], {"n": "total"})
        both = self.report("show", "count")
        self.assertEqual(self.report("show", "count", "--operation"), both["operation"])
        self.assertEqual(self.report("show", "--template", "count"), {"template": both["template"]})
        self.assertEqual(both["operation"]["outputs"], {"n": "total"})
        self.assertIn("operation", self.cli("show", "count"))
        s.template("total", "false {r}", outputs=["r"])
        self.assertEqual(s.show("total")["data"], "total")
        self.assertEqual(s.show("total", kind="template")["template"]["name"], "total")

    def test_outputs_are_separate_and_edits_remain_explicit(self):
        self.solver(threads=(4,))
        s = self.study
        self.assertEqual(self.report("check", "solve4", code=1)["counts"], {"not run": 2})
        for command in ("trace", "affects"):
            results = self.report(command, "solve4")["results"]
            self.assertEqual([r["data"] for r in results], ["solution4", "timing4"])
            self.assertIn("timing4", self.cli(command, "solve4"))
        self.assertEqual(s.run("solve4")["ran"], ["solve4"])
        self.assertEqual(s.save("out", ["solve4"])["files"].keys(), {"solution4", "timing4"})
        for args in (["drop", "solve4"], ["withdraw", "solve4", "wrong"], ["read", "solve4"],
                     ["compare", "solution4", "solve4"], ["save", "out", "solve4=copy"],
                     ["save", "out", "solve4=solve4"]):
            error = self.report(*args, code=2)["error"]
            self.assertIn("solution4", error)
            self.assertIn("timing4", error)
        self.assertTrue(s.check()["current"])
        self.assertEqual(s.read("solution4"), b"A by 4")
        s.judge("tested", "Both files look right", evidence=["solve4"], reasoning="Read both", who="A")
        self.assertEqual(self.study.show("judge:tested")["inputs"]["solution4"], "solution4")

    def test_export_resolves_an_operation_once_and_never_uses_an_unrelated_value(self):
        s = self.study
        s.template("copy", "cp {x:path} {out}", outputs=["out"])
        s.use("copy", name="solve", inputs={"x": {"n": 5}}, outputs={"out": "solution"})
        s.run()
        names = self.report("export", "proof", "n=solve:/n")["names"]
        self.assertEqual(names, {"n": "solution:/n"})
        s.value("solution:/n", 42)
        self.assertIn("Ambiguous", self.cli("export", "proof", "n=solve:/n", code=2))
        for choice, options in (("literal", []), ("field", ["--field", "n"])):
            args = ["export", "proof", "n=solution:/n", *options]
            report = self.report(*args)
            self.assertEqual(report["names"], names)
            self.assertEqual(report["selection"], {"n": choice})
            self.assertIn(f"n: {choice}", self.cli(*args))
        self.assertEqual(s.lean_export("proof", names, fields=["n"])["names"], names)
        self.assertIn("axiom n_eq : n = 5", (self.root / "proof/Praxic.lean").read_text())
        self.assertIn("--field", self.cli("export", "proof", "n=solution:/n", "--field", "typo", code=2))

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_prove_keeps_exported_fields_when_the_literal_name_appears(self):
        s = self.study
        s.template("copy", "cp {x:path} {out}", outputs=["out"])
        s.use("copy", name="solve", inputs={"x": {"n": 5}}, outputs={"out": "solution"})
        s.run()
        s.lean_export("proof", {"n": "solve:/n", "m": "solution:/n"})
        self.write("proof/Main.lean", """import Praxic
open Praxic
theorem bound : n < 100 := by have := n_eq; grind
theorem boundM : m < 100 := by have := m_eq; grind
""")
        first = s.lean_check("proof")
        s.value("solution:/n", 42)
        again = s.lean_check("proof")
        self.assertEqual(first, again)
        for proof in ("bound", "boundM"):
            self.assertEqual(again["proved"][proof]["uses"], ["solution"])
        s.value("solve.x", {"n": 120})
        s.run("solve")
        self.assertFalse(s.check("bound")["current"])
        self.assertFalse(s.check("boundM")["current"])
        # A previous export without a record of the choice must not guess.
        self.write("proof/Praxic.lean", '-- praxic export {"names":[["n","solution:/n"]],"imports":[]}\n')
        with self.assertRaisesRegex(Error, "Ambiguous"):
            s.lean_check("proof")

    def _old_header(self, folder="proof"):
        """Use the export format from before Praxic distinguished literals from fields."""
        file = self.root / folder / "Praxic.lean"
        header, body = file.read_text().split("\n", 1)
        spec = json.loads(header.removeprefix("-- praxic export "))
        del spec["fields"]
        file.write_text("-- praxic export " + json.dumps(spec) + "\n" + body)

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_uses_the_declared_name_or_else_the_field(self):
        s = self.study
        s.value("plain", 3)
        s.value("plain:/n", 42)
        s.value("result", {"n": 10})
        s.value("other", {"n": 7})
        s.lean_export("proof", {"n": "plain:/n", "m": "result:/n", "p": "other:/n"})
        self.write("proof/Main.lean", """import Praxic
open Praxic
theorem testN : n = 42 := n_eq
theorem testM : m = 10 := m_eq
theorem testP : p = 7 := p_eq
""")
        first = s.lean_check("proof")
        self._old_header()
        self.assertEqual(self.report("prove", "proof"), first)
        s.value("other:/n", "not a number")
        self.assertIn("'other:/n' is not a number", self.cli("prove", "proof", code=2))
        s.value("other:/n", 42)
        s.value("result:/n", 42)
        self._ambiguous_export()

    def _old_bound(self):
        self.study.lean_export("proof", {"n": "result:/n"})
        self._old_header()
        self.write("proof/Main.lean", """import Praxic
open Praxic
theorem bound : n < 100 := by have := n_eq; grind
""")
        return self.root / "proof/Praxic.lean"

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_keeps_the_literal_when_its_file_moves(self):
        s = self.study
        s.value("result", {"n": 42})
        s.file("result:/n", self.write("value", "43"))
        path = self._old_bound()
        before = path.read_bytes()
        moved = (self.root / "value").rename(self.root / "moved")
        self.assertIn("'result:/n' is missing", self.cli("prove", "proof", code=2))
        self.assertEqual(path.read_bytes(), before)
        moved.rename(self.root / "value")
        self._ambiguous_export()

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_keeps_the_literal_after_drop(self):
        s = self.study
        s.value("result", {"n": 42})
        s.template("make", ["sh", "-c", "echo {x:value} > {out}"], outputs=["out"])
        s.use("make", name="solve", inputs={"x": 43}, outputs={"out": "result:/n"})
        s.run()
        path = self._old_bound()
        before = path.read_bytes()
        s.withdraw("result:/n", "bad computation")
        self.assertIn("'result:/n' is withdrawn", self.cli("prove", "proof", code=2))
        s.restore("result:/n")
        s.value("solve.x", 44)
        self.assertIn("'result:/n' is out of date", self.cli("prove", "proof", code=2))
        s.run()
        s.drop("result:/n")
        self.assertIn("deleted", self.cli("prove", "proof", code=2))
        self.assertEqual(path.read_bytes(), before)
        s.run("solve")
        self._ambiguous_export()

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_requires_a_usable_field_before_offering_it(self):
        s = self.study
        s.template("copy", "cp {x:path} {out}", outputs=["out"])
        s.use("copy", name="solve", inputs={"x": {"n": 42}}, outputs={"out": "result"})
        s.run()
        s.value("result:/n", 43)
        self._old_bound()
        s.withdraw("result", "bad computation")
        self.assertEqual(self.report("prove", "proof")["proved"]["bound"]["uses"], ["result:/n"])
        s.restore("result")
        s.value("solve.x", {"n": 50})
        self.assertEqual(self.state("result"), "out of date")
        self.assertEqual(self.report("prove", "proof")["proved"]["bound"]["uses"], ["result:/n"])
        s.run("solve")
        self._ambiguous_export()

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_does_not_follow_a_coincident_number(self):
        s = self.study
        s.value("result", {"n": 42, "m": 6})
        s.value("result:/n", 42)
        self._old_bound()
        s.value("result:/n", 120)
        self._ambiguous_export()

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_ignores_unrelated_proofs_and_offers_working_choices(self):
        folder = "./-proof"
        s = self.study
        s.value("result", {"n": 42, "m": 6})
        s.value("result:/n", 42)
        s.lean_export(folder, {"m": "result:/m"})
        self.write(f"{folder}/Main.lean", "import Praxic\nopen Praxic\ntheorem other : m = 6 := m_eq\n")
        s.lean_check(folder)
        s.value("result", {"n": 55, "m": 6})
        s.value("stable", 6)
        s.lean_export(folder, {"n": "result:/n", "m": "stable"}, imports=["Init"])
        self._old_header(folder)
        self.write(f"{folder}/Main.lean", """import Praxic
open Praxic
theorem bound : n < 100 := by have := n_eq; grind
theorem other : m = 6 := m_eq
""")
        literal, field = self._ambiguous_export(folder)
        for command, source in ((literal, "result:/n"), (field, "result")):
            self.cli(*command)
            self.assertIn("import Init", (self.root / folder / "Praxic.lean").read_text())
            proved = self.report("prove", folder)["proved"]
            self.assertEqual(proved["bound"]["uses"], [source])
            self.assertEqual(proved["other"]["uses"], ["stable"])

    def _ambiguous_export(self, folder="proof"):
        path = self.root / folder / "Praxic.lean"
        original = path.read_bytes()
        error = self.report("prove", folder, code=2)["error"]
        self.assertEqual(path.read_bytes(), original)
        for part in ("Ambiguous", "'result:/n'", "'result'", "'/n'"):
            self.assertIn(part, error)
        return [shlex.split(line)[1:] for line in error.splitlines() if line.strip().startswith("praxic export ")]

    def test_judgment_keeps_written_reasoning_and_evidence_named_reasoning(self):
        s = self.study
        s.template("copy", "cp {x:path} {out}", outputs=["out"])
        s.use("copy", name="group", inputs={"x": 7}, outputs={"out": "reasoning"})
        s.run()
        for claim, evidence in (("safe", "group"), ("fine", "reasoning")):
            s.judge(claim, "Safe", evidence=[evidence], reasoning="Read it", who="A")
            inputs = s.show("judge:" + claim)["inputs"]
            self.assertEqual(inputs["reasoning"], claim + ".reasoning")
            self.assertIn("reasoning", inputs.values())
            self.assertTrue(s.check(claim)["current"])
            s.value(claim + ".reasoning", "Changed my mind")
            self.assertEqual(self.state(claim), "needs review")
            s.confirm(claim, who="A")
        s.value("group.x", 8)
        s.run("group")
        self.assertEqual(self.state("safe"), "needs review")
        self.assertEqual(self.state("fine"), "needs review")

    def test_rules_resolve_operation_names_in_reasons_and_scope(self):
        s = self.study
        s.template("copy", "cp {d:path} {x}", outputs=["x"])
        s.use("copy", name="build", inputs={"d": 7})
        s.run()
        s.template("calc", "cp {code:path} {out}", inputs={"threads": None}, outputs=["out"])
        s.use("calc", name="calc", inputs={"code": "build", "threads": 2})
        s.judge("ok", "OK", evidence=["build"], reasoning="Read it", who="A")
        for cmd in ("ignore", "depend"):
            args = [cmd, "threads", "--template", "calc"]
            expected = self.report(*args, "--because", "ok", "--given", "code=build.x", "--preview")
            names = ["--because", "judge:ok", "--given", "code=build"]
            self.assertEqual(self.report(*args, *names, "--preview"), expected)
            self.assertEqual(self.report(*args, *names)["counts_for"], ["calc.out"])
            s.value("build.d", 8)
            s.run("build")
            self.assertIn("another code", self.cli("map", "calc.out"))
            s.value("build.d", 7)
            s.run("build")
        s.template("pair", "false {x} {y}", outputs=["x", "y"])
        s.use("pair", name="two")
        for claim, source in (("two", "build"), ("ok", "two")):
            error = self.cli("ignore", "threads", "--template", "calc", "--because", claim,
                             "--given", "code=" + source, code=2)
            self.assertIn("two.x", error)
            self.assertIn("two.y", error)

    def test_suggestions_and_public_methods(self):
        self.solver()
        for args, expected in ((["show", "soluton4"], "solution4"),
                               (["read", "slove4"], "solve4"),
                               (["use", "slove"], "solve"), (["clone", "slve4"], "solve4")):
            error = self.report(*args, code=2)["error"]
            self.assertIn("Did you mean", error)
            self.assertIn(expected, error)
        public = set(self.study.public_methods)
        self.assertTrue({"trace", "run", "edit"} <= public)
        self.assertTrue(all(callable(getattr(self.study, n)) for n in public))
        for name in ("bind", "records", "producer"):
            self.assertTrue(hasattr(self.study, name))
            self.assertNotIn(name, public)


class Levels(AccessCase):
    def test_affects_classifies_by_all_paths_even_beyond_the_display_limit(self):
        s = self.study
        s.value("x", 1)
        s.judge("valid", "Positive", evidence=["x"], reasoning="Read it", who="A")
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        for name, source in (("prepare", "x"), ("solve", "prepare.x"), ("report", "solve.x"),
                             ("last", "report.x"), ("other", 3)):
            s.use("cp", name=name, inputs={"d": source})
        for operation in ("report", "other"):
            s.depend("d", operation=operation, because="valid", given={})
        self.assertNotIn("report.x", s.affects("x", levels=1)["may_change"])
        at_two = self.report("affects", "x", "--levels", "2")
        self.assertIn("report.x", at_two["may_change"])
        self.assertNotIn("last.x", at_two["may_change"])
        self.assertEqual(at_two["loses_support"], ["other.x"])
        full = s.affects("x")
        for levels in (1, 2, 3, 4):
            part = s.affects("x", levels=levels)
            for key in ("may_change", "loses_support"):
                self.assertLessEqual(set(part[key]), set(full[key]))

    def test_limited_trace_qualifies_freshness_even_without_a_cut_off_step(self):
        s = self.study
        s.value("x", 1)
        s.template("cp", "cp {d:path} {out}", outputs=["out"])
        s.use("cp", name="first", inputs={"d": "x"})
        s.use("cp", name="second", inputs={"d": "first"})
        s.run()
        s.value("x", 2)
        self.assertIn("second.out is waiting.", self.cli("trace", "second"))
        self.assertIn("current (checked up to 1 level)", self.cli("trace", "second", "--levels", "1"))
        self.assertIn("waiting (checked up to 2 levels)", self.cli("trace", "second", "--levels", "2"))
        self.assertEqual(self.report("trace", "second", "--levels", "1"), s.trace("second", levels=1))
        self.assertNotIn("levels", s.trace("second", levels=1))
        self.solver(threads=(4,))
        text = self.cli("trace", "solve4", "--levels", "1")
        self.assertEqual(text.count("checked up to 1 level"), 2)

    def test_forward_and_backward_limits_preserve_the_map(self):
        self.solver(threads=(4,))
        self.upper("solution4")
        self.upper("plot", "figure")
        self.threads_claim()
        s = self.study
        self.assertEqual(self.report("affects", "matrix", "--levels", "1")["may_change"],
                         ["solution4", "timing4"])
        self.assertEqual(s.affects("matrix", levels=2)["may_change"], ["solution4", "timing4", "plot"])
        self.assertIn("figure", s.affects("matrix")["may_change"])
        self.assertEqual(s.affects("no-threads", levels=2)["loses_support"], ["solution4", "plot"])
        self.assertEqual(s.affects("solve4.threads", levels=1)["ignored_by"],
                         [{"data": "solution4", "because": "no-threads"}])
        with self.assertRaises(Error):
            s.affects("matrix", levels=0)
        short = self.cli("trace", "figure", "--levels", "1")
        self.assertIn("Not followed further: plot", short)
        self.assertNotIn("It rests on", short)
        self.assertEqual(self.report("trace", "figure", "--levels", "2")["stopped_at"], ["solution4"])
        self.assertIn("It rests on", self.cli("trace", "figure"))


class Command(AccessCase):
    def test_command_is_the_one_run_even_after_edits_and_reuse(self):
        s = self.study
        s.template("write", ["sh", "-c", 'echo "$1" > {out}', "sh", "{arg:value}"], outputs=["out"])
        s.value("source", "two words")
        s.use("write", name="first", inputs={"arg": "source"})
        s.run()
        s.clone("first", "copy")
        self.assertIn("copy.out", s.run()["reused"])
        s.value("source", "new")
        s.template("write", ["echo", "{arg:value}", "{out}"], outputs=["out"])
        for name in ("first.out", "copy.out"):
            report = self.report("show", name)
            argv = report["run"]["argv"]
            self.assertTrue(Path(argv[0]).is_absolute())
            self.assertEqual(argv[1:], ["-c", 'echo "$1" > out-out', "sh", "two words"])
            self.assertIn("'two words'", self.cli("show", name))

    def test_legacy_record_does_not_borrow_the_current_command(self):
        self.solver(threads=(4,))
        self.study.run()
        db = self.study.records.db
        key = self.study.run_of("solution4")["id"]
        facts = json.loads(db.execute("SELECT happened FROM operation WHERE id=?", (key,)).fetchone()[0])
        del facts["argv"]
        with self.study.records.edit():
            db.execute("UPDATE operation SET happened=? WHERE id=?", (json.dumps(facts), key))
        self.assertIsNone(self.report("show", "solution4")["run"]["argv"])
        self.assertIn("command: not recorded", self.cli("show", "solution4"))

"""Questions a researcher can ask without first learning the result names."""

import io
import json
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
        self.assertEqual(self.report("export", "proof", "n=solution:/n")["names"], names)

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

    def _old_header(self):
        """Use the export format from before Praxic distinguished literals from fields."""
        file = self.root / "proof/Praxic.lean"
        header, body = file.read_text().split("\n", 1)
        spec = json.loads(header.removeprefix("-- praxic export "))
        del spec["fields"]
        file.write_text("-- praxic export " + json.dumps(spec) + "\n" + body)

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_prior_proofs_pin_old_literals_and_fields_despite_coincidences_and_edits(self):
        s = self.study
        s.value("plain", 3)
        s.value("plain:/n", 42)
        s.value("literal", {"n": 42, "m": 10})
        s.value("literal:/n", 42)
        s.value("same", {"n": 42})
        s.value("changed", {"n": 42})
        names = {n: n + ":/n" for n in ("plain", "literal", "same", "changed")}
        names["other"] = "literal:/m"  # the same project uses both literal and literal:/n
        s.lean_export("proof", names)
        self.write("proof/Main.lean", "import Praxic\nopen Praxic\n" + "".join(
            f"theorem t_{n} : {n} < 100 := by have := {n}_eq; grind\n" for n in names))
        first = s.lean_check("proof")
        self._old_header()
        s.value("same:/n", 42)
        s.value("changed:/n", 42)
        s.value("changed", {"n": 71})
        self.assertEqual(self.report("prove", "proof"), first)
        self.assertEqual(first["proved"]["t_plain"]["uses"], ["plain:/n"])
        self.assertEqual(first["proved"]["t_literal"]["uses"], ["literal:/n"])
        self.assertEqual(first["proved"]["t_other"]["uses"], ["literal"])
        self.assertEqual(first["proved"]["t_same"]["uses"], ["same"])
        self.assertEqual(first["proved"]["t_changed"]["uses"], ["changed"])
        self.assertIn("axiom changed_eq : changed = 71", (self.root / "proof/Praxic.lean").read_text())
        s.value("changed", {"n": 101})
        self.assertFalse(s.check("t_changed")["current"])

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_old_export_without_a_proof_uses_the_generated_axiom_or_refuses_a_tie(self):
        s = self.study
        s.value("result", {"n": 0.1})
        s.value("other", 3)
        s.value("other:/n", 42)
        s.lean_export("proof", {"n": "result:/n", "m": "other:/n"})
        self._old_header()
        self.write("proof/Main.lean", """import Praxic
open Praxic
theorem testN : n = 10 / 100 := n_eq
theorem testM : m = 42 := m_eq
""")
        s.value("result:/n", 0.1)
        original = (self.root / "proof/Praxic.lean").read_bytes()
        with self.assertRaisesRegex(Error, "Ambiguous"):
            s.lean_check("proof")
        self.assertEqual((self.root / "proof/Praxic.lean").read_bytes(), original)
        s.value("result:/n", 42)
        proved = s.lean_check("proof")["proved"]
        self.assertEqual(proved["testN"]["uses"], ["result"])
        self.assertEqual(proved["testM"]["uses"], ["other:/n"])

    @unittest.skipUnless(HAVE_LEAN, "needs Lean")
    def test_proof_using_a_sibling_field_does_not_decide_an_unused_export(self):
        s = self.study
        s.value("result", {"n": 42, "m": 10})
        s.value("result:/n", 42)
        s.lean_export("proof", {"n": "result:/n", "m": "result:/m"})
        self.write("proof/Main.lean", "import Praxic\nopen Praxic\ntheorem testM : m = 10 := m_eq\n")
        s.lean_check("proof")
        self._old_header()
        with self.assertRaisesRegex(Error, "Ambiguous"):
            s.lean_check("proof")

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
        db.execute("UPDATE operation SET happened=? WHERE id=?", (json.dumps(facts), key))
        self.assertIsNone(self.report("show", "solution4")["run"]["argv"])
        self.assertIn("command: not recorded", self.cli("show", "solution4"))

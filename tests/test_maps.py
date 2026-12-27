"""What people say about one output and one input, and what follows from it."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

import praxic
from praxic import Error
from praxic.cli import main
from tests.helpers import StudyCase

CODE = {"code": "solver.py"}


class MapCase(StudyCase):
    def setUp(self):
        super().setUp()
        self.solver()
        self.study.claim("other", "Another reason")

    def depends(self, name, port="threads", output="solution"):
        return self.study.map(name)["map"][output][port]["depends"]

    def edit_solver(self):
        self.write("solver.py", (self.root / "solver.py").read_text() + "# edited\n")

    def edit_template(self):
        self.study.template(
            "solve", "python3 -B {code:path} {matrix:path} {threads:value} {solution} {timing}",
            outputs=["solution", "timing"])

    def count(self, study=None, of=""):
        return sum(op["rule"]["of"].startswith(of) for op in (study or self.study).operations("rule"))

    def cli(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["--root", str(self.root), *argv]), code, err.getvalue())
        return out.getvalue() + err.getvalue()


class Overriding(MapCase):
    def test_a_template_statement_is_stored_once(self):
        self.threads_claim()
        self.solve(16)
        self.assertEqual(self.count(), 1)
        self.assertFalse(self.depends("solve16"))
        self.assertTrue(self.depends("solve16", output="timing"))

    def test_an_operation_replaces_one_square_and_can_inherit_again(self):
        self.threads_claim(outputs=None)
        self.study.depend("threads", operation="solve8", outputs=["solution"])
        self.assertTrue(self.depends("solve8"))
        self.assertFalse(self.depends("solve8", output="timing"))
        self.assertFalse(self.depends("solve4"))
        self.study.inherit("threads", operation="solve8")
        self.assertFalse(self.depends("solve8"))

    def test_an_override_prevents_reuse(self):
        self.threads_claim()
        self.study.depend("threads", operation="solve8", outputs=["solution"])
        self.study.run("solution4")
        self.assertEqual(self.study.run("solution8")["ran"], ["solve8"])

    def test_other_squares_still_follow_the_template(self):
        self.study.depend("matrix", operation="solve8")
        self.threads_claim()
        self.assertFalse(self.depends("solve8"))

    def test_a_note_that_lost_its_claim_is_strict(self):
        self.threads_claim()
        self.study.ignore("threads", because="other", given=CODE, operation="solve8", outputs="solution")
        self.assertIn("other", self.roots("solution8"))
        self.study.withdraw("other", "Wrong")
        self.assertTrue(self.depends("solve8"))
        self.assertFalse(self.depends("solve4"))
        self.study.remove("other", cascade=True)
        self.assertTrue(self.depends("solve8"))

    def test_a_clone_keeps_what_the_operation_says(self):
        self.threads_claim()
        self.study.depend("threads", operation="solve8")
        self.study.clone("solve8", "copy", inputs={"threads": 9})
        self.assertTrue(self.depends("copy"))

    def test_taking_back_a_template_statement(self):
        self.threads_claim()
        self.study.depend("threads", template="solve")
        self.assertEqual(self.count(), 0)
        self.assertTrue(self.depends("solve8"))

    def test_a_folder_and_one_of_its_files(self):
        s = self.study
        s.template("list", "sh -c {code:value} {parts/:path} {o}", outputs=["o"])
        s.value("list", "true")
        s.use("list", name="l", inputs={"code": "list", "parts/": {"a": "matrix", "b": "solver.py"}})
        s.ignore("parts/", because="other", given={}, template="list")
        self.assertFalse(self.depends("l", "parts/a", "o"))
        s.depend("parts/a", operation="l")
        self.assertTrue(self.depends("l", "parts/a", "o"))
        self.assertFalse(self.depends("l", "parts/b", "o"))


class MadeFor(MapCase):
    """A claim counts for the program and command it was made for."""

    def test_an_edited_program_or_command_needs_a_confirmation(self):
        self.threads_claim()
        for edit, why in ((self.edit_solver, "it was made for another code"),
                          (self.edit_template, "the command changed since")):
            edit()
            self.assertTrue(self.depends("solve8"))
            self.assertEqual(self.study.trace("solution8")["steps"]["solution8"]["does_not_count"],
                             [{"input": "solve8.threads", "claim": "no-threads", "why": why}])
            self.threads_claim()  # running the script again is not a new look
            self.assertTrue(self.depends("solve8"))
            self.assertTrue(any("praxic confirm no-threads" in n for n in self.study.status()["next"]))
            self.assertEqual(self.study.confirm("no-threads")["renewed_for"], ["solve"])
            self.assertFalse(self.depends("solve8"))
        with self.assertRaisesRegex(Error, "nothing it was made for has changed"):
            self.study.confirm("no-threads")

    def test_undoing_the_edit_needs_none(self):
        self.threads_claim()
        before = (self.root / "solver.py").read_text()
        self.edit_solver()
        self.assertTrue(self.depends("solve8"))
        self.write("solver.py", before)
        self.assertFalse(self.depends("solve8"))

    def test_an_operation_with_another_program(self):
        self.threads_claim()
        self.study.file("new.py", self.write("new.py", "other"))
        self.study.clone("solve8", "new", inputs={"code": "new.py"})
        self.assertTrue(self.depends("new"))
        self.threads_claim(given={"code": "new.py"})
        self.assertFalse(self.depends("new"))
        self.assertFalse(self.depends("solve8"))

    def test_a_claim_that_always_holds(self):
        self.threads_claim(given={})
        self.edit_solver()
        self.assertFalse(self.depends("solve8"))

    def test_the_program_cannot_be_ignored_too(self):
        self.threads_claim()
        self.study.ignore("code", because="other", given={}, template="solve")
        self.assertTrue(self.depends("solve8"))
        self.assertFalse(self.depends("solve8", "code"))

    def test_no_reuse_while_the_program_is_made_again(self):
        s = self.study
        s.template("build", "cp {source:path} {program}", outputs=["program"])
        s.use("build", name="b", inputs={"source": "solver.py"}, outputs={"program": "tool"})
        for n in (1, 2):
            s.use("solve", name=f"t{n}", inputs={"code": "tool", "matrix": "matrix", "threads": n},
                  outputs={"solution": f"s{n}"})
        s.run("tool")
        s.ignore("threads", because="other", given={"code": "tool"}, template="solve", outputs="solution")
        self.assertEqual(len(s.run("s1", "s2")["ran"]), 1)
        self.edit_solver()
        self.assertCountEqual(s.run("s1", "s2")["ran"], ["b", "t1", "t2"])
        self.assertEqual(s.read("s2"), b"A by 2")
        self.assertTrue(s.check("s1", "s2")["current"])


class Claims(MapCase):
    def test_a_withdrawn_reason_to_trust(self):
        self.study.depend("code", because="other", given=CODE, template="solve")
        self.study.run()
        self.assertEqual(self.state("solution8"), "current")
        self.study.withdraw("other", "It has a bug")
        self.assertEqual(self.state("solution8"), "unsupported")

    def test_one_of_several_claims_is_enough(self):
        self.threads_claim()
        also = self.study.ignore("threads", because="other", given=CODE, template="solve", outputs="solution")
        self.assertEqual(also["counts_for"], ["solution4", "solution8"])
        self.study.withdraw("no-threads", "Wrong")
        self.assertFalse(self.depends("solve8"))
        self.assertIn("other", self.roots("solution8"))
        self.study.withdraw("other", "Wrong too")
        self.assertTrue(self.depends("solve8"))

    def judged(self, claim="no-threads", evidence="solution4"):
        self.study.run(evidence)
        return self.study.judge(claim, "Threads do not matter", evidence=[evidence], who="Ada",
                                reasoning="I looked")

    def test_outdated_evidence_stops_reuse(self):
        s = self.study
        s.file("small", self.write("small.txt", "1"))
        s.template("copy", "cp {a:path} {b}", outputs=["b"])
        s.use("copy", name="c", inputs={"a": "small"}, outputs={"b": "test"})
        self.judged(evidence="test")
        self.threads_claim()
        self.assertFalse(self.depends("solve8"))
        self.write("small.txt", "2")
        self.assertTrue(self.depends("solve8"))
        s.run("test")
        self.assertIn("needs review", s.map("solve8")["map"]["solution"]["threads"]["does_not_count"][0]["why"])
        s.confirm("no-threads", who="Ada")
        self.assertFalse(self.depends("solve8"))

    def test_a_result_that_is_no_longer_evidence(self):
        self.study.run()
        self.judged()
        self.threads_claim()
        self.assertTrue(self.depends("solve4"))
        self.judged(evidence="solution8")
        self.assertFalse(self.depends("solve4"))
        self.assertTrue(self.depends("solve8"))

    def test_two_claims_do_not_support_each_other(self):
        s = self.study
        for claim, evidence, port in (("a", "solution4", "threads"), ("b", "solution8", "matrix")):
            self.judged(claim, evidence)
        s.ignore("threads", because="a", given={}, operation="solve8")
        s.ignore("threads", because="b", given={}, operation="solve4")
        self.assertTrue(self.depends("solve4"))
        self.assertTrue(self.depends("solve8"))
        self.assertIn("solve4.threads", self.roots("a"))
        self.assertIn("solve8.threads", self.roots("b"))

    def test_a_reused_result_remembers_its_claim(self):
        self.threads_claim()
        self.study.run("solution4", "solution8")
        [(user, used)] = [(n, d) for n in ("solution4", "solution8")
                          for d in self.study.show(n)["run"].get("reused_despite", ())]
        self.assertEqual(used["because"], "no-threads")
        self.study.withdraw("no-threads", "Wrong")
        self.assertEqual(self.study.show(user)["run"]["reused_despite"], [used])
        self.assertEqual(self.state(user), "out of date")

    def test_a_claim_in_use_is_not_removed_by_accident(self):
        self.threads_claim()
        with self.assertRaisesRegex(Error, "reason in the map of 'solve'"):
            self.study.remove("no-threads")
        self.study.remove("no-threads", cascade=True)
        self.assertTrue(self.depends("solve8"))


class Templates(MapCase):
    def test_a_removed_template_serves_its_operations_until_the_last(self):
        self.threads_claim()
        self.assertEqual(self.study.remove_template("solve")["kept_for"], ["solve4", "solve8"])
        self.assertFalse(self.depends("solve8"))
        self.assertEqual(self.study.run()["failed"], {})
        for new in (lambda: self.solve(16), lambda: self.study.clone("solve8", "new")):
            with self.assertRaisesRegex(Error, "no new operations"):
                new()
        self.solve(8)  # an operation it already has may still change
        self.study.remove("solve4", cascade=True)
        self.assertTrue(self.study.template_spec("solve")["deleted"])
        self.study.remove("solve8", cascade=True)
        with self.assertRaisesRegex(Error, "no template"):
            self.study.template_spec("solve")
        self.assertEqual(self.count(), 0)

    def test_declaring_it_again_brings_it_back(self):
        self.study.remove_template("solve")
        self.solver()
        self.solve(16)
        self.assertNotIn("deleted", self.study.template_spec("solve"))

    def test_an_unused_one_goes_at_once(self):
        self.study.template("t", "true {o}", outputs=["o"])
        self.study.remove_template("t")
        self.assertNotIn("t", [t["name"] for t in self.study.listing()["templates"]])

    def test_a_preview_changes_nothing(self):
        self.study.depend("threads", operation="solve8")
        seen = self.threads_claim(preview=True)
        self.assertEqual((seen["counts_for"], list(seen["not_for"])), (["solution4"], ["solution8"]))
        self.assertTrue(self.depends("solve4"))
        self.assertEqual(self.count(of="template "), 0)
        self.assertFalse(self.study.records.db.in_transaction)


class Marks(MapCase):
    """``irrelevant`` writes ordinary statements."""

    def use(self, threads):
        self.study.use("solve", name="solve8", outputs={"solution": "solution8", "timing": "timing8"},
                       inputs={"code": "solver.py", "matrix": "matrix", "threads": threads})

    def mark(self, source=8, **options):
        return praxic.irrelevant(source, **{"because": "other", "given": CODE, **options})

    def test_a_mark_goes_when_the_input_is_replaced(self):
        self.use(self.mark(outputs=["solution"]))
        self.assertFalse(self.depends("solve8"))
        self.assertTrue(self.depends("solve8", output="timing"))
        self.use(self.mark())
        self.assertFalse(self.depends("solve8", output="timing"))
        self.use(9)
        self.assertEqual(self.count(), 0)

    def test_a_statement_of_your_own_stays(self):
        self.study.ignore("threads", because="other", given=CODE, operation="solve8")
        self.use(self.mark())
        self.use(9)
        self.assertFalse(self.depends("solve8"))

    def test_a_clone_keeps_a_mark_with_its_input(self):
        self.use(self.mark())
        self.study.file("m2", self.write("m2.txt", "B"))
        self.study.clone("solve8", "same", inputs={"matrix": "m2"})
        self.study.clone("solve8", "new", inputs={"threads": 9})
        self.assertFalse(self.depends("same"))
        self.assertTrue(self.depends("new"))

    def test_marks_in_a_folder(self):
        s = self.study
        s.template("list", "ls {parts/:path} {o}", outputs=["o"])
        s.use("list", name="l", inputs={"parts/": {"a": "matrix", "b": self.mark("solver.py", given={})}})
        self.assertTrue(self.depends("l", "parts/a", "o"))
        self.assertFalse(self.depends("l", "parts/b", "o"))
        s.use("list", name="l", inputs={"parts/": self.mark({"a": "matrix"}, given={})})
        self.assertFalse(self.depends("l", "parts/a", "o"))


class Importing(MapCase):
    def test_statements_come_along(self):
        self.threads_claim()
        self.study.depend("threads", operation="solve4")
        self.study.run("solution8")
        with praxic.open_study(self.root / "sub", create=True) as other:
            for _ in range(2):
                other.import_study("..", "up")
            cell = other.map("up/solve8")["map"]["solution"]["threads"]
            self.assertEqual((cell["depends"], cell["because"]), (False, [{"claim": "up/no-threads"}]))
            self.assertTrue(other.map("up/solve4")["map"]["solution"]["threads"]["depends"])
            self.assertEqual(self.count(other), self.count())
            self.assertEqual(other.map("up/solve")["map"]["solution"]["threads"]["because"],
                             [{"claim": "up/no-threads", "given": {"code": "up/solver.py"}}])


    def test_a_removed_template_comes_along_with_its_operations(self):
        self.upper()
        self.study.remove_template("solve")
        with praxic.open_study(self.root / "sub", create=True) as other:
            for _ in range(2):
                other.import_study("..", "up")
            self.assertTrue(other.template_spec("up/solve")["deleted"])
            self.assertTrue(other.map("up/solve8")["map"]["solution"]["threads"]["depends"])


class CommandLine(MapCase):
    def test_the_whole_round(self):
        ignore = ("ignore", "threads", "--template", "solve", "-o", "solution", "--because", "other")
        self.assertIn("Say which inputs the claim was made for", self.cli(*ignore, code=2))
        self.assertIn("not both", self.cli(*ignore, "--given", "code=solver.py", "--always", code=2))
        text = self.cli(*ignore, "--given", "code=solver.py", "--preview")
        self.assertIn("Would say", text)
        self.assertIn("solution4, solution8", text)
        self.assertTrue(self.depends("solve8"))
        self.cli(*ignore, "--given", "code=solver.py")
        self.cli("depend", "threads", "--operation", "solve4")
        self.assertEqual(self.cli("map", "solution8"), (
            "Map of solve8, from the template solve\n"
            "            code     matrix   threads\n"
            "  solution  depends  depends  no\n"
            "  timing    depends  depends  depends\n"
            "solution, threads: no, because of other\n"))
        self.assertIn("solution, threads: depends (said for this operation)", self.cli("map", "solve4"))
        self.assertIn("as long as code is solver.py", self.cli("map", "solve"))
        self.assertIn("no, because of other", self.cli("inherit", "threads", "--operation", "solve4"))
        self.edit_solver()
        self.assertIn("other does not count for solve8.threads: it was made for another code",
                      self.cli("trace", "solution8"))
        self.assertIn("solve", self.cli("confirm", "other"))
        self.assertIn("solve4", self.cli("remove", "--template", "solve"))
        self.assertIn("REMOVED", self.cli("list"))


if __name__ == "__main__":
    unittest.main()

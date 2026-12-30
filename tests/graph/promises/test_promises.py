"""The promises in praxic/graph/promises.md. Each class is named after one."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import praxic
from praxic import Error
from tests.graph.helpers import MapCase
from tests.helpers import StudyCase

SOURCE = Path(__file__).resolve().parents[3]


class CompleteTrace(StudyCase):
    """complete-trace"""

    def test_goes_back_to_data_without_a_producer(self):
        self.solver()
        self.upper()
        self.assertEqual(self.roots("plot"), {"solver.py", "matrix", "solve8.threads"})

    def test_a_claim_stands_in_for_one_output_only(self):
        self.solver()
        self.threads_claim()
        self.assertEqual(self.roots("solution8"), {"solver.py", "matrix", "no-threads"})
        self.assertEqual(self.roots("timing8"), {"solver.py", "matrix", "solve8.threads"})

    def test_a_judged_claim_stops_the_excused_input_and_traces_its_evidence(self):
        self.solver()
        self.study.run("solution4")
        self.study.judge("no-threads", "Threads do not matter",
                         evidence=["solution4"], who="Ada", reasoning="Checked")
        self.study.ignore("threads", template="solve", outputs=["solution"],
                          because="no-threads", given={"code": "solver.py"})
        trace = self.study.trace("solution8")
        self.assertEqual(self.roots("solution8"),
                         {"solver.py", "matrix", "solve4.threads", "no-threads.reasoning"})
        self.assertNotIn("solve8.threads", self.roots("solution8"))
        self.assertEqual(trace["steps"]["solution8"]["skipped"],
                         [{"input": "solve8.threads", "because": "no-threads"}])
        self.assertIn("no-threads", trace["steps"])
        self.assertIn("solution4", trace["steps"])

    def test_traces_through_folders_and_intermediate_steps(self):
        s = self.study
        for name in ("a", "b"):
            s.value(name, name)
        s.template("join", ["sh", "-c", "cat {parts/:path}/* > {o}"], outputs=["o"])
        s.use("join", name="combine", inputs={"parts/": {"x": "a", "y": "b"}}, outputs={"o": "joined"})
        self.upper("joined", "final")
        trace = s.trace("final")
        self.assertEqual(self.roots("final"), {"a", "b"})
        self.assertEqual(set(trace["steps"]), {"final", "joined"})


class CompleteEffect(StudyCase):
    """complete-effect"""

    def test_affects(self):
        self.solver()
        self.upper()
        self.threads_claim()
        changes = self.study.affects("matrix")["may_change"]
        self.assertCountEqual(changes, ["solution4", "timing4", "solution8", "timing8", "plot"])
        self.assertLess(changes.index("solution8"), changes.index("plot"))
        threads = self.study.affects("solve8.threads")
        self.assertEqual(threads["may_change"], ["timing8"])
        self.assertEqual(threads["ignored_by"], [{"data": "solution8", "because": "no-threads"}])
        self.assertEqual(
            self.study.affects("no-threads")["loses_support"], ["solution4", "solution8", "plot"]
        )

    def test_looking_up_and_down_agree(self):
        self.solver()
        self.upper()
        self.threads_claim()
        results = ["solution4", "timing4", "solution8", "timing8", "plot"]
        for source in ("solver.py", "matrix", "solve4.threads", "solve8.threads", "no-threads"):
            found = self.study.affects(source)
            self.assertCountEqual(found["may_change"] + found["loses_support"],
                                  [r for r in results if source in self.roots(r)], source)

    def test_unrelated_results_are_excluded_and_mixed_paths_stay_may_change(self):
        s = self.study
        s.value("shared", "x")
        s.value("other", "y")
        self.upper("shared", "direct")
        self.upper("other", "unrelated")
        s.run("direct", "unrelated")
        s.judge("ok", "Flag does not matter", evidence=["direct"], who="Ada", reasoning="Checked")
        s.template("use_both", ["sh", "-c", "cp {x:path} {o}"], outputs=["o"], inputs={"flag": None})
        s.ignore("flag", because="ok", given={}, template="use_both", outputs=["o"])
        s.use("use_both", name="support-only", inputs={"x": "unrelated", "flag": 1},
              outputs={"o": "only_support"})
        s.use("use_both", name="both-paths", inputs={"x": "direct", "flag": 1},
              outputs={"o": "mixed"})
        found = s.affects("shared")
        self.assertCountEqual(found["may_change"], ["direct", "ok", "mixed"])
        self.assertCountEqual(found["loses_support"], ["only_support"])
        self.assertNotIn("unrelated", found["may_change"] + found["loses_support"])


class HonestState(StudyCase):
    """honest-state"""

    def test_withdrawn_support(self):
        s = self.study
        s.value("a", 1)
        s.claim("fine", "It is fine")
        s.template("t", "sh -c {script:value}", outputs=["o"], inputs={"a": "a", "why": None})
        s.value("script", "cp a o")
        s.use("t", inputs={"a": "a", "why": "fine", "script": "script"}, outputs={"o": "out"})
        s.run()
        self.assertEqual(self.state("out"), "current")
        s.withdraw("fine", "I was wrong")
        self.assertEqual(self.state("out"), "unsupported")
        s.restore("fine")
        self.assertEqual(self.state("out"), "current")

    def test_undoing_an_edit_makes_a_result_current_again(self):
        self.solver()
        self.study.run()
        self.write("matrix.txt", "B")
        self.assertEqual(self.state("solution8"), "out of date")
        reasons = self.study.show("solution8")["reasons"]
        now = self.study.show("matrix")["digest"][:12]
        self.assertEqual(reasons, [{"changed": "matrix", "used": "A", "now": now}])
        self.write("matrix.txt", "A")
        self.assertEqual(self.state("solution8"), "current")

    def test_a_missing_file(self):
        self.solver()
        self.study.run()
        (self.root / "matrix.txt").unlink()
        self.assertEqual(self.state("matrix"), "missing")
        self.assertEqual(self.state("solution8"), "out of date")

    def test_a_measurement_leaves_a_folder(self):
        s = self.study
        for name, value in (("m1", 1), ("m2", 2)):
            s.value(name, value)
        s.template("average", ["sh", "-c", "cat {runs/:path}/* > {o}"], outputs=["o"])
        s.use("average", name="all", inputs={"runs/": {"a": "m1", "b": "m2"}}, outputs={"o": "both"})
        s.use("average", name="one", inputs={"runs/": {"a": "m1"}}, outputs={"o": "first"})
        s.run()
        s.use("average", name="all", inputs={"runs/": {"a": "m1"}}, outputs={"o": "both"})
        self.assertEqual(self.state("both"), "out of date")
        self.assertEqual(self.state("first"), "current")

    def test_trust_in_a_program_does_not_hide_that_it_is_old(self):
        s = self.study
        self.write("source.txt", "1")
        s.file("source.txt")
        s.template("build", "cp {source:path} {program}", outputs=["program"])
        s.template("solve", "cp {program:path} {solution}", outputs=["solution"])
        s.use("build", name="b", inputs={"source": "source.txt"}, outputs={"program": "tool"})
        s.use("solve", name="s", inputs={"program": "tool"}, outputs={"solution": "answer"})
        s.run()
        s.claim("correct", "The program is correct")
        s.depend("program", because="correct", given={"program": "tool"}, template="solve")
        self.assertEqual(self.state("answer"), "current")
        self.write("source.txt", "2")
        self.assertEqual(self.state("answer"), "waiting")

    def test_outdated_evidence_or_changed_declaration_is_not_current(self):
        self.solver()
        self.upper()
        self.study.run("solution4")
        self.study.judge("no-threads", "Threads do not matter",
                         evidence=["solution4"], who="Ada", reasoning="Checked")
        self.study.ignore("threads", template="solve", outputs=["solution"],
                          because="no-threads", given={"code": "solver.py"})
        self.study.run("plot")
        self.assertEqual(self.state("plot"), "current")

        # Changing the evidence of a claim invalidates what relies on the claim.
        self.write("matrix.txt", "B")
        self.assertEqual(self.state("no-threads"), "waiting")
        self.assertNotEqual(self.state("plot"), "current")
        self.study.run("solution4")
        self.assertEqual(self.state("no-threads"), "needs review")
        self.assertNotEqual(self.state("plot"), "current")
        self.write("matrix.txt", "A")
        self.study.run("solution4")
        self.assertEqual(self.state("plot"), "current")

        # Changing a template command or input wiring makes the result and its downstream not current.
        self.study.template("upper", ["sh", "-c", "tr a-z A-Z < {x:path} | cat > {y}"], outputs=["y"])
        self.assertEqual(self.state("plot"), "out of date")
        self.study.run("plot")
        self.study.value("alt", "alt")
        self.study.use("upper", inputs={"x": "alt"}, outputs={"y": "plot"}, name="make-plot")
        self.assertEqual(self.state("plot"), "out of date")


class BoundedClaims(MapCase):
    """bounded-claims"""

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

    def test_an_operation_with_another_program(self):
        self.threads_claim()
        self.study.file("new.py", self.write("new.py", "other"))
        self.study.clone("solve8", "new", inputs={"code": "new.py"})
        self.assertTrue(self.depends("new"))
        self.threads_claim(given={"code": "new.py"})
        self.assertFalse(self.depends("new"))
        self.assertFalse(self.depends("solve8"))

    def test_two_claims_do_not_support_each_other(self):
        s = self.study
        for claim, evidence in (("a", "solution4"), ("b", "solution8")):
            self.judged(claim, evidence)
        s.ignore("threads", because="a", given={}, operation="solve8")
        s.ignore("threads", because="b", given={}, operation="solve4")
        self.assertTrue(self.depends("solve4"))
        self.assertTrue(self.depends("solve8"))
        self.assertIn("solve4.threads", self.roots("a"))
        self.assertIn("solve8.threads", self.roots("b"))

    def test_excuses_only_the_named_outputs_and_never_its_own_evidence(self):
        self.judged("no-threads", "solution4")
        self.study.ignore("threads", because="no-threads", given={"code": "solver.py"},
                          template="solve", outputs=["solution"])
        self.assertFalse(self.depends("solve8", output="solution"))
        self.assertTrue(self.depends("solve8", output="timing"))
        self.assertTrue(self.depends("solve4", output="solution"))


class WholeChanges(StudyCase):
    """whole-changes"""

    def test_a_name_that_is_not_there_is_refused_and_nothing_stays(self):
        self.solver()
        before = self.study.listing()
        for inputs in ({"code": "none", "matrix": "matrix", "threads": 1},
                       {"code": "solver.py", "matrix": "new.solution", "threads": 1}):
            with self.assertRaises(Error):
                self.study.use("solve", name="new", inputs=inputs)
        self.assertEqual(self.study.listing(), before)
        with praxic.open_study(self.root) as again:
            self.assertEqual(again.listing(), before)

    def test_nothing_depends_on_itself(self):
        s = self.study
        s.template("copy", "cp {a:path} {b}", outputs=["b"])
        self.write("x.txt", "1")
        s.file("x.txt")
        s.use("copy", inputs={"a": "x.txt"}, outputs={"b": "y"}, name="one")
        s.use("copy", inputs={"a": "y"}, outputs={"b": "z"}, name="two")
        with self.assertRaisesRegex(Error, "depend on itself"):
            s.use("copy", inputs={"a": "z"}, outputs={"b": "y"}, name="one")
        self.assertEqual(s.show("one")["inputs"], {"a": "x.txt"})

    def test_a_second_producer_is_refused_and_nothing_changes(self):
        self.solver(threads=(4,))
        before = self.study.listing()
        with self.assertRaises(Error):
            self.study.use("solve", name="duplicate",
                           inputs={"code": "solver.py", "matrix": "matrix", "threads": 8},
                           outputs={"solution": "solution4", "timing": "timing8"})
        self.assertEqual(self.study.listing(), before)
        with praxic.open_study(self.root) as again:
            self.assertEqual(again.listing(), before)

    def test_an_edit_block_rolls_back_completely_on_error(self):
        self.solver(threads=(4,))
        before = self.study.listing()
        with self.assertRaises(Error):
            with self.study.edit():
                self.study.value("added_mid_edit", 123)
                self.study.use("solve", name="broken",
                               inputs={"code": "solver.py", "matrix": "missing-name", "threads": 8},
                               outputs={"solution": "sol8", "timing": "t8"})
        self.assertEqual(self.study.listing(), before)
        with praxic.open_study(self.root) as again:
            self.assertEqual(again.listing(), before)

    def test_another_process_sees_a_change_and_keeps_it(self):
        self.solver()
        with praxic.open_study(self.root) as other:
            self.study.withdraw("matrix", "Wrong")
            self.assertEqual(other.show("matrix")["state"], "withdrawn")
            self.study.file("matrix", "matrix.txt", about="The sample")
            other.restore("matrix")
            self.assertEqual(self.study.show("matrix")["about"], "The sample")
            self.assertEqual(self.study.show("matrix")["state"], "current")

        script = (
            "import json, sys, praxic\n"
            "with praxic.open_study(sys.argv[1]) as s:\n"
            "    seen = s.show('matrix')\n"
            "    s.value('from_other_process', 42)\n"
            "    print(json.dumps({'about': seen['about'], 'state': seen['state']}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script, str(self.root)],
            check=True, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": str(SOURCE)},
        )
        self.assertEqual(json.loads(proc.stdout), {"about": "The sample", "state": "current"})
        self.assertEqual(self.study.read("from_other_process"), b"42")


if __name__ == "__main__":
    unittest.main()

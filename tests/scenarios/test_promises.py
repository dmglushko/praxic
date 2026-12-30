"""The promises in docs/promises.md, as a researcher meets them. Each class is named after one."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import StudyCase
from tests.workflow.helpers import SlurmCase

ROD = Path(__file__).resolve().parents[2] / "examples" / "rod"


class CompleteRecord(StudyCase):
    """complete-record"""

    def test_a_plot_before_its_solution_exists_and_after_it_is_deleted(self):
        self.solver(threads=(8,))
        self.upper()
        self.assertEqual(self.state("plot"), "not run")
        before = self.roots("plot")
        self.study.run()
        self.study.drop("solution8")
        self.assertEqual(self.roots("plot"), before)
        self.assertIn("solution8", self.study.trace("plot")["steps"])
        self.assertEqual(self.state("plot"), "current")

    def test_equal_measurements_stay_two(self):
        s = self.study
        s.value("sample", 1)
        s.template("measure", "cp {sample:path} {value}", outputs=["value"], inputs={"repeat": None})
        for n in (1, 2):
            s.use("measure", name=f"m{n}", inputs={"sample": "sample", "repeat": n},
                  outputs={"value": f"value{n}"})
        self.assertCountEqual(s.run()["ran"], ["m1", "m2"])
        self.assertEqual(s.read("value1"), s.read("value2"))
        s.withdraw("value1", "The sensor was loose")
        self.assertEqual((self.state("value1"), self.state("value2")), ("withdrawn", "current"))


class TraceBothWays(StudyCase):
    """trace-both-ways"""

    def test_one_measurement_was_wrong(self):
        s = self.study
        for n in range(1, 5):
            s.file(self.write(f"m{n}", str(n)))
        s.template("sum", ["sh", "-c", "cat {runs/:path}/* > {o}"], outputs=["o"])
        for name, used in (("early", (1, 2)), ("late", (3, 4))):
            s.use("sum", name=f"sum-{name}", outputs={"o": name},
                  inputs={"runs/": {f"r{n}": f"m{n}" for n in used}})
            self.upper(name, f"plot-{name}")
        s.run()
        s.judge("rising", "The value rises", evidence=["plot-early"], who="Ada", reasoning="I looked")
        found = s.affects("m2")
        self.assertCountEqual(found["may_change"] + found["loses_support"], ["early", "plot-early", "rising"])
        self.assertLessEqual({"m1", "m2"}, self.roots("rising"))
        self.assertFalse({"m3", "m4"} & self.roots("rising"))
        s.withdraw("m2", "The sensor was loose")
        self.assertEqual(self.state("rising"), "unsupported")
        self.assertEqual(self.state("plot-late"), "current")


class OpenAssumptions(StudyCase):
    """open-assumptions"""

    def test_threads_matter_after_all(self):
        self.solver()
        self.upper()
        self.threads_claim()
        self.study.run("solution4")
        self.study.run("plot")
        self.assertIn("no-threads", self.roots("plot"))
        lost = self.study.withdraw("no-threads", "Two runs differ")
        self.assertIn("plot", lost["loses_support"])
        self.assertNotEqual(self.state("plot"), "current")
        self.study.run()
        self.assertEqual(self.study.read("plot"), b"A BY 8")
        self.assertNotIn("no-threads", self.roots("plot"))


class NoRepeatedWork(StudyCase):
    """no-repeated-work"""

    def test_only_the_plot_changes(self):
        self.solver()
        self.upper()
        self.study.run()
        self.assertEqual(self.study.run()["ran"], [])
        self.study.template("upper", ["sh", "-c", "tr a-z A-Z < {x:path} | rev > {y}"], outputs=["y"])
        self.assertEqual(self.study.run()["ran"], ["make-plot"])

    def test_an_input_that_turns_out_the_same_during_a_run_is_not_computed_with_again(self):
        s = self.study
        s.template("half", ["sh", "-c", "echo $(({n:value} / 2)) > {o}"], outputs=["o"])
        s.use("half", inputs={"n": 4}, outputs={"o": "half"}, name="halve")
        self.upper("half", "plot")
        s.run()
        s.value("halve.n", 5)  # still gives 2, which only shows during the run
        report = s.run()
        self.assertEqual((report["ran"], report["reused"]), (["halve"], ["plot"]))
        self.assertEqual(s.run("plot", fresh=True)["ran"], ["make-plot"])


class RunAnywhere(SlurmCase):
    """run-anywhere and supported-environments. Slurm itself is a stand-in here."""

    def test_the_same_study_here_and_on_slurm(self):
        self.solver()
        self.upper()
        self.study.run("solution4")
        sent = self.study.submit()
        self.assertCountEqual(sent["operations"], ["solve8", "make-plot"])
        self.assertEqual(self.finish(sent["batch"])["failed"], {})
        self.assertTrue(self.study.check()["current"])
        self.assertEqual(self.study.read("plot"), b"A BY 8")


class NoSilentFailure(SlurmCase):
    """no-silent-failure"""

    def test_a_failure_is_reported_with_what_it_blocked_and_stays_readable(self):
        self.commands("echo {n:value} > {o}; echo oh no >&2; test {n:value} = 0", 2)
        self.upper("o1", "plot")
        batch = self.study.submit()["batch"]
        report = self.finish(batch)
        self.assertEqual(report["ran"], ["w0"])
        self.assertEqual(list(report["failed"]), ["w1"])
        self.assertIn("Exit status 1", report["failed"]["w1"]["error"])
        self.assertIn("oh no", report["failed"]["w1"]["log"])
        self.assertEqual(report["blocked"], ["make-plot"])
        self.assertFalse(report["succeeded"])
        self.assertEqual(self.study.collect(batch)[batch]["failed"], report["failed"])
        self.assertEqual((self.state("o1"), self.state("plot")), ("failed", "blocked"))


class ProofsShowTheirBasis(StudyCase):
    """proofs-show-their-basis. Needs PRAXIC_LEAN, and otherwise only checks the computation."""

    def test_the_rod(self):
        with mock.patch.object(sys, "path", [str(ROD), *sys.path]):
            import study as rod
        with rod.prepare(self.root) as s:
            report = rod.compute(s)
            self.assertIn("solution-160-t8", report["reused"])
            self.assertTrue(report["current"])
            self.assertEqual(rod.compute(s)["ran"], [])
            if "PRAXIC_LEAN" in os.environ:
                rod.conclude(s)
                roots = {a["name"] for a in s.trace("safe")["assumptions"]}
                self.assertLessEqual({"model-holds", "limit", "mesh-error.reasoning"}, roots)
                self.assertEqual(s.show("safe")["state"], "current")


if __name__ == "__main__":
    unittest.main()

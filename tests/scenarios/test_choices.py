"""results-choose-next-steps, as a researcher meets it. See docs/promises.md."""

import signal

import praxic
from praxic import Error
from tests.helpers import StudyCase
from tests.workflow.helpers import SlurmCase

# The error halves with each doubling of the panels.
SOLVE = """\
import json, sys
_, panels, scale, solution = sys.argv
json.dump({"panels": int(panels), "error": float(scale) / int(panels)}, open(solution, "w"))
"""
REFINE = """\
import json, sys
_, solution, tolerance, steps = sys.argv
found = json.load(open(solution))
n = 2 * found["panels"]
json.dump([] if found["error"] <= float(tolerance) else [
    {"use": "solve", "name": f"solve-{n}", "inputs": {"code": "solve.py", "scale": "scale"},
     "values": {"panels": n}, "outputs": {"solution": f"solution-{n}"}},
    {"use": "refine", "name": f"refine-{n}",
     "inputs": {"rule": "refine.py", "solution": f"solution-{n}", "tolerance": "tolerance"},
     "outputs": {"next": f"next-{n}"}},
], open(steps, "w"))
"""
PICK = """\
import json, pathlib, sys
scores = {p.name: float(p.read_text()) for p in pathlib.Path(sys.argv[1]).iterdir()}
best = min(scores, key=scores.get)
json.dump([{"use": "finish", "name": f"finish-{best}", "inputs": {"from": f"score-{best}"},
            "outputs": {"o": f"final-{best}"}}], open(sys.argv[2], "w"))
"""


class Refinement:
    """Refine until the error is small enough. Only the first solve and its decision are declared."""

    def refinement(self, tolerance=0.02, scale=1.0, limit=None):
        s = self.study
        for name, text in (("solve.py", SOLVE), ("refine.py", REFINE)):
            s.file(self.write(name, text))
        s.value("scale", scale)
        s.value("tolerance", tolerance)
        s.template("solve", "python3 {code:path} {panels:value} {scale:value} {solution}", outputs=["solution"])
        s.template("refine", "python3 {rule:path} {solution:path} {tolerance:value} {next}",
                   outputs=["next"], chooses="next", limit=limit)
        s.use("solve", name="solve-10", inputs={"code": "solve.py", "panels": 10, "scale": "scale"},
              outputs={"solution": "solution-10"})
        s.use("refine", name="refine-10", outputs={"next": "next-10"},
              inputs={"rule": "refine.py", "solution": "solution-10", "tolerance": "tolerance"})

    def solutions(self, state="current"):
        return sorted(int(n.removeprefix("solution-")) for n in self.study.names()
                      if n.startswith("solution-") and self.state(n) == state)


class ResultsChooseNextSteps(Refinement, StudyCase):
    """results-choose-next-steps"""

    def test_refine_until_the_error_is_small_enough(self):
        self.refinement()
        report = self.study.run("next-10")
        self.assertTrue(report["succeeded"] and report["current"], report)
        self.assertEqual(self.solutions(), [10, 20, 40, 80])
        self.assertEqual(report["chosen"]["refine-10"]["steps"], ["solve-20", "refine-20"])
        self.assertEqual(report["chosen"]["refine-80"]["steps"], [])
        again = self.study.run("next-10")
        self.assertEqual((again["ran"], again["current"]), ([], True))

    def test_every_step_shows_the_result_and_the_rule_that_led_to_it(self):
        self.refinement()
        self.study.run()
        trace = self.study.trace("solution-40")
        self.assertEqual(trace["steps"]["solution-40"]["chosen_by"], "next-20")
        self.assertLessEqual({"refine.py", "solution-20", "tolerance"}, set(trace["steps"]["next-20"]["rests_on"]))
        self.assertEqual(trace["steps"]["solution-20"]["chosen_by"], "next-10")
        self.assertLessEqual({"refine.py", "solve.py", "tolerance", "solve-10.panels"}, self.roots("solution-40"))
        self.assertEqual(self.study.show("solution-40")["chosen_by"], "next-20")
        self.assertEqual(self.study.show("next-20")["chose"], ["solve-40", "refine-40"])
        self.assertLessEqual({"solution-40", "solution-80"}, set(self.study.affects("solution-10")["loses_support"]))
        self.assertLessEqual({"solution-20", "next-40"}, set(self.study.affects("refine.py")["may_change"]
                                                              + self.study.affects("refine.py")["loses_support"]))

    def test_continue_only_the_best_of_several_branches(self):
        s = self.study
        s.file(self.write("pick.py", PICK))
        s.template("score", ["sh", "-c", "echo {x:value} > {o}"], outputs=["o"])
        s.template("finish", ["sh", "-c", "echo final; cat {from:path} > {o}"], outputs=["o"])
        s.template("pick", "python3 {rule:path} {scores/:path} {next}", outputs=["next"], chooses="next")
        for name, x in (("a", 5), ("b", 3), ("c", 4)):
            s.value(f"x-{name}", x)
            s.use("score", name=f"score-{name}-run", inputs={"x": f"x-{name}"}, outputs={"o": f"score-{name}"})
        s.use("pick", name="pick", inputs={"rule": "pick.py", "scores/": {n: f"score-{n}" for n in "abc"}},
              outputs={"next": "best"})
        self.assertTrue(s.run()["current"])
        self.assertEqual(self.state("final-b"), "current")
        self.assertNotIn("final-a", s.names())
        self.assertLessEqual({"x-a", "x-b", "x-c", "pick.py"}, self.roots("final-b"))

        # Another branch wins. The earlier end stays readable but is no longer current.
        s.judge("done", "The final result is good", evidence=["final-b"], who="Ada", reasoning="I looked")
        s.value("x-a", 1)
        self.assertNotIn(self.state("final-b"), ("current", "no longer chosen"))
        report = s.run()
        self.assertEqual(set(report["ran"]), {"score-a-run", "pick", "finish-a"})
        self.assertEqual(report["chosen"]["pick"], {"steps": ["finish-a"], "dropped": ["finish-b"]})
        self.assertEqual((self.state("final-a"), self.state("final-b")), ("current", "no longer chosen"))
        self.assertEqual((self.state("done"), s.read("final-b")), ("unsupported", b"3\n"))

        # And back again. Nothing has to be computed twice.
        s.value("x-a", 5)
        self.assertEqual(s.run()["ran"], [])
        self.assertEqual([self.state(n) for n in ("final-a", "final-b", "done")],
                         ["no longer chosen", "current", "current"])

    def test_a_changed_rule_or_result_that_chooses_the_same_repeats_nothing_else(self):
        self.refinement()
        self.study.run()
        self.write("refine.py", REFINE + "# a comment\n")
        self.assertEqual(self.solutions(), [10])
        self.assertEqual(self.state("solution-80"), "waiting")
        self.assertEqual(self.study.run()["ran"], ["refine-10", "refine-20", "refine-40", "refine-80"])
        self.assertEqual(self.solutions(), [10, 20, 40, 80])

    def test_a_new_choice_stops_earlier_and_keeps_what_was_computed(self):
        self.refinement()
        self.study.run()
        self.study.value("tolerance", 0.05)
        plan = self.study.plan()
        self.assertEqual(plan["run"], ["refine-10"])  # nothing runs that may not be wanted
        self.assertIn("refine-20", plan["undecided"])
        report = self.study.run()
        self.assertEqual(report["ran"], ["refine-10", "refine-20"])
        self.assertEqual((self.solutions(), self.solutions("no longer chosen")), ([10, 20], [40, 80]))
        self.assertIn(b"80", self.study.read("solution-80"))
        # A stricter tolerance continues from the results that are there.
        self.study.value("tolerance", 0.01)
        ran = self.study.run("next-10")["ran"]
        self.assertEqual([n for n in ran if n.startswith("solve")], ["solve-160"])
        self.assertEqual(self.solutions(), [10, 20, 40, 80, 160])

    def test_what_relies_on_a_step_waits_for_its_choice(self):
        self.refinement()
        self.study.run()
        s = self.study
        s.template("plot", ["sh", "-c", "cat {x:path} > {y}"], outputs=["y"])
        s.use("plot", name="make-plot", inputs={"x": "solution-80"}, outputs={"y": "plot"})
        self.assertEqual(s.run("plot")["ran"], ["make-plot"])
        s.value("tolerance", 0.05)
        self.assertEqual(self.state("plot"), "waiting")
        report = s.run("plot")
        self.assertEqual((report["current"], report["not_chosen"]), (False, ["plot"]))
        self.assertEqual(self.state("plot"), "unsupported")
        # The same step can be kept without the choice.
        s.use("solve", name="solve-80", inputs={"code": "solve.py", "panels": 80, "scale": "scale"},
              outputs={"solution": "solution-80"})
        self.assertEqual((self.state("plot"), s.run("plot")["ran"]), ("current", []))

    def test_a_rule_that_fails_stops_its_branch_and_says_so(self):
        self.refinement()
        self.study.run()
        self.write("refine.py", "raise SystemExit('no idea')")
        report = self.study.run()
        self.assertFalse(report["succeeded"])
        self.assertIn("no idea", report["failed"]["refine-10"]["log"])
        self.assertEqual((self.state("solution-10"), self.state("solution-20")), ("current", "waiting"))
        self.write("refine.py", REFINE)
        self.assertTrue(self.study.run()["current"])

    def test_a_choice_that_makes_no_sense_changes_nothing_and_stays_visible(self):
        self.refinement()
        for text, problem in (
            ("nonsense", "not JSON"), ("{}", "not a list"), ('[{"use": "nothing", "name": "x"}]', "nothing"),
            ('[{"use": "solve", "name": "x", "values": {"panels": 1}}]', "also needs"),
            ('[{"use": "solve", "name": "good", "inputs": {"code": "solve.py", "scale": "scale"}, '
             '"values": {"panels": 1}}, {"use": "solve", "nme": "x"}]', "nme"),
            ('[{"use": "solve", "name": "solve-10", "inputs": {"code": "solve.py", "scale": "scale"}, '
             '"values": {"panels": 11}, "outputs": {"solution": "solution-10"}}]', "rests on"),
        ):
            with self.subTest(problem):
                self.write("refine.py", f"import sys; open(sys.argv[3], 'w').write({text!r})")
                before = self.study.names()
                report = self.study.run("next-10")
                self.assertFalse(report["succeeded"])
                self.assertIn(problem, report["not_followed"]["refine-10"])
                self.assertEqual(self.study.names(), before)
                self.assertEqual(self.state("next-10"), "not followed")
                self.assertFalse(self.study.check("next-10")["current"])
        self.assertEqual(self.state("solution-10"), "current")

    def test_a_search_that_never_ends_is_stopped_and_can_go_on(self):
        self.refinement(tolerance=0, limit=6)
        report = self.study.run("next-10")
        self.assertFalse(report["succeeded"])
        self.assertIn("more than 6 steps", report["not_followed"]["refine-80"])
        self.assertEqual(self.solutions(), [10, 20, 40, 80])
        self.study.template("refine", "python3 {rule:path} {solution:path} {tolerance:value} {next}",
                            outputs=["next"], chooses="next", limit=8)
        report = self.study.run("next-10")
        self.assertEqual(report["ran"], ["solve-160", "refine-160"])
        self.assertIn("more than 8 steps", report["not_followed"]["refine-160"])

    def test_a_failed_step_does_not_stop_other_branches(self):
        self.refinement()
        self.write("solve.py", "import sys\nassert sys.argv[1] != '40', 'too fine'\n" + SOLVE)
        self.study.value("other", 5.0)
        self.study.use("solve", name="b", inputs={"code": "solve.py", "panels": 7, "scale": "other"},
                       outputs={"solution": "solution-7"})
        report = self.study.run()
        self.assertEqual((list(report["failed"]), report["blocked"]), (["solve-40"], ["refine-40"]))
        self.assertEqual(self.solutions(), [7, 10, 20])

    def test_the_choice_survives_deletion_import_and_removal(self):
        self.refinement()
        self.study.run()
        self.study.drop("next-20")
        self.assertEqual(self.solutions(), [10, 20, 40, 80])
        self.study.clean()
        self.assertTrue(self.study.check()["current"])

        folder = self.root / "report"
        folder.mkdir()
        with praxic.open_study(folder, create=True) as other:
            other.import_study(self.root, "up")
            self.assertTrue(other.check()["current"])
            self.assertEqual(other.show("up/solution-40")["chosen_by"], "up/next-20")
            other.value("up/tolerance", 0.01)
            other.run("up/next-10")
            self.assertEqual(other.show("up/solution-160")["state"], "current")
            other.import_study(self.root, "up")
            self.assertEqual(other.show("up/solution-80")["state"], "current")
            self.assertEqual(other.read("up/tolerance"), b"0.01")
            self.assertEqual(other.show("up/solution-160")["state"], "current")

        # A removed step comes back, because the decision still asks for it.
        gone = self.study.remove("solution-40", cascade=True)["removed"]
        self.assertIn("next-40", gone)
        self.assertIn("solution-80", gone)
        self.assertEqual(self.state("next-20"), "not followed")
        self.study.run("next-10")
        self.assertEqual(self.solutions(), [10, 20, 40, 80])

    def test_a_new_tolerance_there_changes_the_choices_here(self):
        self.refinement(tolerance=0.01)
        self.study.run()
        with praxic.open_study(self.root / "report", create=True) as other:
            other.import_study(self.root, "up")
            self.assertEqual(other.show("up/solution-160")["state"], "current")
            self.study.value("tolerance", 0.02)
            self.study.run("next-10")
            other.import_study(self.root, "up")
            self.assertEqual(other.read("up/tolerance"), b"0.02")
            self.assertEqual(other.show("up/solution-80")["state"], "current")
            self.assertEqual(other.show("up/solution-160")["state"], "no longer chosen")

    def test_a_step_cannot_choose_what_it_rests_on(self):
        s = self.study
        s.template("loop", ["sh", "-c", "cat {x:path} > {next}"], outputs=["next"], chooses="next")
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        s.value("steps", [{"use": "copy", "name": "c", "inputs": {"x": "steps"}, "outputs": {"o": "copied"}}])
        s.use("loop", name="l", inputs={"x": "steps"}, outputs={"next": "next"})
        self.assertTrue(s.run()["current"])
        with self.assertRaisesRegex(Error, "itself"):
            s.use("loop", name="l", inputs={"x": "copied"}, outputs={"next": "next"})

    def test_two_decisions_cannot_own_one_step(self):
        s = self.study
        s.template("loop", ["sh", "-c", "cat {x:path} > {next}; true {n:value}"], outputs=["next"], chooses="next")
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        s.value("steps", [{"use": "copy", "name": "c", "inputs": {"x": "steps"}, "outputs": {"o": "copied"}}])
        for n in (1, 2):
            s.use("loop", name=f"l{n}", inputs={"x": "steps", "n": n}, outputs={"next": f"next{n}"})
        report = s.run()
        self.assertIn("already a step of", str(report["not_followed"]))
        self.assertEqual(len(report["not_followed"]), 1)

    def test_a_run_that_was_killed_continues(self):
        self.refinement()
        self.write("solve.py", (
            "import os, sys\nif sys.argv[1] == '40' and not os.path.exists(%r):\n"
            "    open(%r, 'w'); os.kill(os.getppid(), 9); os.kill(os.getpid(), 9)\n") % (
                (str(self.root / "killed"),) * 2) + SOLVE)
        report = self.study.run()  # the runner dies in the middle of a later round
        self.assertFalse(report["succeeded"])
        self.assertEqual(self.solutions(), [10, 20])
        self.assertEqual(self.study.run()["ran"], ["solve-40", "refine-40", "solve-80", "refine-80"])
        self.assertEqual(self.solutions(), [10, 20, 40, 80])


class ResultsChooseNextStepsOnSlurm(Refinement, SlurmCase):
    """results-choose-next-steps, with a stand-in for Slurm"""

    def test_a_study_goes_on_until_it_is_done(self):
        self.refinement()
        lines = []
        report = self.study.follow("next-10", every=0.02, idle_seconds=30, _tell=lines.append)
        self.assertTrue(report["succeeded"] and report["current"], report)
        self.assertEqual(self.solutions(), [10, 20, 40, 80])
        self.assertEqual(len(report["pools"]), 1)  # every step used the same job
        self.assertIn("refine-80 chose to stop", lines)
        self.assertEqual(self.study.status()["running"], [])
        self.assertEqual(self.study.follow("next-10", every=0.02)["pools"], [])

    def test_jobs_that_end_early_are_replaced(self):
        self.refinement()
        report = self.study.follow("next-10", every=0.02, idle_seconds=0)
        self.assertTrue(report["succeeded"] and report["current"], report)
        self.assertGreater(len(report["pools"]), 1)

    def test_a_follower_that_dies_is_started_again(self):
        self.refinement()
        gate = self.root / "gate"
        self.write("solve.py", f"import os, sys, time\nwhile sys.argv[1] == '40' and not os.path.exists({str(gate)!r}):\n"
                               "    time.sleep(0.01)\n" + SOLVE)
        options = "follow", "next-10", "--every", "0.02", "--idle-seconds", "30"
        first = self.start(*options)
        self.wait_for(lambda: any(ops.get("solve-40") == "running" for ops in self.study.status()["operations"].values()))
        first.send_signal(signal.SIGKILL)
        first.wait()
        gate.touch()
        out, err = self.start(*options).communicate(timeout=30)
        self.assertEqual(self.solutions(), [10, 20, 40, 80], err)
        self.assertEqual(len(list(self.home.glob("*.pid"))), 1)  # the second one used the job of the first

    def test_a_failure_ends_the_wait_and_is_not_repeated(self):
        self.refinement()
        self.write("solve.py", "import sys\nassert sys.argv[1] != '40', 'too fine'\n" + SOLVE)
        for _ in range(2):  # also not by a new follower
            report = self.study.follow("next-10", every=0.02, idle_seconds=30)
            self.assertFalse(report["succeeded"])
            self.assertEqual((list(report["failed"]), report["blocked"]), (["solve-40"], ["refine-40"]))
        self.assertEqual(self.solutions(), [10, 20])

    def test_cancelling_stops_the_study(self):
        self.refinement()
        self.write("solve.py", "import time\ntime.sleep(30)\n")
        follower = self.start("follow", "next-10", "--every", "0.02")
        self.wait_for(lambda: any(ops.get("solve-10") == "running" for ops in self.study.status()["operations"].values()))
        pool, = self.study.status()["pools"]
        self.study.cancel(pool)
        out, err = follower.communicate(timeout=30)
        self.assertEqual(follower.returncode, 1, err)
        self.assertIn("cancelled", out)

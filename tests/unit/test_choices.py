"""Edge cases of decisions: older studies, plain Slurm commands, retries, and random changes."""

import random
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from praxic import open_study, unattended, view
from praxic.cli import main
from praxic.graph.records import VERSION
from praxic.workflow import engine
from tests.helpers import StudyCase, stranded
from tests.scenarios.test_choices import REFINE, SOLVE, Refinement
from tests.workflow.helpers import SlurmCase


def without_decisions(study, version=11):
    """As the Praxic before decisions left it."""
    for table, column in (("data", "followed"), ("operation", "chosen"), ("pool", "follower")):
        study.records.db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    study.records.db.execute(f"PRAGMA user_version = {version}")


class Local(Refinement, StudyCase):
    def test_a_study_of_format_11_is_upgraded_by_the_first_change(self):
        s = self.study
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        s.value("a", 1)
        s.use("copy", name="c", inputs={"x": "a"}, outputs={"o": "b"})
        batch = stranded(s, "b")
        engine.work(batch)
        without_decisions(s)
        with open_study(self.root, read_only=True) as reader:
            self.assertIn(batch.name, reader.status()["running"])
        self.assertEqual(s.records.version, 11)
        s.value("a", 1)  # changes nothing
        self.assertEqual(s.records.version, 11)
        self.assertEqual(s.collect()[batch.name]["ran"], ["c"])
        self.assertEqual((s.records.version, self.state("b")), (VERSION, "current"))
        self.refinement()
        self.assertTrue(s.run()["current"])

    def test_format_12_without_decision_columns_can_continue_after_collection(self):
        s = self.study
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        s.value("a", 1)
        s.use("copy", name="c", inputs={"x": "a"})
        batch = stranded(s)
        engine.work(batch)
        without_decisions(s, 12)
        self.assertEqual(s.collect()[batch.name]["ran"], ["c"])
        s.use("copy", name="another", inputs={"x": 2})
        self.assertTrue(s.run()["succeeded"])

    def random_changes(self, seed):
        roll, s = random.Random(seed), self.study
        tolerance, scale, comment = 0.02, 1.0, 0
        self.refinement(tolerance, scale)
        history = []
        for _ in range(8):
            change = roll.choice(["tolerance", "scale", "rule", "drop", "remove", "run", "run"])
            history.append(change)
            names = [n for n in s.names() if n.startswith(("next-", "solution-")) and s.show(n).get("run")]
            if change == "tolerance":
                s.value("tolerance", tolerance := roll.choice([0.02, 0.03, 0.06, 0.2]))
            elif change == "scale":
                s.value("scale", scale := roll.choice([0.5, 1.0]))
            elif change == "rule":
                comment = roll.randrange(3)
                self.write("refine.py", REFINE + f"# {comment}\n")
            elif change == "drop" and names:
                s.drop(roll.choice(names))
            elif change == "remove" and (some := [n for n in names if n not in ("next-10", "solution-10")]):
                s.remove(roll.choice(some), cascade=True)
            wanted, n = [10], 10
            while scale / n > tolerance:
                wanted.append(n := 2 * n)
            if change == "run":
                self.assertTrue(s.run("next-10")["current"], history)
                self.assertEqual(self.solutions(), wanted, history)
                self.assertEqual(s.run("next-10")["ran"], [], history)
            # Whatever counts as current is what a new study would have.
            self.assertLessEqual(set(self.solutions()), set(wanted), history)

    def test_fresh_repeats_the_decision_and_what_it_led_to_once(self):
        self.refinement(tolerance=0.05)
        self.study.run()
        report = self.study.run("next-10", fresh=True)
        self.assertEqual((report["current"], len(report["ran"])), (True, len(set(report["ran"]))))
        self.assertIn("refine-10", report["ran"])

    def test_the_command_line_tells_what_was_chosen_and_why(self):
        self.refinement()
        self.study.template("again", "python3 {rule:path} {solution:path} {tolerance:value} {next}",
                            outputs=["next"], chooses="next", limit=2)
        shown = self.call("show", "--template", "again")
        self.assertIn("next", shown)
        self.assertIn("refine-20 chose solve-40, refine-40", self.call("run", "next-10"))
        self.assertIn("chosen by next-10", self.call("trace", "solution-20"))
        self.assertIn("chose: solve-20, refine-20", self.call("show", "next-10"))
        self.call("value", "tolerance", "0.05")
        self.assertIn("Waits for a decision: solve-20", self.call("plan", "next-10"))
        self.assertIn("No longer chosen: solve-40, refine-40", self.call("run", "next-10"))
        status = self.call("status")
        self.assertIn("next-20 does not choose it any more", status)
        self.assertIn("praxic remove solve-40 --cascade", status)
        self.assertNotIn("praxic plan", status)
        self.assertIn({"from": "next-10", "to": "solve-20", "kind": "chose"}, view.model(self.study)["edges"])
        self.call("remove", "solve-40", "--cascade")
        self.call("check")
        self.call("template", "refine", "python3 {rule:path} {solution:path} {tolerance:value} {next}",
                  "-o", "next", "--chooses", "next", "--limit", "1")
        self.call("value", "tolerance", "0.01")
        self.assertIn("more than 1 steps would follow", self.call("run", "next-10", code=1))
        self.assertIn("not followed", self.call("check", code=1))

    def call(self, *args, code=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            found = main(["--root", str(self.root), *args])
        self.assertEqual(found or 0, code, (out.getvalue(), err.getvalue()))
        return out.getvalue()


for number in range(4):  # these leave what a new study would choose
    setattr(Local, f"test_random_changes_{number}", lambda self, seed=number: self.random_changes(seed))


class OnSlurm(Refinement, SlurmCase):
    def test_plain_collect_declares_the_steps_and_add_starts_them(self):
        self.refinement(tolerance=0.05)
        pool = self.study.submit("next-10", idle_seconds=30)["pool"]
        self.wait_for(lambda: "refine-10" in self.study.collect(pool)[pool]["ran"])
        self.assertEqual(self.state("solution-20"), "not run")
        self.assertEqual(self.study.plan("next-10")["run"], ["solve-20", "refine-20"])
        self.study.add(pool, "next-10")
        self.wait_for(lambda: self.study.collect(pool) and self.study.check("next-10", "next-20")["current"])
        self.study.close_pool(pool)
        self.finish(pool)
        self.assertEqual(self.solutions(), [10, 20])

    def test_work_that_outlives_its_jobs_is_given_up(self):
        self.refinement()
        # The job ends under this step each time.
        self.write("solve.py", "import os, sys, time\nif sys.argv[1] == '20':\n"
                               "    os.kill(os.getppid(), 9); time.sleep(30)\n" + SOLVE)
        lines = []
        report = self.study.follow("next-10", every=0.02, idle_seconds=0, _tell=lines.append)
        self.assertFalse(report["succeeded"])
        self.assertEqual(self.solutions(), [10])
        self.assertLessEqual(len(report["pools"]), unattended.TRIES + 1, lines)

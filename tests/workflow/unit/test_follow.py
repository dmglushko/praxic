"""``praxic follow`` when Slurm, the study or the follower itself fails. Slurm is a stand-in."""

import contextlib
import io
import threading
from pathlib import Path
from unittest import mock

from praxic import Error, cli, irrelevant, unattended
from praxic.unattended import Follower
from praxic.workflow import engine, machines, slurm, submission
from praxic.workflow.batches import Batches
from tests.helpers import stranded
from tests.unit.test_decisions import DecisionCase, step
from tests.workflow.helpers import SlurmCase


class Killed(BaseException):
    """What a follower does not survive."""


class FollowCase(DecisionCase, SlurmCase):
    def setUp(self):
        super().setUp()
        self.lines = []

    def follow(self, *targets, **options):
        return self.study.follow(*targets, **{"every": 0.02, "idle_seconds": 30, "_tell": self.lines.append, **options})

    def chain(self):
        """Two decisions, one after the other, and a last step."""
        self.study.template("twice", ["sh", "-c", "cat {x:path} {x:path} > {o}"], outputs=["o"])
        self.decide("first", step("a", "one"), self.chooser("second", ["second", step("b", "a.out", use="twice")]))

    def slow(self, name="slow", **resources):
        """A template that waits for the file ``name``."""
        self.study.template(name, ["sh", "-c", f"while ! test -e {self.root}/go-{name}; do sleep 0.01; done; "
                                   "cat {x:path} > {o}"], outputs=["o"], resources=resources)
        self.addCleanup(self.go, name)

    def go(self, name="slow"):
        (self.root / f"go-{name}").touch()

    def jobs(self):
        return len(list(self.home.glob("*.pid")))

    def working(self, pool):
        """Without sacct only a worker that began can be seen to end."""
        self.wait_for(lambda: self.study.status()["pools"][pool]["workers"][0]["state"] == "working")

    def patience(self, seconds):
        change = mock.patch.object(unattended, "PATIENCE", seconds)
        change.start()
        self.addCleanup(change.stop)


class Answers(FollowCase):
    """Success means that everything named is up to date, whoever asks."""

    def refused(self, *targets, **parts):
        for attempt in ("first", "restarted"):
            with self.subTest(attempt):
                report = self.follow(*targets)
                self.assertEqual((report["succeeded"], report["current"]), (False, False), report)
                for key, value in parts.items():
                    self.assertIn(value, str(report[key]))

    def test_what_a_dropped_step_leaves_behind(self):
        self.decide("d", step("a", "one"))
        self.follow()
        self.copy("b", "a.out")
        self.study.claim("fine", "All is well")
        self.follow()
        self.study.judge("fine", evidence=["a.out"], who="Ada", reasoning="I looked")
        self.says("d")
        self.refused("a.out", not_chosen="a.out")
        self.refused("b.out", not_chosen="b.out")
        self.refused("fine", not_chosen="fine")
        self.refused(not_chosen="b.out")
        self.assertTrue(self.follow("d")["succeeded"])

    def test_a_claim_that_needs_review_or_was_withdrawn(self):
        s = self.study
        self.copy("b", "one")
        self.follow()
        s.judge("fine", "All is well", evidence=["b.out"], who="Ada", reasoning="I looked")
        self.assertTrue(self.follow("fine")["succeeded"])
        s.value("one", 2)
        self.refused("fine", problems="needs review")
        s.confirm("fine", who="Ada")
        s.withdraw("fine", "I was wrong")
        self.refused("fine", problems="withdrawn")

    def test_without_names_only_what_it_can_do_counts(self):
        s = self.study
        self.copy("b", "one")
        self.follow()
        s.judge("fine", "All is well", evidence=["b.out"], who="Ada", reasoning="I looked")
        s.value("one", 2)
        for _ in range(2):
            report = self.follow()
            self.assertEqual((report["succeeded"], report["current"]), (True, False))
            self.assertEqual(report["problems"]["fine"]["state"], "needs review")
        s.template("bad", ["sh", "-c", "cat {x:path} > {o}; exit 3"], outputs=["o"])
        s.use("bad", name="z", inputs={"x": "one"}, outputs={"o": "z.out"})
        self.copy("after", "z.out")
        self.refused(failed="z", blocked="after")

    def test_an_idle_study_with_a_claim_for_review_needs_only_one_plan(self):
        s = self.study
        self.copy("evidence", "one")
        s.run()
        s.judge("review", "Good", evidence=["evidence.out"], who="Ada", reasoning="I checked")
        s.value("one", 2)
        s.run("evidence")
        for ask in (s.run, self.follow):
            with mock.patch.object(s, "_plan", wraps=s._plan) as plan:
                report = ask()
                self.assertEqual((report["succeeded"], report["current"]), (True, False))
                self.assertEqual(report["problems"]["review"]["state"], "needs review")
                self.assertEqual(plan.call_count, 1)

    def test_without_names_it_also_tells_about_what_no_step_uses(self):
        s = self.study
        self.copy("b", "one")
        s.value("spare", 7)
        s.claim("idea", "Maybe")
        s.claim("used", "The input does not matter")
        s.ignore("x", because="used", given={}, template="copy")
        for name in ("spare", "idea", "used"):  # b takes the last one into account, so its own state is enough
            s.withdraw(name, "I was wrong")
        for ask in (s.run, self.follow):
            report = ask()
            self.assertEqual((report["succeeded"], report["current"], list(report["problems"])), (True, False, ["spare", "idea"]))
            self.assertFalse(ask("idea")["succeeded"])

    def test_a_rule_above_the_target_that_fails(self):
        s = self.study
        self.decide("root", self.chooser("d", ["d", step("a", "one")]))
        self.follow()
        self.copy("b", "a.out")
        self.follow()
        s.value("d-steps", "nonsense")
        self.refused("b.out", not_followed="not JSON")
        s.template("say", ["sh", "-c", "echo no idea >&2; cat {x:path} > {next}; exit 3"], outputs=["next"],
                   chooses="next")
        self.refused("b.out", failed="root")


    def test_a_decision_that_was_withdrawn(self):
        self.decide("d", step("a", "one"))
        self.follow()
        self.study.withdraw("d.next", "I was wrong")
        self.study.value("one", 2)
        self.refused("a.out", problems="withdrawn")
        self.assertEqual(self.jobs(), 1)

    def test_a_command_that_failed_is_not_tried_under_another_name(self):
        self.study.template("bad", ["sh", "-c", f"echo x >> {self.root}/tries; cat {{x:path}} > {{o}}; exit 3"],
                            outputs=["o"])
        self.decide("d", step("a", "one", use="bad"), self.chooser("e", ["e", step("b", "one", use="bad")]))
        self.refused("d", blocked="b", failed="Exit status 3")
        self.assertEqual((self.root / "tries").read_text(), "x\n")
        self.assertIn("FAILED b: a does the same work and failed", self.lines)


class Upgrades(FollowCase):
    def setUp(self):
        super().setUp()
        for name, limit in (("a", 10), ("b", 20)):
            self.study.template(f"job{limit}", "false {x:path} {o}", outputs=["o"], resources={"seconds": limit})
            self.study.use(f"job{limit}", name=name, inputs={"x": "one"}, outputs={"o": f"{name}.out"})

    def test_an_old_batch_requires_its_own_workers(self):
        pool = stranded(self.study, jobs=["17"])
        # Written by stranded with these declarations on 92be91f and c46dada, byte for byte.
        fixture = Path(__file__).with_name("shared-format-8.json")
        (pool / "manifest.json").write_bytes(fixture.read_bytes())
        with self.assertRaisesRegex(engine.BatchFormatError, "version that submitted"):
            engine.load(pool)
        self.assertEqual(self.jobs(), 0)

    def test_old_failure_records_remember_each_limit(self):
        self.study.run()
        state = self.study.batches.state
        for name, entry in state.failures().items():
            fields = {"pool", "batch", "directory", "declaration", "inputs", "logs", "blocked_by"}
            if name == "a":
                fields.add("error")
            state.set_failure(name, {k: v for k, v in entry.items() if k in fields})
        self.assertEqual(list(self.follow("b")["failed"]), ["a"])
        self.assertEqual(self.jobs(), 0)


class Allocations(FollowCase):
    """Jobs end before their work does."""

    def deadly(self, when):
        """A template whose command kills its own job if ``when`` holds for {x} or the number of starts."""
        tries = self.root / "tries"
        self.study.template("work", ["sh", "-c", f"echo {{x:value}} >> {tries}; n=$(wc -l < {tries}); if {when}; then "
                                     f"for f in {self.home}/*.pid; do kill -9 $(cat $f); done; sleep 9; fi; echo {{x:value}} > {{o}}"],
                            outputs=["o"])

    def started(self):
        return (self.root / "tries").read_text().split()

    def test_steps_that_never_started_do_not_count(self):
        self.deadly("test $((n % 4)) = 0")
        self.decide("d", *(step(f"a{i}", x=i, use="work") for i in range(14)))
        report = self.follow("d", cores=1)
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual((len(self.started()), self.jobs()), (18, 5))

    def test_a_step_that_ends_every_job_is_given_up(self):
        self.deadly("test {x:value} = 3")
        self.decide("d", *(step(f"a{i}", x=i, use="work") for i in range(6)), step("twin", x=3, use="work"))
        report = self.follow("d", cores=1)
        self.assertFalse(report["succeeded"])
        self.assertEqual(self.started().count("3"), 3, self.lines)
        self.assertEqual(set(report["unfinished"]), {"a3", "twin"})
        self.assertEqual([self.state(f"a{i}.out") for i in (0, 1, 2, 4, 5)], ["current"] * 5)
        self.assertNotIn("a5 did", " ".join(self.lines))

    def test_a_changed_step_starts_counting_again(self):
        self.deadly("test {x:value} = 3")
        self.study.use("work", name="a", inputs={"x": 3}, outputs={"o": "a.out"})

        def tell(line):
            self.lines.append(line)
            if "allocation 2" in line:
                self.deadly("test {x:value} = 3 -a $n -lt 4")

        self.assertTrue(self.follow("a", _tell=tell)["succeeded"], self.lines)

    def test_jobs_that_never_start_anything_end_too(self):
        self.script("sbatch", f"n=$(ls {self.home}/*.args 2>/dev/null | wc -l); printf '%s\\n' \"$@\" > {self.home}/$n.args; echo $n")
        self.script("sacct", f"for f in {self.home}/*.args; do n=$(basename $f .args); "
                             "echo \"$n|$(sed -n 's/^--job-name=//p' $f)|NODE_FAIL\"; done")
        self.study.use("copy", name="b", inputs={"x": "one"}, outputs={"o": "b.out"})
        report = self.follow("b")
        self.assertEqual((report["succeeded"], report["unfinished"]), (False, ["b"]))
        self.assertEqual(len(list(self.home.glob("*.args"))), 3)

    def test_a_pool_cancelled_before_does_not_stop_a_new_follower(self):
        self.slow()
        self.study.use("slow", name="s", inputs={"x": "one"}, outputs={"o": "s.out"})
        first = self.study.submit("s")["pool"]
        self.working(first)
        self.study.cancel(first)
        self.go()
        report = self.follow("s")
        self.assertTrue(report["succeeded"], (report, self.lines))
        (self.root / "go-slow").unlink()
        self.study.value("one", 2)

        def tell(line):
            self.lines.append(line)
            if line.startswith("Submitted"):
                self.study.cancel(line.partition("pool ")[2].partition(",")[0])

        self.assertIn("was cancelled", self.follow("s", _tell=tell)["stopped"])


    def test_a_pool_that_someone_else_collects_first_still_counts(self):
        def collect(line):
            self.lines.append(line)
            if line.startswith("Submitted"):
                self.finish(line.partition("pool ")[2].partition(",")[0])
            self.assertLess(self.jobs(), 5)

        self.deadly("true")
        self.study.use("work", name="a", inputs={"x": 3}, outputs={"o": "a.out"})
        report = self.follow("a", _tell=collect)
        self.assertEqual((report["succeeded"], report["unfinished"], self.jobs()), (False, ["a"], 3), self.lines)

    def test_a_pool_that_is_cancelled_and_collected_at_once_ends_it(self):
        self.slow()
        self.study.use("slow", name="s", inputs={"x": "one"}, outputs={"o": "s.out"})

        def cancel(line):
            self.lines.append(line)
            self.assertLess(self.jobs(), 3)
            if line.startswith("Submitted"):
                pool = line.partition("pool ")[2].partition(",")[0]
                self.working(pool)
                self.study.cancel(pool)
                self.finish(pool)

        self.assertIn("was cancelled", self.follow("s", _tell=cancel)["stopped"])
        self.assertEqual(self.jobs(), 1)

    def test_cancelling_a_pool_that_is_not_needed_any_more_ends_nothing(self):
        self.slow()
        self.slow("other", memory=5000)
        self.decide("d", step("s", "one", use="slow"))
        self.study.use("slow", name="s0", inputs={"x": "one"}, outputs={"o": "s0.out"})
        mine = self.study.submit("s0")["pool"]
        self.working(mine)

        def tell(line):
            self.lines.append(line)
            if "s waits for s0" in line:
                self.says("d", step("t", "one", use="other"))
            if line.startswith("Submitted t"):
                self.study.cancel(mine)
                self.finish(mine)
                self.go("other")

        report = self.follow("d", _tell=tell)
        self.assertTrue(report["succeeded"], (report, self.lines))

    def waiting(self, action):
        """Follow ``twin`` while a pool of the researcher computes the same as ``orig``. Act after the first look."""
        self.slow()
        for name in ("orig", "twin"):
            self.study.use("slow", name=name, inputs={"x": "one"}, outputs={"o": f"{name}.out"})
        pool, looks, look = self.study.submit("orig", idle_seconds=30)["pool"], [], Follower._launch
        self.working(pool)

        def then(follower):
            look(follower)
            looks.append(1)
            if len(looks) == 1:
                self.assertIn("twin waits for orig, which does the same work", self.lines)
                action(pool)

        with mock.patch.object(Follower, "_launch", then):
            return self.follow("twin")

    def test_cancelling_equal_work_that_it_waits_for_ends_it(self):
        def cancel(pool):
            self.study.cancel(pool)
            self.finish(pool)
            self.go()

        report = self.waiting(cancel)
        self.assertIn("was cancelled", report.get("stopped", ""), self.lines)
        self.assertEqual((report["succeeded"], self.jobs()), (False, 1))

    def test_cancelling_a_pool_whose_equal_work_is_done_ends_nothing(self):
        def cancel(pool):
            self.go()
            self.wait_for(lambda: self.study.collect(pool)[pool]["ran"])
            self.study.cancel(pool)

        report = self.waiting(cancel)
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual(self.jobs(), 1)

    def test_cancelling_equal_work_that_is_not_needed_any_more_ends_nothing(self):
        def cancel(pool):
            self.study.cancel(pool)
            self.finish(pool)
            self.study.use("slow", name="twin", inputs={"x": 7}, outputs={"o": "twin.out"})
            self.go()

        report = self.waiting(cancel)
        self.assertTrue(report["succeeded"], (report, self.lines))

    def test_the_time_limit_of_each_step_counts(self):
        tries = self.root / "tries"
        for name, seconds in (("short", 1), ("long", 30)):
            self.study.template(name, ["sh", "-c", f"echo x >> {tries}; sleep 1.5; cat {{x:path}} > {{o}}"],
                                outputs=["o"], resources={"seconds": seconds})
        self.decide("d", step("a", "one", use="short"), step("b", "one", use="long"))
        report = self.follow("d")
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual(tries.read_text(), "x\n")
        self.study.value("one", 2)
        self.decide("d", step("a", "one", use="short"), self.chooser("e", ["e", step("b", "one", use="long")]))
        report = self.follow("d")
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual(tries.read_text(), "x\n" * 3)

    def test_a_shared_command_that_fails_is_known_under_all_limits(self):
        tries = self.root / "tries"
        for name, seconds in (("short", 5), ("long", 30)):
            self.study.template(name, ["sh", "-c", f"echo x >> {tries}; cat {{x:path}} > {{o}}; exit 3"],
                                outputs=["o"], resources={"seconds": seconds})
        self.decide("d", step("a", "one", use="short"), step("b", "one", use="long"),
                    self.chooser("e", ["e", step("c", "one", use="short"), step("f", "one", use="long")]))
        for _ in range(2):
            self.assertFalse(self.follow("d")["succeeded"])
            self.assertEqual(tries.read_text(), "x\n", self.lines)

    def test_a_shared_command_failed_only_with_the_inputs_that_it_got(self):
        s, tries = self.study, self.root / "tries"
        s.claim("ignore", "The tag does not matter")
        s.template("tagged", ["sh", "-c", f"echo {{tag:value}} >> {tries}; test {{tag:value}} = 2 && cat {{x:path}} > {{o}}"],
                   outputs=["o"])
        for name, tag in (("a", 1), ("b", irrelevant(2, because="ignore", given={})), ("c", 2)):
            s.use("tagged", name=name, inputs={"x": "one", "tag": tag}, outputs={"o": f"{name}.out"})
        for _ in range(2):  # b has only seen the failure of a, and is not tried again
            self.assertFalse(self.follow("a", "b")["succeeded"])
            self.assertEqual(tries.read_text(), "1\n", self.lines)
        report = self.follow("c")
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual(tries.read_text(), "1\n2\n")

    def test_a_command_given_up_was_tried_only_with_the_inputs_that_it_got(self):
        s, tries = self.study, self.root / "tries"
        s.claim("ignore", "The tag does not matter")
        s.template("tagged", ["sh", "-c", f"echo {{tag:value}} >> {tries}; if test {{tag:value}} = 1; then for f in {self.home}/*.pid; "
                                          "do kill -9 $(cat $f); done; sleep 9; fi; cat {x:path} > {o}"], outputs=["o"])

        def use(name, tag):
            s.use("tagged", name=name, inputs={"x": "one", "tag": tag}, outputs={"o": f"{name}.out"})

        def tell(line):
            self.lines.append(line)
            if "allocation 3 of 3" in line:
                use("c", 2)

        use("a", 1)
        use("b", irrelevant(2, because="ignore", given={}))
        report = self.follow(_tell=tell)
        self.assertEqual((report["succeeded"], report["ran"], report["unfinished"]), (False, ["c"], ["a"]), report)
        self.assertEqual(tries.read_text(), "1\n1\n1\n2\n")


class Deleted(FollowCase):
    """The bytes of a result are gone and cannot be made again."""

    def test_they_are_not_planned_for_ever(self):
        s = self.study
        s.template("wide", ["sh", "-c", "(cat {x:path}; echo k) > {o}"], outputs=["o"], resources={"memory": 5000})
        s.template("dots", ["sh", "-c", "(cat {x:path}; echo n) > {o}"], outputs=["o"])
        s.template("once", ["sh", "-c", f"test ! -e {self.root}/broken && (cat {{x:path}}; echo k) > {{o}}"], outputs=["o"])
        self.copy("free", "one")
        plan, plans = type(s)._plan, []

        def counted(study, *targets, **options):
            plans.append(targets)
            self.assertLess(len(plans), 300, "It plans without end")
            return plan(study, *targets, **options)

        for template, why in (("once", "Exit status 1"), ("wide", "needs 5000 MiB")):
            s.value("one", template)
            s.use(template, name="k", inputs={"x": "one"}, outputs={"o": "k.out"})
            s.run("k", "free")
            s.drop("k.out")
            self.write("broken", "")
            s.use("dots", name="n", inputs={"x": "k.out"}, outputs={"o": "n.out"})
            for targets in (("n",), ("k",), ("k.out", "free")):
                with self.subTest(template, targets=targets), mock.patch.object(type(s), "_plan", counted):
                    plans.clear()
                    report = self.follow(*targets, memory=1000)
                    self.assertEqual((report["succeeded"], list(report["failed"])), (False, ["k"]), report)
                    self.assertIn(why, report["failed"]["k"]["error"])
            self.assertTrue(self.follow("free")["succeeded"])

    def test_a_chain_of_them_is_followed_to_the_command_that_cannot_run(self):
        s = self.study
        s.template("wide", ["sh", "-c", "(cat {x:path}; echo k) > {o}"], outputs=["o"], resources={"memory": 5000})
        s.template("once", ["sh", "-c", f"test ! -e {self.root}/broken && (cat {{x:path}}; echo k) > {{o}}"], outputs=["o"])
        s.template("more", ["sh", "-c", "(cat {x:path}; echo m) > {o}"], outputs=["o"])
        for template, why in (("once", "Exit status 1"), ("wide", "needs 5000 MiB")):
            for name, use, source in (("a", template, "one"), ("b", "more", "a.out"), ("c", "more", "b.out")):
                s.use(use, name=name, inputs={"x": source}, outputs={"o": f"{name}.out"})
            s.value("one", template)
            self.assertTrue(s.run("c")["succeeded"])
            s.drop("a.out", "b.out", "c.out")
            self.write("broken", "")
            s.use("more", name="new", inputs={"x": "c.out"}, outputs={"o": "new.out"})
            for targets in ((), ("new",), (), ("c",)):  # the first one collects the failure, the others only know of it
                with self.subTest(template, targets=targets):
                    report = self.follow(*targets, memory=1000)
                    self.assertEqual((report["succeeded"], list(report["failed"])), (False, ["a"]), report)
                    self.assertIn(why, report["failed"]["a"]["error"])
            (self.root / "broken").unlink()
            s.remove("new", cascade=True)

    def test_a_step_that_was_declared_again_is_tried_once(self):
        s, tries = self.study, self.root / "tries"
        s.template("once", ["sh", "-c", f"echo x >> {tries}; test ! -e {self.root}/broken && (cat {{x:path}}; echo k) > {{o}}"],
                   outputs=["o"])
        self.decide("d", step("a", "one", use="once"))
        self.assertTrue(self.follow("d")["succeeded"])
        s.drop("a.out")
        s.remove("a", cascade=True)
        self.write("broken", "")
        for _ in range(2):
            report = self.follow("d")
            self.assertEqual((report["succeeded"], list(report["failed"])), (False, ["a"]), report)
            self.assertEqual(tries.read_text(), "x\nx\n")


class Trouble(FollowCase):
    """Slurm fails in one of the ways that it does."""

    def named(self):
        """Let the queue show job names, as the real one does."""
        self.script("squeue", f"""cd {self.home}
for f in *.pid; do
  test -e "$f" || continue
  n=${{f%.pid}}
  if ps -o stat= -p $(cat $f) | grep -qv Z; then echo "$n RUNNING $(sed -n 's/^--job-name=//p' $n.args)"; fi
done""")

    def test_a_job_whose_reply_was_lost_is_found_again(self):
        self.chain()
        self.named()
        real = (self.home / "sbatch").rename(self.home / "real")  # used from now on, after one lost reply
        self.script("sbatch", f"{real} \"$@\" > /dev/null; mv {real} {self.home}/sbatch; echo timed out >&2; exit 1")
        report = self.follow("first")
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual((self.jobs(), report["unfinished"]), (1, []))

    def test_nothing_is_submitted_while_the_queue_does_not_answer(self):
        self.chain()
        down = self.home / "down"
        down.touch()
        for name in ("squeue", "sbatch"):
            real = (self.home / name).rename(self.home / f"real-{name}")
            self.script(name, f"test ! -e {down} || {{ echo $0 >> {self.home}/asked; echo offline >&2; exit 1; }}\n"
                              f"exec {real} \"$@\"")

        def tell(line):
            self.lines.append(line)
            if "offline" in line:
                self.assertEqual(self.study.status()["pools"], {})
                down.unlink()

        self.assertTrue(self.follow("first", _tell=tell)["succeeded"], self.lines)
        self.assertIn("offline", " ".join(self.lines))
        self.assertNotIn("sbatch", (self.home / "asked").read_text())

    def test_an_unconfirmed_submission_ends_with_what_to_do(self):
        self.chain()
        self.patience(0.2)
        good = (self.home / "sbatch").read_text()
        self.script("sbatch", "echo 'sbatch: error: Unable to contact slurm controller' >&2; exit 1")
        for _ in range(2):  # a new follower gives the same advice, and submits nothing twice
            report = self.follow("first")
            self.assertFalse(report["succeeded"])
            pool, = self.study.status()["running"]
            self.assertIn(f"praxic collect {pool} --confirm-ended", report["stopped"])
        (self.home / "sbatch").write_text(good)
        self.study.collect(pool, confirm_ended=True)
        self.assertTrue(self.follow("first")["succeeded"])

    def test_other_branches_go_on_beside_an_unconfirmed_submission(self):
        self.patience(0.3)
        self.slow()
        self.decide("d", step("a", "one"))
        self.study.use("slow", name="s", inputs={"x": "one"}, outputs={"o": "s.out"})
        good = (self.home / "sbatch").read_text()
        self.script("sbatch", "echo 'sbatch: error: Socket timed out' >&2; exit 1")
        self.follow("s")
        (self.home / "sbatch").write_text(good)
        report = self.follow("s", "d")
        self.assertEqual((report["succeeded"], self.state("a.out")), (False, "current"))
        self.assertIn("--confirm-ended", report["stopped"])

    def test_a_silent_queue_is_asked_again_for_a_while(self):
        self.chain()
        good, count = (self.home / "squeue").read_text(), self.home / "count"
        (self.home / "good").write_text(good)
        self.script("squeue", f"echo x >> {count}; test $(wc -l < {count}) -gt 5 || {{ echo offline >&2; exit 1; }}\n"
                              f"sh {self.home}/good")
        self.assertTrue(self.follow("first")["succeeded"])
        self.assertIn("offline", " ".join(self.lines))
        self.study.value("one", 2)
        self.script("squeue", "echo offline >&2; exit 1")
        self.patience(0.2)
        with self.assertRaisesRegex(Error, "offline.*Start praxic follow again"):
            self.follow("first")
        (self.home / "squeue").write_text(good)
        self.assertTrue(self.follow("first")["succeeded"])

    def test_a_definite_refusal_ends_it_and_closes_its_pools(self):
        self.slow()
        self.study.template("wide", "cp {x:path} {o}", outputs=["o"], resources={"cores": 2})
        self.decide("d", step("a", "one", use="wide"))
        self.study.use("slow", name="s", inputs={"x": "one"}, outputs={"o": "s.out"})
        good = (self.home / "sbatch").rename(self.home / "real")
        self.script("sbatch", f"test ! -e {self.home}/used || {{ echo 'sbatch: error: No such partition' >&2; exit 1; }}\n"
                              f"touch {self.home}/used; {good} \"$@\"")
        with self.assertRaisesRegex(Error, "No such partition"):
            self.follow("d", "s")
        pool, = self.study.status()["pools"]
        self.assertTrue(self.study.status()["pools"][pool]["closed"])
        self.go()
        self.assertTrue(self.finish(pool)["succeeded"])

    def test_a_step_that_fits_no_job_does_not_stop_the_others(self):
        self.study.template("wide", "cp {x:path} {o}", outputs=["o"], resources={"cores": 8})
        self.decide("d", step("w", "one", use="wide"), step("after", "w.out"), step("a", "one"))
        report = self.follow("d", cores=1)
        self.assertEqual((self.state("a.out"), list(report["failed"])), ("current", ["w"]))
        self.assertIn("needs 8 cores", report["failed"]["w"]["error"])
        self.assertFalse(report["succeeded"])

    def test_a_step_that_cannot_be_prepared_does_not_stop_the_others(self):
        s = self.study
        s.template("absent", "no-such-program {x:path} {o}", outputs=["o"])
        s.file(self.write("gone", "1"))
        self.decide("d", step("p", "one", use="absent"), step("after", "p.out"), step("q", "gone"), step("a", "one"))
        (self.root / "gone").unlink()
        report = self.follow("d")
        self.assertEqual((self.state("a.out"), set(report["failed"])), ("current", {"p", "q"}))
        self.assertIn("not installed", report["failed"]["p"]["error"])
        self.assertIn("gone", report["failed"]["q"]["error"])
        self.assertFalse(report["succeeded"])

    def test_a_lost_submission_that_nobody_needs_any_more_ends_too(self):
        self.patience(0.2)
        good = (self.home / "sbatch").read_text()
        for number, change in enumerate(("choice", "removal")):
            with self.subTest(change):
                self.study.value("one", number)
                self.decide("d", step("a", "one"))
                self.study.run("d.next")
                self.study.value("one", f"{number} again")
                self.script("sbatch", "echo 'sbatch: error: Socket timed out' >&2; exit 1")
                stopped = self.follow("d")["stopped"]
                pool, = self.study.status()["running"]
                self.assertIn(pool, stopped)
                (self.home / "sbatch").write_text(good)
                self.says("d")
                if change == "removal":
                    self.study.remove("a", cascade=True)
                report = self.follow("d")
                self.assertFalse(report["succeeded"])
                self.assertIn(f"praxic collect {pool} --confirm-ended", report["stopped"])
                self.study.collect(pool, confirm_ended=True)
                self.assertTrue(self.follow("d")["succeeded"])

    def test_a_full_disk_is_waited_for(self):
        self.chain()
        create, full = engine.create, [OSError(28, "No space left on device")] * 2

        def sometimes(*args, **options):
            if full:
                raise full.pop()
            return create(*args, **options)

        with mock.patch.object(engine, "create", sometimes):
            self.assertTrue(self.follow("first")["succeeded"])
        self.assertIn("No space left", " ".join(self.lines))
        self.study.value("one", 2)
        self.patience(0.1)
        with mock.patch.object(engine, "create", side_effect=OSError(28, "No space left on device")):
            with self.assertRaisesRegex(Error, "No space left.*Start praxic follow again"):
                self.follow("first")

    def test_a_crash_does_not_look_like_an_answer(self):
        self.chain()
        for problem, said in ((RuntimeError("a bug"), "Traceback"), (OSError(28, "No space left"), "Error: ")):
            with mock.patch.object(Follower, "run", side_effect=problem), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main(["--root", str(self.root), "follow", "first"]), 2)
            self.assertIn(said, err.getvalue())

    def test_an_sbatch_that_cannot_start_submitted_nothing(self):
        self.chain()
        (self.home / "sbatch").write_text("not a program")
        with mock.patch.dict("os.environ", PATH=f"{self.home}:/usr/bin:/bin"):
            with self.assertRaisesRegex(Error, "sbatch cannot be started"):
                self.follow("first")
        self.assertEqual(self.study.status()["pools"], {})

    def test_a_refusal_of_a_later_job_ends_it(self):
        good = (self.home / "sbatch").rename(self.home / "real")
        self.study.template("wide", "cp {x:path} {o}", outputs=["o"], resources={"cores": 2})
        self.study.use("wide", name="w", inputs={"x": "one"}, outputs={"o": "w.out"})
        self.copy("b", "one")
        for target in ("b", "w"):  # the first worker can do it, or only the refused one
            with self.subTest(target):
                (self.home / "used").unlink(missing_ok=True)
                before = self.jobs()
                self.script("sbatch", f"test ! -e {self.home}/used || {{ echo 'sbatch: error: No such partition' >&2; exit 1; }}\n"
                                      f"touch {self.home}/used; {good} \"$@\"")
                with self.assertRaisesRegex(Error, "No such partition.*Already submitted"):
                    self.follow(target, workers=[{"cores": 1}, {"cores": 2}])
                self.assertEqual(self.jobs(), before + 1)
                pool, = self.study.status()["pools"]
                self.finish(pool)

    def test_a_submit_limit_may_pass(self):
        self.chain()
        good = (self.home / "sbatch").rename(self.home / "real")
        self.script("sbatch", f"""echo x >> {self.home}/asked
if test $(wc -l < {self.home}/asked) -lt 4; then
  echo 'sbatch: error: QOSMaxSubmitJobPerUserLimit' >&2
  echo "sbatch: error: Batch job submission failed: Job violates accounting/QOS policy (job submit limit, user's size and/or time limits)" >&2
  exit 1
fi
{good} "$@\"""")
        report = self.follow("first")
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertIn("QOS policy", " ".join(self.lines))
        self.assertFalse(slurm._refused("sbatch: error: QOSMaxSubmitJobPerUserLimit", lambda lines: lines))  # alone it proves nothing
        self.assertEqual(self.study.status()["pools"], {})

    def limit(self, when):
        """Slurm refuses a job for its owner's limit if the shell condition ``when`` holds."""
        good = self.home / "real"
        if not good.exists():
            (self.home / "sbatch").rename(good)
        self.script("sbatch", f"""if {when}; then
  echo "sbatch: error: Batch job submission failed: Job violates accounting/QOS policy (job submit limit, user's size and/or time limits)" >&2
  exit 1
fi
{good} "$@\"""")

    def test_a_limit_that_our_own_job_fills_passes_when_it_ends(self):
        self.patience(0.3)
        self.slow()
        self.study.template("wide", "cp {x:path} {o}", outputs=["o"], resources={"memory": 5000})
        self.study.use("slow", name="s", inputs={"x": "one"}, outputs={"o": "s.out"})
        self.decide("d", step("w", "one", use="wide"))
        self.limit(f"sh {self.home}/squeue | grep -q RUNNING")
        refused = []

        def late(line):
            self.lines.append(line)
            if "QOS policy" in line:
                refused.append(threading.Timer(1, self.go))
                refused[-1].start()
                self.addCleanup(refused[-1].join)

        report = self.follow("s", "d", cores=2, _tell=late)
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual(self.jobs(), 2)
        self.assertLess(len(refused), 8)  # it does not ask at every look

    def test_a_limit_that_leaves_only_jobs_that_do_not_fit_ends_it(self):
        self.study.template("wide", "cp {x:path} {o}", outputs=["o"], resources={"cores": 2})
        self.study.use("wide", name="w", inputs={"x": "one"}, outputs={"o": "w.out"})
        self.copy("b", "one")
        self.limit(f"test -e {self.home}/$(ls {self.home}/*.pid 2>/dev/null | wc -l).pid")
        workers = [{"cores": 1}, {"cores": 2}]
        with self.assertRaisesRegex(Error, "QOS policy.*cannot run w"):
            self.follow("w", workers=workers)
        self.assertEqual((self.jobs(), self.study.status()["pools"]), (1, {}))
        self.assertNotIn("allocation 1", " ".join(self.lines))
        self.limit(f"test $(ls {self.home}/*.pid 2>/dev/null | wc -l) -gt 1")
        self.assertTrue(self.follow("b", workers=workers)["succeeded"])

    def test_every_pool_is_closed_even_if_one_cannot(self):
        self.chain()
        close, tried = Batches.close_pool, []

        def first_fails(batches, pool):
            tried.append(pool)
            if len(tried) == 1:
                raise Error("Cannot confirm closure")
            return close(batches, pool)

        with mock.patch.object(Follower, "_own", return_value=["p", "q"]), \
                mock.patch.object(Batches, "close_pool", first_fails):
            Follower(self.study, self.study._aim(["first"]), [{}], True, 1, self.lines.append, *machines.load("slurm"))._close()
        self.assertEqual(tried, ["p", "q"])

    def test_an_interval_has_to_be_a_time(self):
        self.chain()
        for every in (float("nan"), float("inf"), 0, -1, True, "1"):
            with self.subTest(every), self.assertRaisesRegex(Error, "every"):
                self.follow("first", every=every)
        self.assertEqual(self.jobs(), 0)

    def test_an_addition_that_stops_halfway_is_not_submitted_as_well(self):
        self.chain()
        admit, failed = Batches.admit, []

        def once(batches, pool, folder, number, **options):
            if not failed:
                failed.append(number)
                raise Error("Cannot confirm addition")
            return admit(batches, pool, folder, number, **options)

        with mock.patch.object(Batches, "admit", once):
            report = self.follow("first")
        self.assertTrue(report["succeeded"], self.lines)
        self.assertEqual((len(failed), self.jobs()), (1, 1))


class Pools(FollowCase):
    def test_a_pool_of_the_researcher_is_neither_closed_nor_filled(self):
        self.chain()
        mine = self.study.submit("first", idle_seconds=30)["pool"]
        report = self.follow("first")
        self.assertTrue(report["succeeded"], report)
        pools = self.study.status()["pools"]
        self.assertEqual((list(pools), pools[mine]["closed"]), ([mine], False))
        self.assertEqual(self.study.collect(mine)[mine].get("additions", {}), {})
        self.study.close_pool(mine)
        self.finish(mine)

    def test_a_restarted_follower_closes_the_pools_of_the_first(self):
        self.chain()
        with mock.patch.object(Follower, "_close"), mock.patch.object(Batches, "close_pool", side_effect=Killed):
            with self.assertRaises(Killed):
                self.follow("first")
        pool, = self.study.status()["pools"]
        self.assertFalse(self.study.status()["pools"][pool]["closed"])
        with mock.patch.object(Follower, "_close"):
            self.study.value("other", 1)
            self.copy("o", "other")
            self.assertTrue(self.follow("o")["succeeded"])  # another follower leaves it alone
        self.assertFalse(self.study.status()["pools"][pool]["closed"])
        report = self.follow("first")
        self.assertEqual((report["succeeded"], self.study.status()["pools"]), (True, {}))

    def test_work_under_way_wins_whatever_was_declared_first(self):
        s = self.study
        self.slow()
        for name in ("b", "a", "z"):
            s.use("slow", name=name, inputs={"x": "one"}, outputs={"o": f"{name}.out"})
        for by in ("researcher", "follower"):
            with self.subTest(by):
                s.value("one", by)
                (self.root / "go-slow").unlink(missing_ok=True)
                before = self.jobs()
                if by == "researcher":
                    s.submit("a")
                else:
                    other = self.start("follow", "a", "--every", "0.02", "--idle-seconds", "1")
                    self.wait_for(lambda before=before: self.jobs() > before)

                def tell(line):
                    self.lines.append(line)
                    self.go()

                self.lines.clear()
                report = self.follow("b", "z", _tell=tell)
                self.assertTrue(report["succeeded"], (report, self.lines))
                self.assertIn("b waits for a, which does the same work", self.lines)
                self.assertEqual(self.jobs(), before + 1)
                if by == "follower":
                    self.assertEqual(other.wait(10), 0)
                self.assertEqual({self.state(f"{n}.out") for n in "abz"}, {"current"})

    def test_a_pool_is_known_by_the_operation_as_well_as_its_output(self):
        self.chain()
        with mock.patch.object(Follower, "_close"), mock.patch.object(Batches, "close_pool", side_effect=Killed):
            with self.assertRaises(Killed):
                self.follow("first.next")
        self.assertTrue(self.follow("first")["succeeded"])
        self.assertEqual(self.study.status()["pools"], {})

    def test_two_outputs_of_one_step_are_different_targets(self):
        self.study.template("both", "cp {x:path} {o} {p}", outputs=["o", "p"])
        self.study.use("both", name="a", inputs={"x": "one"})
        keys = [Follower(self.study, self.study._aim(names), [{}], True, 1, None, *machines.load("slurm")).key
                for names in (["a.o"], ["a.p"], ["a"], ["a.p", "a.o"])]
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual(keys[2], keys[3])

    def test_a_shared_command_does_not_hide_work_that_differs(self):
        """b shares the command of a, which got another ``n``. So it has nothing for c, where ``n`` counts."""
        s = self.study
        self.slow()
        s.claim("same", "n does not matter")
        s.template("noted", ["sh", "-c", f"while ! test -e {self.root}/go-slow; do sleep 0.01; done; cat {{x:path}} > {{o}}"],
                   inputs={"n": None}, outputs=["o"])
        for name, n in (("a", 1), ("b", irrelevant(2, because="same", given={})), ("c", 2)):
            s.use("noted", name=name, inputs={"x": "one", "n": n}, outputs={"o": f"{name}.out"})
        s.submit("a", "b")
        report = self.follow("c", _tell=lambda line: (self.lines.append(line), self.go()))
        self.assertTrue(report["succeeded"])
        self.assertNotIn("waits for", " ".join(self.lines))

    def test_equal_work_under_another_name_waits_for_the_first(self):
        self.slow()
        self.decide("d", step("a", "one", use="slow"))

        def tell(line):
            self.lines.append(line)
            if line.startswith("Added a "):
                self.decide("e", step("b", "one", use="slow"), step("c", "b.out"))
            if line.startswith(("Added b", "b waits for a")):
                self.go()

        self.study.use("say", name="e", inputs={"x": self.study.value("e-steps", [])}, outputs={"next": "e.next"})
        report = self.follow("d", "e", cores=2, _tell=tell)
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual((self.state("b.out"), self.state("c.out")), ("current", "current"))
        self.assertIn("a", report["ran"])
        self.assertNotIn("b", report["ran"])
        self.assertIn("b.out", report["reused"])

    def test_results_of_another_gpu_partition_are_mentioned(self):
        self.study.template("measure", "cp {x:path} {o}", outputs=["o"], resources={"gpus": 1})
        self.study.use("measure", name="m", inputs={"x": "one"}, outputs={"o": "m.out"})
        with mock.patch.dict("os.environ", CUDA_VISIBLE_DEVICES="0"):
            self.assertTrue(self.study.run("m")["succeeded"])
            report = self.follow("m", partition="gpu")
        self.assertTrue(report["succeeded"])
        self.assertIn("Using GPU results from partition unknown on local for m.out", report["warnings"][0])
        self.assertIn("Using GPU results", " ".join(self.lines))


class Deaths(FollowCase):
    """The follower dies at one point, and the same call finishes the work once."""

    def die(self, owner, name, *, before, count=1):
        self.chain()
        real, calls = getattr(owner, name), []

        def deadly(*args, **options):
            calls.append(name)
            if len(calls) == count and before:
                raise Killed
            found = real(*args, **options)
            if len(calls) == count:
                raise Killed
            return found

        with mock.patch.object(owner, name, deadly), mock.patch.object(Follower, "_close"):
            with self.assertRaises(Killed):
                self.follow("first")
        report = self.follow("first")
        self.assertTrue(report["succeeded"], (report, self.lines))
        self.assertEqual(self.state("b.out"), "current")
        self.assertEqual(self.study.status()["pools"], {})
        ran = [name for path in (self.root / ".praxic/history").rglob("report.json")
               for part in [engine.json.loads(path.read_text())]
               for name in [*part["ran"], *(n for p in part.get("additions", {}).values() for n in p["ran"])]]
        self.assertCountEqual(ran, ["first", "a", "second", "b"])
        self.assertLessEqual(self.jobs(), 2)


def _death(owner, name, *, before, count=1):
    return lambda self: self.die(owner, name, before=before, count=count)


for label, death in {
    "before_the_pool_exists": _death(engine, "create", before=True),
    "with_an_unlisted_pool": _death(Batches, "register", before=True),
    "before_the_submission": _death(submission, "submit", before=True),
    "after_the_submission": _death(submission, "submit", before=False),
    "before_an_import": _death(Follower, "_collected", before=True, count=2),
    "after_an_import": _death(Follower, "_collected", before=False, count=2),
    "with_an_addition_on_its_way": _death(Batches, "admit", before=True),
    "after_an_addition": _death(Batches, "admit", before=False),
    "before_the_last_addition": _death(Batches, "add", before=True, count=2),
    "before_closing": _death(Batches, "close_pool", before=True),
    "after_closing": _death(Batches, "close_pool", before=False),
}.items():
    setattr(Deaths, f"test_{label}", death)

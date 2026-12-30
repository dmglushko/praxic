"""``praxic follow`` when Slurm, the study or the follower itself fails. Slurm is a stand-in."""

from unittest import mock

from praxic import Error, unattended
from praxic.unattended import Follower
from praxic.workflow import engine, slurm
from praxic.workflow.batches import Batches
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

    def slow(self, name="slow"):
        """A template that waits for the file ``name``."""
        self.study.template(name, ["sh", "-c", f"while ! test -e {self.root}/go-{name}; do sleep 0.01; done; "
                                   "cat {x:path} > {o}"], outputs=["o"])
        self.addCleanup(self.go, name)

    def go(self, name="slow"):
        (self.root / f"go-{name}").touch()

    def jobs(self):
        return len(list(self.home.glob("*.pid")))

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
        self.assertIn("Using GPU results from partition unknown for m.out", report["warnings"][0])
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
    "before_the_submission": _death(slurm, "submit", before=True),
    "after_the_submission": _death(slurm, "submit", before=False),
    "before_an_import": _death(Follower, "_collected", before=True, count=2),
    "after_an_import": _death(Follower, "_collected", before=False, count=2),
    "with_an_addition_on_its_way": _death(Batches, "admit", before=True),
    "after_an_addition": _death(Batches, "admit", before=False),
    "before_the_last_addition": _death(Batches, "add", before=True, count=2),
    "before_closing": _death(Batches, "close_pool", before=True),
    "after_closing": _death(Batches, "close_pool", before=False),
}.items():
    setattr(Deaths, f"test_{label}", death)

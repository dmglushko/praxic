"""Random histories of decisions: chosen, exchanged, dropped, withdrawn and restored, with equal work under several names.

Results are deleted, sometimes when their command does not work any more, and equal commands
allow different times. Pools are cancelled and collected before the follower looks.

After every change somebody asks for some results. Whatever happened before:

- No command that succeeded ever starts again, under any name, unless its result was
  deleted or its pool cancelled. One that failed starts at most once per call and time limit. The
  report names everything that started.
- Success means that everything asked for is up to date and can be read, with all steps that its
  decisions chose. Without names, only what was withdrawn may be left.
- A step is not blocked by an equal one that had less time.
- No step has two owners, and the call ends.

Every command appends its name to its input, so different work has different contents, and
the log of commands shows what really ran.
"""

import random
from collections import Counter
from unittest import mock

from praxic import Error
from praxic.unattended import Follower
from praxic.workflow import engine, slurm
from praxic.workflow.batches import Batches
from tests.unit.test_decisions import DecisionCase, step
from tests.workflow.unit.test_follow import FollowCase, Killed

STEPS = [f"s{i}" for i in range(5)]
DECISIONS = ["d", "e", "f"]


class History(DecisionCase):
    def begin(self, seed):
        self.roll, self.seed, self.history = random.Random(seed), seed, []
        self.log = self.root / "log"
        self.log.touch()
        s = self.study
        for name, after in (("copy", ""), ("twice", "cat {x:path} >> {o};"), ("bad", "exit 3")):
            s.template(name, ["sh", "-c", f"echo {name} $(cat {{x:path}}) >> {self.log}; "
                                          f"(cat {{x:path}}; echo; echo {name}) > {{o}}; {after}"], outputs=["o"])
        # The same command with too little time and with enough.
        for name, seconds in (("hasty", 1), ("patient", 30)):
            s.template(name, ["sh", "-c", f"echo slow $(cat {{x:path}}) >> {self.log}; sleep 1.2; "
                                          "(cat {x:path}; echo; echo slow) > {o}"], outputs=["o"], resources={"seconds": seconds})
        s.template("flaky", ["sh", "-c", f"echo flaky $(cat {{x:path}}) >> {self.log}; test ! -e {self.root}/broken && "
                                         "(cat {x:path}; echo; echo flaky) > {o}"], outputs=["o"])
        s.template("say", ["sh", "-c", f"echo say $(cat {{x:path}}) >> {self.log}; cp {{x:path}} {{next}}"],
                   outputs=["next"], chooses="next")
        s.value("two", 2)
        self.deleted = Counter()  # commands whose results were deleted
        self.killed = 0  # commands that a cancellation may have ended
        self.endless()
        for name in DECISIONS:
            self.decide(name, *self.some())
        s.use("copy", name="mine", inputs={"x": "one"}, outputs={"o": "mine.out"})

    def endless(self):
        """Planning in circles would hold the study lock for ever."""
        study, plans = type(self.study), []
        plan, new_work = study._plan, study._new_work

        def counted(*args, **options):
            plans.append(1)
            self.assertLess(len(plans), 60, f"seed {self.seed} plans without end: {self.history}")
            return plan(*args, **options)

        def fresh(*args, **options):
            plans.clear()
            return new_work(*args, **options)

        for name, change in (("_plan", counted), ("_new_work", fresh)):
            patch = mock.patch.object(study, name, change)
            patch.start()
            self.addCleanup(patch.stop)

    def started(self):
        return Counter(self.log.read_text().splitlines())

    def some(self):
        """What a decision chooses. Much of it is equal to other work, and some of it impossible."""
        roll, steps = self.roll, []
        for name in roll.sample(STEPS, roll.choice([0, 1, 1, 2, 3])):
            use = roll.choice(["copy", "copy", "copy", "twice", "bad", "flaky", "flaky", "flaky"])
            if roll.random() < 0.3:
                steps.append(step(name, x=roll.choice([1, 2, 3]), use=use))
            else:
                steps.append(step(name, roll.choice(["one", "one", "two", "mine.out", *(f"{n}.out" for n in STEPS)]), use=use))
        if len(steps) > 1 and roll.random() < 0.15:
            steps[:2] = [step(one["name"], "one", use=use) for one, use in zip(steps, roll.sample(["hasty", "patient"], 2))]
        if roll.random() < 0.2:
            inner = roll.choice(["g", "h"])
            self.study.value(f"{inner}-steps", self.some_flat())
            steps.append({"use": "say", "name": inner, "inputs": {"x": f"{inner}-steps"}, "outputs": {"next": f"{inner}.next"}})
        return steps

    def some_flat(self):
        return [step(name, "one") for name in self.roll.sample(STEPS, self.roll.choice([0, 1, 2]))]

    def change(self):
        s, roll = self.study, self.roll
        what = roll.choice(["choose", "choose", "choose", "swap", "drop", "withdraw", "restore", "restore", "source",
                            "remove", "delete", "delete", "build", "break"])
        names = s.names()
        try:
            if what == "choose":
                self.says(roll.choice(DECISIONS), *self.some())
            elif what == "swap":
                a, b = roll.sample(DECISIONS, 2)
                first, second = (s.show(f"{n}-steps")["contents"] for n in (a, b))
                s.value(f"{a}-steps", engine.json.loads(second))
                s.value(f"{b}-steps", engine.json.loads(first))
            elif what == "drop":
                self.says(roll.choice(DECISIONS))
            elif what == "withdraw":
                s.withdraw(roll.choice(names), "a doubt")
            elif what == "restore":
                for name in names:
                    s.restore(name)
            elif what == "source":
                s.value(roll.choice(["one", "two"]), roll.choice([1, 2, 3]))
            elif what == "remove":
                s.remove(roll.choice([n for n in STEPS if n in s.records.ops] or ["none"]), cascade=True)
            elif what == "delete":
                made = [n for n in names if s.producer(n)]
                weak = [n for n in made if s.producer(n)["does"].endswith("flaky") and s.run_of(n)]
                name = roll.choice(weak if weak and roll.random() < 0.7 else made)
                made = s.read(name).decode().split()
                s.drop(name)
                if name.endswith(".next"):
                    command = ["say", *made]
                else:  # ``twice`` puts its name between two copies of its input
                    half = len(made) // 2
                    twice = made == [*made[:half], "twice", *made[:half]]
                    command = ["twice", *made[:half]] if twice else [made[-1], *made[:-1]]
                self.deleted[" ".join(command)] += 1
                if roll.random() < 0.6:
                    (self.root / "broken").touch()
                    self.copy("mine2", name)
            elif what == "break":
                broken = self.root / "broken"
                broken.unlink() if broken.exists() else broken.touch()
            elif what == "build":
                self.copy("mine2", roll.choice([n for n in names if n.endswith(".out") and not n.startswith("mine")]))
        except (Error, IndexError) as exc:
            what = f"{what}, refused: {exc}"
        self.history.append(what)

    def ask(self, *targets):
        """What the researcher does after each change."""
        return self.study.run(*targets)

    def look(self):
        s = self.study
        some = self.roll.choice([n for n in STEPS if n in s.records.ops] or ["mine"])
        targets = self.roll.choice([(some, "d"), (some, "e"), (), (), ("d",), ("e", "f"), ("mine",), *([("mine2",), ("mine2", "d")] if "mine2" in s.records.ops else [("d",)])])
        before = self.started()
        report = self.ask(*targets)
        self.history.append((targets, report["ran"], report["succeeded"]))
        said = f"seed {self.seed}: {self.history}\n{report}"
        new, again = self.started() - before, 0
        for command, count in new.items():
            if command.startswith(("bad", "flaky", "slow")):
                again += max(0, count - (2 if command.startswith("slow") else 1))
            else:
                again += max(0, before[command] + count - max(before[command], 1 + self.deleted[command]))
        self.assertLessEqual(again, self.killed, said)
        known = len(report["ran"]) + len(report["failed"])
        self.assertTrue(known <= new.total() <= known + self.killed, said)
        self.killed -= again
        for name in report["blocked"]:
            op = s.records.ops[name]
            if op["does"].endswith("patient"):
                self.assertFalse(all(self.state(d) in s.FINE for d in op["inputs"].values()), said)
        fine = set(s.FINE)
        asked = [o for t in targets for o in s._results(t)]
        for name in asked:
            if s.is_decision(name) and "chose" in s.show(name):
                asked += [o for n in s.show(name)["chose"] for o in s._operation(n)["outputs"].values() if o not in asked]
        if not targets:
            asked = [n for op in s.operations() for n in op["outputs"].values() if self.state(n) != "no longer chosen"]
        good = all(self.state(n) in fine for n in asked)
        self.assertEqual(report["current"], good, said)
        if report["succeeded"] and targets:
            self.assertTrue(good, said)
            for name in asked:
                s.read(name)
        elif report["succeeded"]:
            self.assertLessEqual({self.state(n) for n in asked} - fine, {"withdrawn", "unsupported"}, said)
        self.consistent()
        return report

    def wander(self, seed, length):
        self.begin(seed)
        for _ in range(length):
            self.look()
            for _ in range(self.roll.choice([1, 1, 2])):
                self.change()
        # Whatever happened, a sensible choice puts everything right.
        (self.root / "broken").unlink(missing_ok=True)
        for name in self.study.names():
            self.study.restore(name)
        for name in DECISIONS:
            self.says(name)
        self.ask()
        self.says("d", step("s0", "one"), step("s1", "s0.out"))
        self.says("e", step("s2", "one", use="twice"))
        report = self.ask("d", "e")
        self.assertTrue(report["succeeded"], f"seed {seed}: {self.history}\n{report}")


class Local(History):
    pass


class Unattended(History, FollowCase):
    """The same with ``follow``, which sometimes dies at a random moment and is started again.

    Sometimes somebody cancels and collects its pool before it looks.
    """

    deaths = [(engine, "create"), (Batches, "register"), (slurm, "submit"), (Follower, "_collected"), (Batches, "admit"),
              (Batches, "add"), (Batches, "close_pool"), (Follower, "_result")]

    cancelled = 0

    def cancel(self, line):
        if not line.startswith("Submitted"):
            return
        self.assertEqual(self.cancelled, 0, f"seed {self.seed}: {self.history} went on after a cancellation")
        pool = line.partition("pool ")[2].partition(",")[0]
        self.working(pool)
        self.study.cancel(pool)
        self.cancelled = 1
        self.finish(pool)
        self.history.append("cancelled")

    def ask(self, *targets):
        reports = []
        while self.roll.random() < 0.4:
            owner, name = self.roll.choice(self.deaths)
            real, before, left = getattr(owner, name), self.roll.random() < 0.5, [self.roll.choice([1, 1, 2, 3])]

            def deadly(*args, _real=real, _before=before, _left=left, **options):
                _left[0] -= 1
                if not _left[0] and _before:
                    raise Killed
                found = _real(*args, **options)
                if not _left[0]:
                    raise Killed
                return found

            with mock.patch.object(owner, name, deadly), mock.patch.object(Follower, "_close"):
                try:
                    reports.append(self.follow(*targets))
                except Killed:
                    self.history.append(f"killed in {name}")
        while (final := self.follow(*targets, _tell=self.cancel if self.roll.random() < 0.3 else None)).get("stopped"):
            self.assertIn("was cancelled", final["stopped"])
            self.cancelled = 0
        self.assertEqual(self.cancelled, 0, self.history)
        self.assertEqual(self.study.status()["pools"], {}, self.history)
        # What a killed one started is in the reports of its pools.
        ran, failed, cut = [], {}, 0
        for path in (self.root / ".praxic/history").rglob("report.json"):
            if path.parent.name not in self.__dict__.setdefault("seen", set()):
                self.seen.add(path.parent.name)
                report = engine.json.loads(path.read_text())
                for part in (report, *report.get("additions", {}).values()):
                    ran += part["ran"]
                    cut += len(part.get("interrupted", ()))
                    failed |= {f"{path.parent.name}/{part.get('directory')}/{n}": f for n, f in part["failed"].items()}
        self.killed += cut
        return {**final, "ran": ran, "failed": failed}


# Those above 100 failed before: equal steps with unequal limits, deleted bytes that could not be made again.
for kind, seeds, length in ((Local, (0, 1, 207, 221), 10), (Unattended, (0, 1, 236, 243), 5)):
    for seed in seeds:
        setattr(kind, f"test_history_{seed}", lambda self, seed=seed, length=length: self.wander(seed, length))
del kind  # or it would be loaded as one more test case

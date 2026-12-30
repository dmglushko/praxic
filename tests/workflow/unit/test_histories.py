"""Random histories of decisions: chosen, exchanged, dropped, withdrawn and restored, with equal work under several names.

After every change somebody asks for some results. Whatever happened before:

- No command that succeeded ever starts again, under any name, unless its result was
  deleted. One that failed starts at most once per call. The report names everything that started.
- Success means that everything asked for is up to date, with all steps that its decisions chose.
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
        s.template("say", ["sh", "-c", f"echo say $(cat {{x:path}}) >> {self.log}; cp {{x:path}} {{next}}"],
                   outputs=["next"], chooses="next")
        s.value("two", 2)
        self.deleted = Counter()  # commands whose results were deleted
        for name in DECISIONS:
            self.decide(name, *self.some())
        s.use("copy", name="mine", inputs={"x": "one"}, outputs={"o": "mine.out"})

    def started(self):
        return Counter(self.log.read_text().splitlines())

    def some(self):
        """What a decision chooses. Much of it is equal to other work, and some of it impossible."""
        roll, steps = self.roll, []
        for name in roll.sample(STEPS, roll.choice([0, 1, 1, 2, 3])):
            use = roll.choice(["copy", "copy", "copy", "twice", "bad"])
            if roll.random() < 0.3:
                steps.append(step(name, x=roll.choice([1, 2, 3]), use=use))
            else:
                steps.append(step(name, roll.choice(["one", "one", "two", "mine.out", *(f"{n}.out" for n in STEPS)]), use=use))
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
                            "remove", "delete", "build"])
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
                name = roll.choice([n for n in names if s.producer(n)])
                made = s.read(name).decode().split()
                s.drop(name)
                if name.endswith(".next"):
                    command = ["say", *made]
                else:  # ``twice`` puts its name between two copies of its input
                    half = len(made) // 2
                    twice = made == [*made[:half], "twice", *made[:half]]
                    command = ["twice", *made[:half]] if twice else [made[-1], *made[:-1]]
                self.deleted[" ".join(command)] += 1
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
        targets = self.roll.choice([(), (), ("d",), ("e", "f"), ("mine",), ("mine2",) if "mine2" in s.records.ops else ("d",)])
        before = self.started()
        report = self.ask(*targets)
        self.history.append((targets, report["ran"], report["succeeded"]))
        said = f"seed {self.seed}: {self.history}\n{report}"
        new = self.started() - before
        for command, count in new.items():
            if command.startswith("bad"):
                self.assertLessEqual(count, 1, said)
            else:
                self.assertLessEqual(before[command] + count, 1 + self.deleted[command], f"{command}\n{said}")
        self.assertEqual(new.total(), len(report["ran"]) + len(report["failed"]), said)
        fine = set(s.FINE)
        asked = [o for t in targets for o in s._results(t)]
        for name in asked:
            if s.is_decision(name) and "chose" in s.show(name):
                asked += [o for n in s.show(name)["chose"] for o in s._operation(n)["outputs"].values() if o not in asked]
        if not targets:
            asked = [n for op in s.operations() for n in op["outputs"].values() if self.state(n) != "no longer chosen"]
        good = all(self.state(n) in fine for n in asked)
        self.assertEqual(report["current"], good, said)
        self.assertLessEqual(report["succeeded"], good, said)
        self.consistent()
        return report

    def wander(self, seed, length):
        self.begin(seed)
        for _ in range(length):
            self.look()
            for _ in range(self.roll.choice([1, 1, 2])):
                self.change()
        # Whatever happened, a sensible choice puts everything right.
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
    """The same with ``follow``, which sometimes dies at a random moment and is started again."""

    deaths = [(engine, "create"), (Batches, "register"), (slurm, "submit"), (Follower, "_collected"), (Batches, "admit"),
              (Batches, "add"), (Batches, "close_pool"), (Follower, "_result")]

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
        final = self.follow(*targets)
        self.assertEqual(self.study.status()["pools"], {}, self.history)
        # What a killed one started is in the reports of its pools.
        ran, failed = [], {}
        for path in (self.root / ".praxic/history").rglob("report.json"):
            if path.parent.name not in self.__dict__.setdefault("seen", set()):
                self.seen.add(path.parent.name)
                report = engine.json.loads(path.read_text())
                for part in (report, *report.get("additions", {}).values()):
                    ran += part["ran"]
                    failed |= {f"{path.parent.name}/{part.get('directory')}/{n}": f for n, f in part["failed"].items()}
        return {**final, "ran": ran, "failed": failed}


for seed in range(4):
    setattr(Local, f"test_history_{seed}", lambda self, seed=seed: self.wander(seed, 10))
    setattr(Unattended, f"test_history_{seed}", lambda self, seed=seed: self.wander(seed, 5))

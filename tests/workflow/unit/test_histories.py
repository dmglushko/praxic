"""Random histories of decisions: chosen, exchanged, dropped, withdrawn and restored, with equal work under several names.

Results are deleted, also several in a row, sometimes when their command does not work any more. Equal
commands allow different times or differ in an input that a claim calls irrelevant. Pools are cancelled and
collected before the follower looks, its own and those of a researcher whose work it waits for.

After every change somebody asks for some results. Whatever happened before:

- No command that succeeded ever starts again, under any name, unless its result was
  deleted or its pool cancelled. One that failed starts at most once per call and time limit. The
  report names everything that started.
- Success means that nothing asked for or chosen is missing or failed: everything named is up to date and can
  be read, with all steps that its decisions chose. Without names, only what was withdrawn may be left.
- A step is not blocked by an equal one that had less time or got another input.
- Another process gives the same answer, and it names the failure that blocks a row of deleted results.
- Cancelling a pool ends the follower exactly if it still needs unfinished work of it.
- No step has two owners, and the call ends.

Every command appends its name to its input, so different work has different contents, and
the log of commands shows what really ran.
"""

import random
from collections import Counter
from unittest import mock

from praxic import Error, irrelevant, open_study
from praxic.unattended import Follower
from praxic.workflow import engine, submission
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
        # Fails with one tag, although a claim may say that the tag does not matter.
        s.template("tagged", ["sh", "-c", f"echo tagged {{tag:value}} $(cat {{x:path}}) >> {self.log}; test {{tag:value}} = 2 && "
                                          "(cat {x:path}; echo; echo tagged) > {o}"], outputs=["o"])
        s.claim("ignore", "The tag does not matter")
        s.template("gate", ["sh", "-c", f"echo gate $(cat {{x:path}}) >> {self.log}; while test -e {self.root}/shut; do sleep 0.01; "
                                        "done; (cat {x:path}; echo; echo gate) > {o}"], inputs={"tag": None}, outputs=["o"])
        s.value("two", 2)
        self.deleted = Counter()  # commands whose results were deleted
        self.exempt = set()  # steps with an input that a claim calls irrelevant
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
                            "remove", "delete", "delete", "build", "break", "row", "row", "exempt", "exempt"])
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
                self.delete(name)
                if roll.random() < 0.6:
                    (self.root / "broken").touch()
                    self.copy("mine2", name)
            elif what == "break":
                broken = self.root / "broken"
                broken.unlink() if broken.exists() else broken.touch()
            elif what == "row":  # several results in a row are gone, and something new needs the last one
                (self.root / "broken").unlink(missing_ok=True)
                s.value("start", roll.randrange(100, 10**6))
                s.use("flaky", name="r0", inputs={"x": "start"}, outputs={"o": "r0.out"})
                self.copy("r1", "r0.out")
                self.copy("r2", "r1.out")
                self.prepare("r2")
                for name in ("r2.out", "r1.out", "r0.out")[roll.choice([0, 1]):]:
                    self.delete(name)
                (self.root / "broken").touch()
                if roll.random() < 0.5:  # The failure is older than the step that needs it, and nothing else fails.
                    self.prepare("r0")
                    for name in DECISIONS:
                        self.says(name)
                    for name in {"t0", "t1", "t2"} & s.records.ops.keys():
                        self.copy(name, "one")
                self.copy("mine2", "r2.out")
            elif what == "exempt":
                x = roll.choice(["one", "two"])
                for name, tag, free in roll.choice([[("t0", 1, 0), ("t1", 2, 1), ("t2", 2, 0)], [
                        (name, roll.choice([1, 2]), roll.random() < 0.5) for name in ("t0", "t1", "t2")]]):
                    self.exempt.discard(name)
                    if free:
                        self.exempt.add(name)
                        tag = irrelevant(tag, because="ignore", given={})
                    s.use("tagged", name=name, inputs={"x": x, "tag": tag}, outputs={"o": f"{name}.out"})
            elif what == "build":
                self.copy("mine2", roll.choice([
                    n for n in names if n.endswith(".out") and not n.startswith(("mine", "theirs", "twin"))]))
        except (Error, IndexError) as exc:
            what = f"{what}, refused: {exc}"
        self.history.append(what)

    def delete(self, name):
        made = self.study.read(name).decode().split()
        self.study.drop(name)
        if name.endswith(".next"):
            command = ["say", *made]
        else:  # ``twice`` puts its name between two copies of its input
            half = len(made) // 2
            twice = made == [*made[:half], "twice", *made[:half]]
            command = ["twice", *made[:half]] if twice else [made[-1], *made[:-1]]
            command[:1] = ["tagged", "2"] if command[0] == "tagged" else command[:1]
        self.deleted[" ".join(command)] += 1

    def prepare(self, *targets):
        self.study.run(*targets)

    def ask(self, *targets):
        """What the researcher does after each change."""
        return self.study.run(*targets)

    def look(self):
        s = self.study
        some = self.roll.choice([n for n in STEPS if n in s.records.ops] or ["mine"])
        targets = self.roll.choice([(some, "d"), (some, "e"), (), (), ("d",), ("e", "f"), ("mine",), *([("mine2",), ("mine2", "d")] if "mine2" in s.records.ops else [("d",)]),
                                    *([("t0",), ("t1",), ("t2",)] if "t0" in s.records.ops else [])])
        if self.history and self.history[-1] in ("row", "exempt") and self.roll.random() < 0.7:
            targets = self.roll.choice([(), ("mine2",)] if self.history[-1] == "row" else [("t0", "t1"), ("t0", "t1"), ()])
        before = self.started()
        report = self.ask(*targets)
        self.history.append((targets, report["ran"], report["succeeded"]))
        said = f"seed {self.seed}: {self.history}\n{report}"
        new, again = self.started() - before, 0
        for command, count in new.items():
            if command.startswith(("bad", "flaky", "slow", "tagged 1")):
                again += max(0, count - (2 if command.startswith("slow") else 1))
            else:
                again += max(0, before[command] + count - max(before[command], 1 + self.deleted[command]))
        self.assertLessEqual(again, self.killed, said)
        known = len(report["ran"]) + len(report["failed"])
        self.assertTrue(known <= new.total() <= known + self.killed, said)
        self.killed -= again
        for name in report["blocked"]:
            op = s.records.ops[name]
            own = op["does"].endswith("tagged") and s.read(op["inputs"]["tag"]) == b"2" and name not in self.exempt
            if own or op["does"].endswith("patient"):
                self.assertFalse(all(self.state(d) in s.FINE for d in op["inputs"].values()), said)
        fine = set(s.FINE)
        asked = [o for t in targets for o in s._results(t)]
        for name in asked:
            if s.is_decision(name) and "chose" in s.show(name):
                asked += [o for n in s.show(name)["chose"] for o in s._operation(n)["outputs"].values() if o not in asked]
        if not targets:
            used = {n for op in s.operations() for n in op["inputs"].values()} | {
                rule["claim"] for rule in s.records.rules.values()}
            asked = [n for n in s.names() if (s.producer(n) or n not in used) and self.state(n) != "no longer chosen"]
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
    def wander(self, seed, length):
        super().wander(seed, length)
        # A part can continue a decision when the step it chose is removed.
        s = self.study
        decision, result = self.roll.choice([("d.next", "s1.out"), ("e.next", "s2.out")])
        s.extract("part", [result])
        with open_study(self.root / "other", create=True) as other:
            other.import_study(self.root / "part", "part")
            self.assertEqual(other.read("part/" + result), s.read(result))
            other.remove("part/" + result, cascade=True)
            self.assertTrue(other.run("part/" + decision)["succeeded"])
            self.assertEqual(other.read("part/" + result), s.read(result))
            self.assertNotIn(result, other.names())


class Unattended(History, FollowCase):
    """The same with ``follow``, which sometimes dies at a random moment and is started again.

    Sometimes somebody cancels and collects its pool before it looks, or the one it waits for.
    """

    deaths = [(engine, "create"), (Batches, "register"), (submission, "submit"), (Follower, "_collected"), (Batches, "admit"),
              (Batches, "add"), (Batches, "close_pool"), (Follower, "_result")]

    cancelled = 0

    def wander(self, seed, length):
        super().wander(seed, length)
        # Work already waits for the rule's input in a second pool. Release it before
        # or during the follower's first look. Neither operation should start twice.
        s = self.study
        shut = self.root / "shut"
        shut.touch()
        self.addCleanup(shut.unlink, missing_ok=True)
        s.value("more", [step("last", x=self.roll.randrange(10, 100))])
        s.template("wait", ["sh", "-c", f"echo prepare >> {self.log}; while test -e {shut}; do sleep 0.01; done; "
                                       "cp {x:path} {o}"], outputs=["o"])
        s.use("wait", name="prepare", inputs={"x": "more"}, outputs={"o": "rule"})
        s.use("say", name="choose", inputs={"x": "rule"}, outputs={"next": "choice"})
        supplier = s.submit("rule")["pool"]
        self.assertEqual(s.submit("choice")["awaits"], {"prepare": supplier})
        if self.roll.choice([True, False]):
            shut.unlink()
        launch = Follower._launch

        def release(follower):
            launch(follower)
            shut.unlink(missing_ok=True)

        with mock.patch.object(Follower, "_launch", release):
            report = self.follow("choice")
        self.assertTrue(report["succeeded"], report)
        self.assertEqual(self.state("last.out"), "current")
        self.assertEqual(self.started()["prepare"], 1)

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

    def prepare(self, *targets):
        super().prepare(*targets)
        list(self.reports())

    def reports(self):
        """The final reports since the last time, also of pools that a killed follower started."""
        for path in (self.root / ".praxic/history").rglob("report.json"):
            if path.parent.name not in self.__dict__.setdefault("seen", set()):
                self.seen.add(path.parent.name)
                yield path.parent.name, engine.json.loads(path.read_text())

    def wait_for_another(self, *targets):
        """A pool of the researcher works on the same as ``twin``. It is cancelled after the first look."""
        s, shut, looks, look = self.study, self.root / "shut", [], Follower._launch
        shut.touch()
        for name in ("turn", "theirs.out", "twin.out", "one"):
            if name in s.names():
                s.restore(name)
        s.value("turn", self.roll.randrange(100, 10**6))
        what = self.roll.choice(["work", "done", "changed", "share"])

        def gate(name, tag):
            s.use("gate", name=name, inputs={"x": "turn", "tag": tag}, outputs={"o": f"{name}.out"})

        gate("theirs", 1)
        if what == "share":
            s.restore("ignore")
            gate("twin", irrelevant(2, because="ignore", given={}))
            targets = ("theirs", *targets)
        else:
            gate("twin", 1)
        pool = s.submit("theirs", idle_seconds=30)["pool"]
        collected = self.roll.random() < 0.5
        self.working(pool)
        self.wait_for(lambda: self.started()[f"gate {s.read('turn').decode()}"])

        def then(follower):
            look(follower)
            looks.append(1)
            if len(looks) > 1:
                return
            try:
                intervene()
            except (Error, OSError) as exc:  # follow would catch these and skip the remaining edits
                self.fail(f"seed {self.seed}, {what}: {exc}")

        def intervene():
            if what == "done":
                shut.unlink()
                self.wait_for(lambda: s.collect(pool)[pool]["ran"])
            s.cancel(pool)
            if what in ("work", "share") or collected:
                self.finish(pool)
            if what == "changed":
                self.copy("twin", "one")
            if what == "share":
                gate("theirs", 2)  # Only the strict command would run. Its result also serves twin.
            shut.unlink(missing_ok=True)

        with mock.patch.object(Follower, "_launch", then):
            report = self.follow("twin", *targets)
        self.history.append(f"cancelled {what} it waited for")
        self.assertEqual("stopped" in report, what == "work", f"seed {self.seed}: {self.history}\n{report}")
        self.assertEqual(self.state("twin.out") == "current", what != "work", f"seed {self.seed}: {self.history}\n{report}")
        for left in s.status()["pools"]:
            self.finish(left)  # it goes on with other work after such an end, and may be for nobody's targets now

    def test_cancel_before_sharing(self):
        self.begin(12)
        self.wait_for_another()
        self.assertIn("cancelled share it waited for", self.history)

    def ask(self, *targets):
        if self.roll.random() < 0.3:
            self.wait_for_another(*targets)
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
        if "r2" in final["blocked"]:
            self.assertIn("r0", {*final["failed"], *final["unfinished"]}, f"seed {self.seed}: {self.history}\n{final}")
        if self.roll.random() < 0.3:  # it knows of failures only from the study now
            second = self.follow(*targets)
            for key in ("succeeded", "current", "failed", "problems"):
                self.assertEqual(second[key], final[key], f"seed {self.seed}: {self.history}\n{final}\n{second}")
        self.assertEqual(self.study.status()["pools"], {}, self.history)
        ran, failed, cut = [], {}, 0
        for pool, report in self.reports():
            for part in (report, *report.get("additions", {}).values()):
                ran += part["ran"]
                cut += len(part.get("interrupted", ()))
                failed |= {f"{pool}/{part.get('directory')}/{n}": f for n, f in part["failed"].items()}
        self.killed += cut
        return {**final, "ran": ran, "failed": failed}


class Sharing(FollowCase):
    """Short histories with one command, so the model knows exactly which attempts and causes to expect."""

    def claims(self, seed):
        s, roll = self.study, random.Random(seed)
        s.claim("unused", "The input does not matter")
        s.ignore("x", because="unused", given={}, template="copy")
        s.withdraw("unused", "mistake")
        for action in ["empty", *roll.sample(["use", "override", "remove"], 3)]:
            if action != "empty":
                self.copy("a", "one")
                s.inherit("x", operation="a")
                if action == "override":
                    s.depend("x", operation="a")
                if action == "remove":
                    s.remove("a", cascade=True)
            for ask in (s.run, self.follow):
                with self.subTest(seed=seed, action=action, ask=ask.__name__):
                    report = ask()
                    self.assertTrue(report["succeeded"])
                    used = action == "use"
                    self.assertEqual((report["current"], list(report["problems"])), (used, [] if used else ["unused"]))

    def reassigned(self, seed):
        """Keep failed inputs in play under other names as the rule changes its mind."""
        s, roll, log = self.study, random.Random(seed), self.root / "calls"
        for limit in (10, 20):
            s.template(f"job{limit}", ["sh", "-c", f"echo {{x:value}} >> {log}; test {{x:value}} = 9 && echo ok > {{o}}"],
                       outputs=["o"], resources={"seconds": limit})
        first, second = roll.sample([1, 2], 2)
        limit = roll.choice([10, 20])
        action = roll.choice(["remove", "change", "swap", "replace"])
        expected = [str(first)]
        if action in ("swap", "replace"):
            def choose(a, b):
                steps = [step(name, x=x, use=f"job{limit}") for name, x in (("a", a), ("b", b))]
                self.decide("d", *steps)

            choose(first, second if action == "swap" else first)
            self.follow("d")
            if action == "swap":
                choose(second, first)
                expected.append(str(second))
            else:
                choose(9, first)
                expected.append("9")
        else:
            def use(name, x, seconds):
                s.use(f"job{seconds}", name=name, inputs={"x": x}, outputs={"o": f"{name}.out"})

            use("a", first, limit)
            use("b", first, roll.choice([10, 20]))
            self.follow()
            if action == "remove":
                s.remove("a", cascade=True)
            else:
                use("a", 9, limit)
                expected.append("9")
        for targets in ((), ("b",), ()):
            report = self.follow(*targets)
            self.assertFalse(report["succeeded"], report)
            self.assertTrue(report["failed"], report)
            self.assertCountEqual(log.read_text().split(), expected, (seed, action, report))

    def attempts(self, seed, restore):
        s, roll, log = self.study, random.Random(seed), self.root / "calls"
        limits = roll.sample([10, 20, 30], 2)
        for limit in limits:
            s.template(f"job{limit}", ["sh", "-c", f"echo {{x:value}} >> {log}; test {{x:value}} = 2 && "
                       f"test ! -e {self.root}/broken && echo good > {{o}}"], outputs=["o"], resources={"seconds": limit})

        def use(name, x, limit):
            s.use(f"job{limit}", name=name, inputs={"x": x}, outputs={"o": f"{name}.out"})

        if restore:
            for name in ("a", "b"):
                use(name, 2, limits[0])
            self.assertTrue(s.run()["succeeded"])
            s.drop("a.out", "b.out")
            self.write("broken", "")
            cause, other = roll.sample(["a", "b"], 2)
            self.follow(cause)
            self.copy("consumer", f"{other}.out")
            probes = [(), (other,), ("consumer",)]
            expected = ["2", "2"]
        else:
            s.claim("ignore", "x does not matter")
            both_ignore = roll.choice([False, True])
            use("a", irrelevant(1, because="ignore", given={}) if both_ignore else 1, limits[0])
            use("b", irrelevant(2, because="ignore", given={}), limits[1])
            self.follow()
            use("strict", 2, roll.choice(limits))
            use("other", 1, limits[1])
            cause, other = "a", "other"
            probes = [(), ("b", "strict", other), (other,)]
            expected = ["1", "2"]
        for targets in roll.sample(probes, len(probes)):
            with self.subTest(seed=seed, targets=targets):
                report = self.follow(*targets)
                self.assertFalse(report["succeeded"], report)
                self.assertEqual(list(report["failed"]), [cause], report)
                self.assertIn(other, report["blocked"], report)
        self.assertEqual(log.read_text().split(), expected)
        if not restore and both_ignore:
            self.assertTrue(self.follow("a")["succeeded"])
            self.assertNotIn("failures", s.check("a"))


for seed in (0, 1, 3, 6, 8, 12):
    setattr(Sharing, f"test_reassigned_{seed}", lambda self, seed=seed: self.reassigned(seed))


# Both limit orders, and a case where even the step that ran later takes another result.
for seed in (0, 5, 19):
    setattr(Sharing, f"test_limits_{seed}", lambda self, seed=seed: self.attempts(seed, False))
for seed in (0, 5):
    setattr(Sharing, f"test_restore_{seed}", lambda self, seed=seed: self.attempts(seed, True))
    setattr(Sharing, f"test_claims_{seed}", lambda self, seed=seed: self.claims(seed))


# Local 26 and 44 failed when equal steps had unequal limits. Each of the unattended ones found another fault: a cancelled
# pool with equal work, also one that was done with it, a failure without its cause, a command that was
# blamed for the inputs of another, and a success although a result could not be made again.
for kind, seeds, length in ((Local, (0, 1, 26, 44), 10), (Unattended, (2, 4, 6, 34, 40), 5)):
    for seed in seeds:
        setattr(kind, f"test_history_{seed}", lambda self, seed=seed, length=length: self.wander(seed, length))
del kind  # or it would be loaded as one more test case

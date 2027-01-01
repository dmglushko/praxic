"""Let simulated machines do random things to one study, and check that it survives.

    python3 -m tests.random_machines [--seconds 60] [--seed 1] [--machines 5] [--only add,drop]

Run this after a change to how studies are saved. It is too slow and too random for
the normal tests, and it cannot replace a run on real nodes, see two_nodes.py.

First, several machines at once upgrade many small studies from an older format, each with its first change.
Then one machine drops results again and again, while others take over although it still runs.
Then one presses Ctrl-C before a random line of Praxic while it runs or submits something, and goes on.

Then each machine is a process of its own that saves values, changes two values together,
judges and confirms a claim that others reword, runs commands, adds work to a pool, collects,
drops results and cleans up, as fast as it can. Now and then one hesitates where that is most
dangerous: right before or after its change gets its number, or while it moves or deletes files. Meanwhile we
kill machines, freeze and wake them, damage full copies, and take over claims, also from machines
that are only frozen, which a person should never do. Full copies are saved and deleted all the time.
Every few seconds we open a pool with a worker, and close it again.

What must hold in the end:

- Every value that a machine called saved is there, and every result that it called added to a pool.
- The two values are equal. They counted every saved change once, and none twice.
- Nobody's name is under words or evidence that they could not see when they judged.
- Nobody failed, or was refused for a reason that nothing here can cause, such as a damaged file.
- All changes are there and follow each other, and without full copies the study is the same.
- Only bytes of dropped results are missing, none of a refused drop, and no copy is damaged.
- The study can still be changed, cleaned and run.
"""

import argparse
import json
import os
import random
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import contextmanager, suppress
from pathlib import Path
from unittest import mock

import praxic
from praxic.workflow import engine
from tests.helpers import downgrade
from tests.machines import (
    SOURCE,
    Elsewhere,
    finish_decision,
    install_adapter,
    interrupted,
    on,
    waiting_decision,
)
from tests.workflow.helpers import SBATCH, SCANCEL, SRUN

JUDGE = """
import json, random, shutil
from pathlib import Path
from praxic.graph import records
from praxic.store import digest

chance = random.Random(me)

def say(*words):
    print(*words, flush=True)

def judge(study, name, *, confirm=False, text=None):
    # Look, think for a moment, and judge that. If it changed meanwhile, this must be refused.
    who = f"judge-{name}."
    with study.records.looking():
        saw = {"words": text or study.read("c").decode(), "seen": study.read("seen").decode()}
        why = study.read("c.reasoning").decode() if confirm else f"{who} saw {saw['seen']}"
        time.sleep(0.03 * chance.random())
        if confirm:
            study.confirm("c", who=who)
        else:
            study.judge("c", text, reasoning=why, evidence=["seen"], who=who)
    row = study.records.db.execute("SELECT inputs, outputs FROM operation WHERE instr(happened, ?)", (who,)).fetchone()
    if row:
        got = {**json.loads(row["inputs"]), **json.loads(row["outputs"])}
        wrong = [k for k, v in (("seen", saw["seen"]), ("claim", saw["words"]), ("reasoning", why)) if got[k] != digest(v)]
        say("judged" if not wrong else "misjudged", name, "confirming" if confirm else "judging", *wrong)
"""
UPGRADE = JUDGE + """
link = os.link

def hesitate(source, target, **options):
    link(source, target, **options)
    time.sleep(0.05 * chance.random())

os.link = hesitate
for number in range(ROUNDS):
    study = praxic.open_study(f"{study.root.parent}/{number}")
    pause()
    try:
        if chance.random() < 0.3:
            judge(study, f"{me}-{number}")
        while True:
            try:
                with study.edit():
                    left = int(study.read("left")) + 1
                    study.value("left", left)
                    study.value("seen", left)
                break
            except praxic.Error as exc:
                say("refused", "pair", str(exc).replace("\\n", " "))
        say("pair", number, left)
    except praxic.Error as exc:
        say("refused", "judge", str(exc).replace("\\n", " "))
    study.close()
    pause()
"""
SLOWLY = """
def slowly(place, name, folders, often, longest=1):
    act = getattr(place, name)
    def hesitate(*paths, **options):
        risky = any(f"/{folder}/" in f"{path}/" for folder in folders for path in paths)
        time.sleep((risky and chance.random() < often) * chance.random() * longest)
        return act(*paths, **options)
    setattr(place, name, hesitate)
"""
DROP = JUDGE + SLOWLY + """
slowly(os, "replace", ["aside"], 0.8, 0.03)
slowly(shutil, "rmtree", ["aside"], 0.8, 0.06)
slowly(Path, "rmdir", ["aside"], 0.8, 0.06)
for number in range(ROUNDS):
    pause()
    try:
        if me == "u0":
            study.drop(*[f"out-{n}" for n in range(4)])
            say("dropped", number)
        else:
            end = time.monotonic() + 0.3
            while time.monotonic() < end and not (claim := study.batches.state.claim()):
                study.records.refresh()
            time.sleep(0.05 * chance.random())
            study.take_over(claim["id"])
            say("took", number)
            study.clean()
    except (praxic.Error, TypeError) as exc:
        say("refused", number, str(exc).replace("\\n", " "))
    pause()
"""
MACHINE = JUDGE + SLOWLY + """
from praxic.workflow import engine

records.COPY_AFTER, records.CLAIM_WAIT = 3, 0.3
link, create, count = os.link, engine.create, 0

def hesitate(source, target, **options):
    slow = str(target).rpartition("/")[2].isdigit() and chance.random() < 0.05
    time.sleep(0.3 * slow * chance.random())
    link(source, target, **options)
    time.sleep(0.3 * slow * chance.random())

def then_hesitate(*args, **options):
    folder = create(*args, **options)
    time.sleep(bool(options.get("addition") and chance.random() < 0.5) * chance.random())
    return folder

os.link, engine.create = hesitate, then_hesitate
slowly(os, "replace", ["aside"], 0.3)
slowly(shutil, "rmtree", ["aside"], 0.5)
slowly(Path, "rename", ["additions"], 0.7)

def patiently(delete, *names):
    # Wait for a moment in which nobody runs anything.
    for _ in range(100):
        if not study.batches.active():
            break
        time.sleep(0.01)
    return delete(*names)

while True:
    count += 1
    pools = [pool for pool, record in study.batches.state.active().items() if not record.owner]
    whats = (["value", "pair", "same"] * 2 + ["run", "collect", "claim", "seen", "judge", "confirm", "tag"]
             + (["add"] * 4 if pools else ["clean", "drop"] * 2))
    what = chance.choice([what for what in whats if not ONLY or what in ONLY] or ["collect"])
    name = f"{me}-{count}"
    try:
        if what == "value":
            study.value(name, count)
            say("saved", name, count)
        elif what == "tag":
            study.tag(f"by-{me}", "seen")
            say("tagged", me)
        elif what == "same":  # Copies that somebody else may be deleting now are needed again.
            study.value("same", f"shared {chance.randrange(4)}")
        elif what == "pair":
            with study.edit():
                left, right = int(study.read("left")), int(study.read("right"))
                assert left == right, ("half of a change", left, right)
                study.value("left", left + 1)
                study.value("right", right + 1)
            say("pair", left + 1)
        elif what == "claim":
            study.claim("c", f"words of {name}")
        elif what == "seen":
            study.value("seen", f"{name}")
        elif what == "judge":
            judge(study, name, text=f"claimed by {name}" if chance.random() < 0.3 else None)
        elif what == "confirm":
            judge(study, name, confirm=True)
        elif what == "add":
            study.use("twice", name=f"op-{name}", inputs={"x": praxic.Text(name)}, outputs={"o": f"added-{name}"})
            if study.add(pools[0], f"added-{name}")["state"] == "added":
                say("added", name)
        elif what == "run":
            source = name if count % 2 else f"{me} {count % 7}"  # Half of them give the same result as an earlier one.
            study.use("twice", name=f"op-{name}", inputs={"x": praxic.Text(source)}, outputs={"o": f"out-{name}"})
            report = study.run(f"out-{name}")
            assert report["ran"] or report["reused"] or report["unchanged"], report
            say("ran" if report["ran"] else "reused", name)
        elif what == "drop":
            if done := [n for n in study.names() if n.startswith("out-") and study.show(n)["state"] == "current"]:
                doomed = chance.sample(done, min(len(done), chance.randint(1, 4)))
                say("dropping", *doomed)
                try:
                    patiently(study.drop, *doomed)
                except praxic.Error:
                    say("kept", *doomed)
                    raise
                say("dropped", *doomed)
        elif what == "clean":
            patiently(study.clean)
            say("cleaned")
        else:
            study.collect()
    except praxic.Error as exc:
        say("refused", what, str(exc).replace("\\n", " "))
"""


EXPECTED = re.compile(
    "Another machine changed this study|Someone confirmed that this process had stopped|Busy: |unfinished batches first"
    "|Cannot check local pool .* from here|have equal bytes and share one stored copy"
    "|Look at it again before you judge|A local run ended without cleaning up"
    # The pool closes while machines still want to add to it.
    "|No active pool|is closed. Use praxic submit|closed during add|No live or pending worker|A worker left"
    "|may still be submitting|has just moved to the archive")


# These also tell the names of the jobs, as Slurm does.
SQUEUE = """#!/bin/sh
cd {home}
for f in *.pid; do
  [ -e "$f" ] || continue
  state=$(ps -o stat= -p $(cat $f)) && case $state in Z*) ;; *)
    echo "${{f%.pid}} RUNNING $(sed -n 's/^--job-name=//p' ${{f%.pid}}.args)";; esac
done
true
"""
SACCT = """#!/bin/sh
cd {home}
for f in *.pid; do
  [ -e "$f" ] || continue
  state=$(ps -o stat= -p $(cat $f)) && case $state in Z*) false;; esac ||
    echo "${{f%.pid}}|$(sed -n 's/^--job-name=//p' ${{f%.pid}}.args)|COMPLETED"
done
"""


class Machine(Elsewhere):
    def __init__(self, root, name, code=None):
        self.root, self.name, self.said, self.errors = root, name, [], []
        super().__init__(self, name, code or MACHINE)
        self.readers = [threading.Thread(target=lambda into=into, stream=stream: into.extend(stream)) for into, stream in
                        ((self.said, self.process.stdout), (self.errors, self.process.stderr))]
        for reader in self.readers:
            reader.start()

    def addCleanup(self, *_):
        """Whoever starts one also stops it."""

    def lose(self):
        super().lose()
        for reader in self.readers:
            reader.join()


def confirm_ended(study, dead):
    """What a person does after a machine was lost while it ran something."""
    for name, record in study.batches.state.active().items():
        if record.owner and record.owner["host"] in dead:
            study.collect(name, confirm_ended=True)


class Pool:
    """A pool on a simulated Slurm. Its job is a process that nobody disturbs."""

    def __init__(self, study, number):
        self.study, self.busy = study, None
        study.use("twice", name=f"op-pool-{number}", inputs={"x": number}, outputs={"o": f"added-pool-{number}"})
        self.name = study.submit(f"added-pool-{number}", cores=1, memory=100, idle_seconds=600)["pool"]

    def close(self):
        try:
            self.study.close_pool(self.name)
            return not self.study.collect(self.name)[self.name]["running"]
        except praxic.Error as exc:
            self.busy = exc
            return f"No active pool {self.name!r}" in str(exc)


@contextmanager
def slurm(folder):
    folder.mkdir()
    for name, text in (("sbatch", SBATCH), ("squeue", SQUEUE), ("scancel", SCANCEL), ("sacct", SACCT),
                       ("scontrol", "#!/bin/sh\necho ClusterName = cluster\n"), ("srun", SRUN)):
        path = folder / name
        path.write_text(text if name == "srun" else text.format(home=str(folder), python=sys.executable))
        path.chmod(0o755)
    install_adapter(folder)
    with mock.patch.dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}", PYTHONPATH=str(SOURCE),
                         PRAXIC_MACHINES=str(folder)):
        try:
            yield
        finally:
            for pid in folder.glob("*.pid"):
                with suppress(ProcessLookupError):
                    os.killpg(int(pid.read_text()), signal.SIGKILL)


def damage(folder, chance):
    """What a full copy can look like after a crash, or after somebody moved files around."""
    copies = sorted(folder.glob("*.db")) if folder.is_dir() else []
    if not copies:
        return False
    with suppress(FileNotFoundError):
        path, other = chance.choice(copies), chance.choice(copies)
        data = bytearray(path.read_bytes())
        how = chance.choice(["empty", "half", "byte", "other"])
        if how == "empty" or not data:
            data = b""
        elif how == "half":
            data = data[:len(data) // 2]
        elif how == "byte":
            # In the contents, where SQLite itself notices nothing.
            data[chance.choice([m.start() for m in re.finditer(b"left|right|seen|words", data)] or [0])] ^= 1
        else:
            data = other.read_bytes()
        with path.open("r+b") as target:  # Never bring back one that was just deleted.
            target.truncate(0)
            target.write(data)
        return True
    return False  # A machine deleted the copy before we could change it.


def upgrades(folder, count, rounds):
    """Returns what went wrong when several machines at once made the first change to an older study."""
    for number in range(rounds):
        with praxic.open_study(folder / str(number), create=True) as study:
            prepare(study)
            study.value("left", 1)
            study.tag("old", "left")
            downgrade(study, 9 + number % 4)
    said = together(folder / "0", UPGRADE, count, rounds)
    found = [f"while upgrading: {' '.join(words)}" for words in said if words[0] == "misjudged" or
             words[0] == "refused" and not EXPECTED.search(words[2])]
    for number in range(rounds):
        with praxic.open_study(folder / str(number)) as study:
            if ("old" in study.tags()) != (number % 4 == 3):
                found.append(f"while upgrading study {number}: tags changed")
            counted = sum(words[:2] == ["pair", str(number)] for words in said)
            if (now := int(study.read("left"))) != 1 + counted:
                found.append(f"while upgrading study {number}: {counted} changes were saved after 1, but the value is {now}")
    return found


def deletions(root, rounds):
    """Returns what was lost when a person took over from a machine that was still deleting copies."""
    with praxic.open_study(root, create=True) as study:
        study.template("twice", ["sh", "-c", "cat {x:path} {x:path} > {o}"], outputs=["o"])
        for n in range(4):
            study.use("twice", name=f"op-{n}", inputs={"x": n}, outputs={"o": f"out-{n}"})
        study.run()
        found = []

        def check(number, said):
            """After each round. A drop that was refused must not have deleted anything."""
            answer = next((words for words in said if words[:2] in (["dropped", str(number)], ["refused", str(number)])), None)
            insist(study.clean)
            if (lost := study.verify()["deleted"]) and answer and answer[0] == "refused":
                found.append(f"while taking over: a drop was refused ({answer[2]}), but these are gone: {lost}")
            if lost:
                insist(lambda: study.run(*lost))

        said = together(root, DROP, 3, rounds, check)
        print("deletions:", dict(Counter(words[0] for words in said)))
    return found


def interrupts(root, chance, rounds):
    """Returns what an interrupt at a random step broke for the process that goes on, or for others."""
    found, did = [], Counter()
    with praxic.open_study(root, create=True) as study:
        study.template("count", ["sh", "-c", "echo x >> {log:value}; echo {n:value} > {o}"], outputs=["o"])
        study.use("count", name="op", inputs={"log": praxic.Text(f"{root}/log"), "n": 0}, outputs={"o": "out"})
        ways = {"run": lambda: study.run("out"), "submit": lambda: study.submit("out", cores=1, memory=100)}
        lines = {}
        for number in range(1, rounds + 1):
            what = chance.choice(list(ways))
            study.value("op.n", number)
            (root / "log").unlink(missing_ok=True)
            # The first time only counts the lines. How many there are varies a little.
            step = chance.randrange(1, lines[what]) if what in lines else 0
            count = interrupted(ways[what], step)
            lines[what] = count or lines[what]
            did[what] += count is None
            try:
                goes_on(study, root, number, did)
            except Exception as exc:
                found.append(f"after an interrupt of {what} at line {step} of about {lines[what]}: {exc!r}"[:400])
                break
    print("interrupts:", dict(did))
    if found and number < rounds:  # Look for others in a new study.
        found += interrupts(root.with_name(f"{root.name}-{number}"), chance, rounds - number)
    return found


def goes_on(study, root, number, did):
    """Do what a person would do after Ctrl-C, in the same process."""
    study.value("after", number)
    with praxic.open_study(root) as other:
        assert int(other.read("after")) == number, "a later change was not saved"
        assert not other.batches.state.claim(), "still claimed"
    end = time.monotonic() + 30
    for pool in study.batches.active():
        report = study.collect(pool.name)[pool.name]
        # A job can have started while its receipt and heartbeat are still arriving.
        brief = time.monotonic() + 1
        while report["running"] and ("unconfirmed" not in report or time.monotonic() < brief):
            assert time.monotonic() < end, f"{pool.name} never ends: {report}"
            time.sleep(0.02)
            report = study.collect(pool.name)[pool.name]
        if report["running"]:  # Nobody can know if Slurm was asked. Here we do.
            did["confirmed"] += 1
            assert not (root / "log").exists(), "a job that ran is not known"
            study.collect(pool.name, confirm_ended=True)
    try:
        report = study.run("out")
    except praxic.Error as exc:
        assert "ended early" in str(exc), exc
        did["told"] += 1
        report = study.run("out")
    assert report["current"] and int(study.read("out")) == number, report
    times = len((root / "log").read_text().split())
    assert times <= 2, f"the command ran {times} times"
    did["ran again"] += times - 1
    left = [p.name for p in (study.home / "batches").glob("*")], study.batches.active(), study.batches.state.claim()
    assert left == ([], [], None), f"left behind: {left}"


def insist(act, seconds=60):
    """Do this as soon as nobody is in the way."""
    end = time.monotonic() + seconds
    while True:
        try:
            return act()
        except praxic.Error:
            if time.monotonic() > end:
                raise
            time.sleep(0.05)


def together(root, code, count, rounds, check=lambda number, said: None):
    """Let several machines start each round at the same moment. Returns the words that they said."""
    machines = [Machine(root, f"u{n}", code.replace("ROUNDS", str(rounds))) for n in range(count)]
    try:
        for step in range(2 * rounds):
            for one in machines:
                end = time.monotonic() + 60
                while sum(line == "ready\n" for line in one.said) <= step:
                    if one.process.poll() is not None or time.monotonic() > end:
                        raise praxic.Error("".join(one.errors)[-1500:] or f"{one.name} hangs")
                    time.sleep(0.001)
            if step % 2:
                check(step // 2, [line.split(maxsplit=2) for line in machines[0].said])
            for one in machines:
                one.go_on()
        for one in machines:
            one.process.wait(60)
    finally:
        for one in machines:
            one.lose()
    return [line.split(maxsplit=2) for one in machines for line in one.said]


def prepare(study):
    for name in ("left", "right", "same", "seen"):
        study.value(name, 0)
    study.judge("c", "words", reasoning="because", evidence=["seen"], who="somebody")


def disturb(root, chance, seconds, count):
    """Returns all machines there ever were, and how often each thing happened."""
    everyone, frozen, did, pool, turn = [], [], Counter(), None, time.monotonic() + 5

    def start():
        everyone.append(Machine(root, f"m{len(everyone)}"))
        return everyone[-1]

    live = [start() for _ in range(count)]
    try:
        with on("person"), praxic.open_study(root) as study:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                time.sleep(chance.uniform(0.1, 0.8))
                pick = chance.random()
                if pick < 0.35 and live:
                    live.pop(chance.randrange(len(live))).lose()
                    live.append(start())
                    did["killed"] += 1
                elif pick < 0.7 and live:
                    one = live.pop(chance.randrange(len(live)))
                    if one.process.poll() is None:  # Otherwise it failed, and its errors say why.
                        one.suspend()
                        frozen.append(one)
                        did["frozen"] += 1
                elif frozen:
                    live.append(frozen.pop(0))
                    live[-1].wake()
                did["damaged copies"] += chance.random() < 0.3 and damage(study.home / "copies", chance)
                if pool and time.monotonic() > turn and pool.close():
                    pool, turn = None, time.monotonic() + 5
                elif not pool and time.monotonic() > turn:
                    with suppress(praxic.Error):  # Someone else changes pools now.
                        pool, turn = Pool(study, did["pools"]), time.monotonic() + 5
                        did["pools"] += 1
                if claim := study.batches.state.claim():
                    time.sleep(chance.uniform(0, 1))
                    gone = not Path(f"/proc/{claim['pid']}").exists()
                    try:
                        study.take_over(claim["id"])
                        did["taken over" if gone else "wrongly taken over"] += 1
                    except praxic.Error:
                        pass  # It has just finished.
                if did["killed"]:
                    try:
                        confirm_ended(study, {one.name for one in everyone if one.process.poll() is not None})
                    except praxic.Error:
                        pass  # Someone else changes pools now.
            for one in frozen:
                one.wake()
            time.sleep(1)
            for one in everyone:
                one.lose()
            if claim := study.batches.state.claim():
                study.take_over(claim["id"])
            end = time.monotonic() + 60
            while pool and not pool.close():
                if time.monotonic() > end:
                    raise praxic.Error(f"Pool {pool.name} does not end: {pool.busy}")
                time.sleep(0.1)
    finally:
        for one in everyone:
            one.lose()
    return everyone, did


def problems(root, everyone, killed):
    said = [line.split(maxsplit=2) for one in everyone for line in one.said]
    yield from ("".join(one.errors)[-1500:] for one in everyone if one.errors)
    yield from (" ".join(words) for words in said if words[0] == "refused" and not EXPECTED.search(words[2]))
    yield from (" ".join(words) for words in said if words[0] == "misjudged")
    time.sleep(engine.LEASE)
    with on("last"), praxic.open_study(root) as study:
        if claim := study.batches.state.claim():
            study.take_over(claim["id"])
        study.value("last", 1)
        confirm_ended(study, {one.name for one in everyone})
        study.collect()
        study.clean()
        study.run("out-first", fresh=True)

        names, tags = set(study.names()), study.tags()
        for words in said:
            if words[0] == "tagged" and f"by-{words[1]}" not in tags:
                yield f"lost tag by-{words[1]}"
            if words[0] == "saved" and (words[1] not in names or int(study.read(words[1])) != int(words[2])):
                yield f"lost {words[1]}"
            if words[0] == "added":
                state = study.show(f"added-{words[1]}")["state"]
                if state != "current" or study.read(f"added-{words[1]}").decode() != 2 * words[1]:
                    yield f"added-{words[1]} is {state}"
        pairs = [int(words[1]) for words in said if words[0] == "pair"]
        left, right = int(study.read("left")), int(study.read("right"))
        if left != right or len(set(pairs)) != len(pairs) or not len(pairs) <= left <= len(pairs) + killed:
            yield f"{len(pairs)} saved pairs, but the values are {left} and {right}"

        report = study.verify()
        dropped = set()
        for one in everyone:  # Only the last drop of a machine may have had no answer, because we killed it.
            drops = [line.split() for line in one.said if line.startswith(("drop", "kept"))]
            dropped.update(name for words in drops if words[0] == "dropped" or words is drops[-1] and words[0] != "kept"
                           for name in words[1:])
        if not report["intact"] or report.get("missing_changes") or set(report["deleted"]) - dropped:
            yield f"verify: {report}"
        after = None
        for number in range(1, study.records._number + 1):
            change = study.records.files.read(number)
            if after and change["after"] != after:
                yield f"change {number} does not follow the one before"
            after = change["id"]
        shutil.rmtree(study.home / "copies", ignore_errors=True)
        with praxic.open_study(root) as fresh:
            if list(fresh.records.db.iterdump()) != list(study.records.db.iterdump()):
                yield "without full copies the study is another one"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=60, help="0 leaves out the last and longest part")
    parser.add_argument("--seed", type=int, default=1, help="of what happens. The timing still differs each time")
    parser.add_argument("--machines", type=int, default=5)
    parser.add_argument("--only", help="let machines do nothing but these, such as run,drop,clean or add,seen")
    parser.add_argument("--upgrades", type=int, default=20, help="how many studies to upgrade")
    parser.add_argument("--deletions", type=int, default=20, help="how often to take over during a deletion")
    parser.add_argument("--interrupts", type=int, default=100, help="how often to interrupt a run or a submission")
    args = parser.parse_args()
    global MACHINE
    MACHINE = f"ONLY = {(args.only or '').split(',') if args.only else []}\n{MACHINE}"
    engine.LEASE = 1  # Only machines that we killed are confirmed as gone, so nobody has to wait to be sure.
    with tempfile.TemporaryDirectory(prefix="praxic-random-") as folder:
        found, everyone, did = [], [], Counter()
        place = Path(folder).resolve()
        root = place / "study"
        try:
            if args.upgrades:
                found += upgrades(place / "older", min(args.machines, 3), args.upgrades)
            if args.deletions:
                with on("person"):
                    found += deletions(place / "deletions", args.deletions)
            if args.interrupts:
                with slurm(place / "one"):
                    found += interrupts(place / "interrupts", random.Random(args.seed), args.interrupts)
            with praxic.open_study(root, create=True) as study:
                prepare(study)
                study.template("twice", ["sh", "-c", "cat {x:path} {x:path} > {o}"], outputs=["o"])
                study.use("twice", name="first", inputs={"x": 0}, outputs={"o": "out-first"})
                downgrade(study, 11)
            if args.seconds:
                with slurm(place / "joined"):
                    gate = place / "go"
                    with on("starts"), praxic.open_study(place / "source", create=True) as study:
                        waiting_decision(study, gate)
                    with on("finishes"), praxic.open_study(place / "source") as study:
                        finish_decision(study, gate)
                        study.extract(place / "part", ["answer"])
                    with on("imports"), praxic.open_study(root) as study:
                        study.import_study(place / "part", "test")
                        assert study.read("test/answer") == b"17" and "test/chosen" in study.tags()
                with slurm(place / "slurm"):
                    everyone, did = disturb(root, random.Random(args.seed), args.seconds, args.machines)
                found.extend(problems(root, everyone, did["killed"]))
        except Exception as exc:
            found.append(f"Stopped by {exc!r}")
        done = Counter(line.split()[0] for one in everyone for line in one.said)
        if args.seconds and not args.only and not all(done[what] for what in ("saved", "pair", "ran", "dropped", "cleaned", "added", "judged")):
            found.append(f"This tested too little: {dict(done)}")
        changes = len([p for p in (root / ".praxic/changes").rglob("*") if p.name.isdigit() and p.is_file()])
    lines = [line for one in everyone for line in one.said]
    print(f"{'FAILED' if found else 'OK'} with seed {args.seed}: {changes} changes by {len(everyone)} machines.",
          json.dumps(did), json.dumps(done))
    print(*found[:12], sep="\n")
    refused = Counter(re.sub(r"[0-9a-f-]{6,}|\d+", "N", line.strip())[:130] for line in lines if line.startswith("refused"))
    for line, times in refused.most_common(10):
        print(f"{times:6} {line}", file=sys.stderr)
    return bool(found)


if __name__ == "__main__":
    raise SystemExit(main())

"""Let simulated machines do random things to one study, and check that it survives.

    python3 -m tests.random_machines [--seconds 60] [--seed 1] [--machines 5]

Run this after a change to how studies are saved. It is too slow and too random for
the normal tests, and it cannot replace a run on real nodes, see two_nodes.py.

Each machine is a process of its own that saves values, changes two values together,
runs commands, collects, drops results and cleans up, as fast as it can. Now and then
one hesitates right before or after its change gets its number, or while it deletes copies. Meanwhile we kill
machines, freeze and wake them, and take over claims, also from machines that are only
frozen, which a person should never do. Full copies are saved and deleted all the time.

What must hold in the end:

- Every value that a machine called saved is there.
- The two values are equal. They counted every saved change once, and none twice.
- Nobody failed, or was refused for a reason that nothing here can cause, such as a damaged file.
- All changes are there and follow each other, and without full copies the study is the same.
- Only bytes of results that someone wanted to drop are missing, and no copy is damaged.
- The study can still be changed, cleaned and run.
"""

import argparse
import json
import random
import re
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

import praxic
from praxic.workflow import engine
from tests.machines import Elsewhere, on

MACHINE = """
import random
from praxic.graph import records

records.COPY_AFTER, records.CLAIM_WAIT = 3, 0.3
chance, link, replace, count = random.Random(me), os.link, os.replace, 0

def hesitate(source, target, **options):
    slow = str(target).rpartition("/")[2].isdigit() and chance.random() < 0.05
    time.sleep(0.3 * slow * chance.random())
    link(source, target, **options)
    time.sleep(0.3 * slow * chance.random())

def hesitate_to_delete(source, target):
    time.sleep(("/aside/" in str(target) and chance.random() < 0.3) * chance.random())
    replace(source, target)

os.link, os.replace = hesitate, hesitate_to_delete

def say(*words):
    print(*words, flush=True)

def patiently(delete, *names):
    # Wait for a moment in which nobody runs anything.
    for _ in range(100):
        if not study.batches.active():
            break
        time.sleep(0.01)
    return delete(*names)

while True:
    count += 1
    what = chance.choice(["value", "pair", "clean", "drop", "same"] * 2 + ["run", "collect"])
    name = f"{me}-{count}"
    try:
        if what == "value":
            study.value(name, count)
            say("saved", name, count)
        elif what == "same":  # Copies that somebody else may be deleting now are needed again.
            study.value("same", f"shared {chance.randrange(4)}")
        elif what == "pair":
            with study.edit():
                left, right = int(study.read("left")), int(study.read("right"))
                assert left == right, ("half of a change", left, right)
                study.value("left", left + 1)
                study.value("right", right + 1)
            say("pair", left + 1)
        elif what == "run":
            source = name if count % 2 else f"{me} {count % 7}"  # Half of them give the same result as an earlier one.
            study.use("twice", name=f"op-{name}", inputs={"x": praxic.Text(source)}, outputs={"o": f"out-{name}"})
            report = study.run(f"out-{name}")
            assert report["ran"] or report["reused"] or report["unchanged"], report
            say("ran" if report["ran"] else "reused", name)
        elif what == "drop":
            if done := [n for n in study.names() if n.startswith("out-") and study.show(n)["state"] == "current"]:
                doomed = chance.choice(done)
                say("dropping", doomed)
                patiently(study.drop, doomed)
                say("dropped", doomed)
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
    "|Cannot check local pool .* from here|have equal bytes and share one stored copy")


class Machine(Elsewhere):
    def __init__(self, root, name):
        self.root, self.name, self.said, self.errors = root, name, [], []
        super().__init__(self, name, MACHINE)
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
        if record.owner["host"] in dead:
            study.collect(name, confirm_ended=True)


def disturb(root, chance, seconds, count):
    """Returns all machines there ever were, and how often each thing happened."""
    everyone, frozen, did = [], [], Counter()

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
                    frozen.append(live.pop(chance.randrange(len(live))))
                    frozen[-1].suspend()
                    did["frozen"] += 1
                elif frozen:
                    live.append(frozen.pop(0))
                    live[-1].wake()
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
    finally:
        for one in everyone:
            one.lose()
    return everyone, did


def problems(root, everyone, killed):
    said = [line.split(maxsplit=2) for one in everyone for line in one.said]
    yield from ("".join(one.errors)[-1500:] for one in everyone if one.errors)
    yield from (" ".join(words) for words in said if words[0] == "refused" and not EXPECTED.search(words[2]))
    time.sleep(engine.LEASE)
    with on("last"), praxic.open_study(root) as study:
        if claim := study.batches.state.claim():
            study.take_over(claim["id"])
        study.value("last", 1)
        confirm_ended(study, {one.name for one in everyone})
        study.collect()
        study.clean()
        study.run("out-first", fresh=True)

        names = set(study.names())
        for words in said:
            if words[0] == "saved" and (words[1] not in names or int(study.read(words[1])) != int(words[2])):
                yield f"lost {words[1]}"
        pairs = [int(words[1]) for words in said if words[0] == "pair"]
        left, right = int(study.read("left")), int(study.read("right"))
        if left != right or len(set(pairs)) != len(pairs) or not len(pairs) <= left <= len(pairs) + killed:
            yield f"{len(pairs)} saved pairs, but the values are {left} and {right}"

        report = study.verify()
        dropped = {words[1] for words in said if words[0] == "dropping"}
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
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--seed", type=int, default=1, help="of what happens. The timing still differs each time")
    parser.add_argument("--machines", type=int, default=5)
    args = parser.parse_args()
    engine.LEASE = 1  # Only machines that we killed are confirmed as gone, so nobody has to wait to be sure.
    with tempfile.TemporaryDirectory(prefix="praxic-random-") as folder:
        root = Path(folder).resolve()
        with praxic.open_study(root, create=True) as study:
            study.value("left", 0)
            study.value("right", 0)
            study.value("same", 0)
            study.template("twice", ["sh", "-c", "cat {x:path} {x:path} > {o}"], outputs=["o"])
            study.use("twice", name="first", inputs={"x": 0}, outputs={"o": "out-first"})
        everyone, did = disturb(root, random.Random(args.seed), args.seconds, args.machines)
        found = []
        try:
            found.extend(problems(root, everyone, did["killed"]))
        except praxic.Error as exc:
            found.append(f"The study cannot be used any more: {exc}")
        done = Counter(line.split()[0] for one in everyone for line in one.said)
        if not all(done[what] for what in ("saved", "pair", "ran", "dropped", "cleaned")):
            found.append(f"This tested too little: {dict(done)}")
        changes = len([p for p in (root / ".praxic/changes").iterdir() if p.name.isdigit()])
    lines = [line for one in everyone for line in one.said]
    print(f"{'FAILED' if found else 'OK'} with seed {args.seed}: {changes} changes by {len(everyone)} machines.",
          json.dumps(did), json.dumps(done))
    print(*found[:5], sep="\n")
    refused = Counter(re.sub(r"[0-9a-f-]{6,}|\d+", "N", line.strip())[:130] for line in lines if line.startswith("refused"))
    for line, times in refused.most_common(10):
        print(f"{times:6} {line}", file=sys.stderr)
    return bool(found)


if __name__ == "__main__":
    raise SystemExit(main())

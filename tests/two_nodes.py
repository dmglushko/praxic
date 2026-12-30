"""Check on two or more real machines what Praxic needs from a shared filesystem.

The other tests simulate machines on one computer. They cannot show how a network
filesystem behaves between nodes. Run this in a new directory on the filesystem
that will hold your studies, once per node and at about the same time. With Slurm:

    srun -N2 --ntasks-per-node=1 python3 -m tests.two_nodes /shared/new-directory

Without Slurm, start this on every machine, with numbers from 0:

    python3 -m tests.two_nodes /shared/new-directory --rank 0 --of 2

It takes a few minutes, and writes only into that directory. Each machine exits with
0 if everything held. The checks are:

1. links     Of all machines that link the same name, exactly one succeeds. Praxic relies on this.
2. edits     No change of any machine is lost, and nobody ever reads half of a change.
3. sleeper   A writer that is suspended in the middle of a change cannot undo what the others did since.
4. claim     Only one machine at a time changes pools, also right after another one gave them back.
5. delay     How long a change takes to show up elsewhere. Only a measurement.
"""

import argparse
import json
import os
import platform
import signal
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

import praxic
from praxic import machine
from tests.machines import on

WAIT = 600


class Node:
    def __init__(self, directory, rank, of, simulate):
        self.directory, self.rank, self.of, self.simulate = directory, rank, of, simulate
        self.failed = []

    def tell(self, what, value=None):
        """Leave a file for the others. They see it as a whole or not at all."""
        temp = self.directory / f".{what}-{self.rank}"
        temp.write_text(json.dumps(value))
        os.replace(temp, self.directory / f"{what}-{self.rank}")

    def hear(self, what, rank):
        path = self.directory / f"{what}-{rank}"
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            try:
                return json.loads(path.read_bytes())
            except FileNotFoundError:
                machine.look_again(self.directory)
                time.sleep(0.01)
            except OSError:
                time.sleep(0.01)
        raise SystemExit(f"Waited {WAIT} s for machine {rank} to say {what}. Is it running?")

    def together(self, what, value=None):
        """Wait until all machines are here. Returns what each of them said."""
        self.tell(what, value)
        return [self.hear(what, rank) for rank in range(self.of)]

    def expect(self, check, true, message):
        if not true:
            self.failed.append(f"{check}: {message}")
            print(f"FAILED {check}: {message}", flush=True)

    # Checks -------------------------------------------------------------------

    def links(self, rounds):
        """Race for the same names. Start together again every few names, or the faster one gets them all."""
        folder = self.directory / "links"
        folder.mkdir(exist_ok=True)
        mine = folder / f"from-{self.rank}"
        mine.write_text(str(self.rank))
        won = []
        for number in range(rounds):
            if number % 10 == 0:
                self.together(f"links-{number}")
            try:
                os.link(mine, folder / str(number))
                won.append(number)
            except FileExistsError:
                pass
        everyone = self.together("links-won", won)
        counts = [len(w) for w in everyone]
        self.expect("links", sum(counts) == rounds and len(set().union(*everyone)) == rounds,
                    f"{rounds} names, but the machines won {counts}")
        self.expect("links", all((folder / str(n)).read_text() == str(self.rank) for n in won),
                    "a name that we got leads to a file of another machine")
        once = "" if min(counts) else ". One machine won nothing, so this was hardly a race. Run it again with more --rounds"
        return f"{rounds} names, won {counts}{once}"

    def edits(self, study, count):
        """Everyone adds names, and moves two values together."""
        if self.rank == 0:
            with study.edit():
                study.value("left", 0)
                study.value("right", 0)
        self.together("edits-start")
        refused = seen = 0
        for n in range(count):
            study.value(f"value-{self.rank}-{n}", n)
            while True:
                try:
                    with study.edit():
                        both = int(study.read("left")), int(study.read("right"))
                        study.value("left", both[0] + 1)
                        study.value("right", both[1] + 1)
                    break
                except praxic.Error as exc:
                    self.expect("edits", "Nothing of this change was saved" in str(exc), str(exc))
                    refused += 1
            self.expect("edits", both[0] == both[1] and both[0] >= seen, f"read {both} after {seen}")
            seen = both[0]
        refusals = self.together("edits-done", refused)
        with praxic.open_study(study.root) as fresh:
            names = set(fresh.names())
            lost = [f"{r}-{n}" for r in range(self.of) for n in range(count) if f"value-{r}-{n}" not in names]
            total = int(fresh.read("left")), int(fresh.read("right"))
        self.expect("edits", not lost, f"lost {lost}")
        self.expect("edits", total == (self.of * count,) * 2, f"counted to {total}, not {self.of * count}")
        return f"{self.of} machines, {count} changes of each kind, refused and repeated {refusals}"

    def sleeper(self, study, changes):
        """Machine 0 stops right before its change gets its number, and wakes after many others."""
        if self.rank == 0:
            code = f"import tests.two_nodes as t; t.sleep_in_a_change({str(study.root)!r}, {self.simulate})"
            process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, cwd=Path(__file__).resolve().parents[1])
            process.stdout.readline()  # It stopped itself.
        self.together("sleeper-asleep")
        if self.rank == 1:
            for n in range(changes):
                study.value("awake", n)
        self.together("sleeper-late")
        if self.rank == 0:
            process.send_signal(signal.SIGCONT)
            _, error = process.communicate(timeout=WAIT)
            self.expect("sleeper", process.returncode and "Nothing of this change" in error,
                        f"the late change was not refused: {error[-500:]}")
        self.together("sleeper-done")
        with praxic.open_study(study.root) as fresh:
            self.expect("sleeper", "asleep" not in fresh.names() and int(fresh.read("awake")) == changes - 1,
                        "the late change replaced later ones")
        return f"woke after {changes} changes"

    def claim(self, study, count):
        """A counter in a plain file, which only stays right if one machine at a time changes it."""
        counter = study.root / "counter"
        if self.rank == 0:
            counter.write_text("0")
        self.together("claim-start")
        busy = done = 0
        while done < count:
            try:
                with study.batches.lock():
                    # Opened anew after the claim, so the filesystem has to show the last content.
                    value = int(counter.read_text())
                    time.sleep(0.002)
                    with counter.open("w") as target:
                        target.write(str(value + 1))
                        target.flush()
                        os.fsync(target.fileno())
                done += 1
            except praxic.Error as exc:
                self.expect("claim", "Busy" in str(exc) or "Nothing of this change" in str(exc), str(exc))
                busy += 1
        waits = self.together("claim-done", busy)
        total = int(counter.read_text())
        self.expect("claim", total == self.of * count, f"counted to {total}, not {self.of * count}")
        return f"counted to {total}, refused as busy {waits}"

    def delay(self, study, count):
        """Machine 0 changes a value, and the others wait to see it. Clocks are not compared."""
        waits = []
        for n in range(count):
            self.together(f"delay-{n}")
            start = time.monotonic()
            if self.rank == 0:
                study.value("news", n)
            else:
                while "news" not in study.names() or int(study.read("news")) != n:
                    time.sleep(0.005)
                    if time.monotonic() - start > WAIT:
                        self.expect("delay", False, f"change {n} did not show up in {WAIT} s")
                        break
                waits.append(time.monotonic() - start)
        longest = max((w for ws in self.together("delay-done", waits) for w in ws), default=0)
        return f"at most {longest:.2f} s until a change was visible elsewhere"


def sleep_in_a_change(root, simulate):
    """Runs in its own process, which stops itself until someone wakes it."""
    if simulate:
        with on("node-0"):
            return sleep_in_a_change(root, False)
    link = os.link

    def slow(source, target, **options):
        if Path(target).name.isdigit():
            os.link = link
            print("asleep", flush=True)
            os.kill(os.getpid(), signal.SIGSTOP)
        link(source, target, **options)

    with praxic.open_study(root) as study, study.edit():
        study.value("asleep", 1)
        os.link = slow
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="a new directory on the shared filesystem, the same everywhere")
    parser.add_argument("--rank", type=int, default=os.environ.get("SLURM_PROCID"), help="number of this machine")
    parser.add_argument("--of", type=int, default=os.environ.get("SLURM_NTASKS"), help="how many machines")
    parser.add_argument("--rounds", type=int, default=100, help="how many changes each machine makes (default 100)")
    parser.add_argument("--simulate", action="store_true",
                        help="only try out this script, with several processes on one computer")
    args = parser.parse_args()
    args.rank, args.of = (None if n is None else int(n) for n in (args.rank, args.of))
    if args.rank is None or args.of is None or not 0 <= args.rank < args.of or args.of < 2:
        parser.error("start this with srun on at least two nodes, or give --rank and --of")
    args.directory.mkdir(parents=True, exist_ok=True)
    node = Node(args.directory.resolve(), args.rank, args.of, args.simulate)
    if (node.directory / f"ready-{node.rank}").exists():
        parser.error(f"{node.directory} was used before. Give a new directory")
    with on(f"node-{node.rank}") if args.simulate else nullcontext():
        return check_all(node, args.rounds)


def check_all(node, rounds):
    everyone = node.together("ready", {"host": platform.node(), "boot": machine.BOOT,
                                       "local": machine.local_disk(str(node.directory))})
    if len({one["boot"] for one in everyone}) < node.of:
        raise SystemExit("Some of these run on the same machine, so this would show nothing. Use one task per node")
    if any(one["local"] for one in everyone):
        raise SystemExit("This directory is on a local disk of a machine. Use the shared filesystem")
    if node.rank == 0:
        praxic.open_study(node.directory / "study", create=True).close()
    node.together("created")
    with praxic.open_study(node.directory / "study") as study:
        for name, check in (("links", lambda: node.links(rounds * 5)),
                            ("edits", lambda: node.edits(study, rounds)),
                            ("sleeper", lambda: node.sleeper(study, max(150, rounds))),
                            ("claim", lambda: node.claim(study, rounds)),
                            ("delay", lambda: node.delay(study, 20))):
            found = check()
            if node.rank == 0:
                print(f"{name}: {found}", flush=True)
    failures = [f for ones in node.together("end", node.failed) for f in ones]
    if node.rank == 0:
        hosts = ", ".join(one["host"] for one in everyone)
        print(f"{'FAILED' if failures else 'OK'} on {hosts}", *failures, sep="\n  ")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())

"""Check on two or more real machines what Praxic needs from a shared filesystem.

The other tests simulate machines on one computer. They cannot show how a network
filesystem behaves between nodes. Run this from a checkout of Praxic, in a new directory
on the filesystem that will hold your studies, once per node and at about the same time.
With Slurm:

    srun -N2 --ntasks-per-node=1 python3 -B -m tests.two_nodes /shared/new-directory

Without Slurm, start this on every machine, with numbers from 0. The machines can also
belong to two different users. Then add --any-user, which lets everybody write there:

    python3 -B -m tests.two_nodes /shared/new-directory --rank 0 --of 2

It takes a few minutes and writes only into that directory. It submits nothing: the check of
jobs puts its own small replacements for the Slurm commands into that directory and uses
no others. Exit codes: 0 if everything held, 1 if something failed, 2 if a check
was no real race, because one machine always won. The checks are:

 1. links     Of all machines that link the same name, exactly one succeeds. Praxic relies on this.
              All of them looked for the name before, so they may remember that it was free.
 2. folders   A link into another folder is a second name of the same file, and no symbolic link.
 3. locks     Whether file locks work between machines. Only for information, Praxic does not need them.
 4. edits     No change of any machine is lost, and nobody ever reads half of a change.
 5. late      Two writers that are suspended in the middle of a change cannot undo what others did since.
 6. killed    A writer that is killed right after its link has saved its whole change, or before it nothing.
 7. reader    A study that stays open can be read all the time while others change it and clean up.
 8. claim     Only one machine at a time changes pools, also right after another one gave them back.
 9. run       Two machines that run the same command at once run it once. A dropped result comes back elsewhere.
10. jobs      A pool that one machine submits can be extended and collected by another one.
11. take-over After a person confirmed that a machine is lost, others go on, and it can do nothing when it wakes.
12. delay     How long a change takes to show up elsewhere. Only a measurement.
"""

import argparse
import fcntl
import json
import os
import platform
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

import praxic
from praxic import machine
from praxic.graph.changes import Changes
from praxic.workflow import batches
from tests.machines import on

WAIT = 600
SOURCE = Path(__file__).resolve().parents[1]
SLURM = {
    "sbatch": """n=$(($(ls {jobs}/*.script 2>/dev/null | wc -l) + 1))
for script; do :; done
echo "$script" > {jobs}/$n.script
(sh "$script" > {jobs}/$n.log 2>&1; echo done > {jobs}/$n.done) > /dev/null 2>&1 < /dev/null &
echo $n""",
    "squeue": """cd {jobs}
for f in *.script; do [ -e "$f" ] && [ ! -e "${{f%.script}}.done" ] && echo "${{f%.script}} RUNNING"; done
true""",
    "sacct": """cd {jobs}
for f in *.done; do [ -e "$f" ] && echo "${{f%.done}}|job|COMPLETED"; done
true""",
    "scancel": "exit 1", "srun": "exit 1", "scontrol": "echo 'ClusterName = only-a-test'",
}


class Node:
    def __init__(self, directory, rank, of, simulate):
        self.directory, self.rank, self.of, self.simulate = directory, rank, of, simulate
        self.failed, self.unclear = [], []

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

    def child(self, act):
        """Do something in a process that this one can suspend or lose. It says one line when it is there."""
        name = f"node-{self.rank}" if self.simulate else None
        code = f"import tests.two_nodes as t; t.child({act!r}, {str(self.directory / 'study')!r}, {name!r})"
        process = subprocess.Popen([sys.executable, "-B", "-c", code], cwd=SOURCE, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        process.stdout.readline()
        return process

    def after(self, process, check, message):
        """Wake it, and expect that it is refused with this message."""
        process.send_signal(signal.SIGCONT)
        _, error = process.communicate(timeout=WAIT)
        self.expect(check, process.returncode and message in error, f"the late process was not refused: {error[-500:]}")

    # Checks -------------------------------------------------------------------

    def links(self, rounds):
        """Race for the same names. Start together again every few names, or the faster one gets them all."""
        folder = self.directory / "links"
        folder.mkdir(exist_ok=True)
        mine = folder / f"from-{self.rank}"
        mine.write_text(str(self.rank))
        won = []
        for number in range(rounds):
            if number % 5 == 0:
                for name in range(number, number + 5):
                    self.expect("links", not (folder / str(name)).exists(), f"{name} is there too early")
                self.together(f"links-{number}")
            try:
                os.link(mine, folder / str(number), follow_symlinks=False)
                won.append(number)
            except FileExistsError:
                pass
        everyone = self.together("links-won", won)
        counts = [len(w) for w in everyone]
        self.expect("links", sum(counts) == rounds and len(set().union(*everyone)) == rounds,
                    f"{rounds} names, but the machines won {counts}")
        self.expect("links", all((folder / str(n)).read_text() == str(rank) for rank, w in enumerate(everyone) for n in w),
                    "a name leads to the file of a machine that did not get it")
        if not min(counts):
            self.unclear.append(f"links: one machine won every name ({counts}), so this was no race. Use more --rounds")
        return f"{rounds} names, won {counts}"

    def folders(self):
        source, other = self.directory / f"from-{self.rank}", self.directory / f"to-{self.rank}"
        for folder in (source, other):
            folder.mkdir()
        (source / "file").write_text("same")
        os.link(source / "file", other / "file")
        self.together("folders-linked")
        for rank in range(self.of):
            paths = [self.directory / f"{name}-{rank}" / "file" for name in ("from", "to")]
            files = [path.lstat() for path in paths]
            self.expect("folders", all(stat.S_ISREG(f.st_mode) for f in files) and os.path.samestat(*files),
                        f"{paths[1]} is not another name of the same file")
        return "links between folders are real hard links"

    def locks(self):
        """Machine 0 holds each lock while the others ask for it."""
        path, found = self.directory / "lock", {}
        if self.rank == 0:
            path.touch()
        self.together("locks-start")
        with path.open("r+b") as file:
            for name, lock in (("flock", fcntl.flock), ("lockf", fcntl.lockf)):
                for turn in range(2):
                    if (self.rank == 0) == (turn == 0):
                        try:
                            lock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            found[name] = "granted"
                        except BlockingIOError:
                            found[name] = "busy"
                        except OSError as exc:
                            found[name] = str(exc)
                        if self.rank:
                            lock(file, fcntl.LOCK_UN)
                    self.together(f"locks-{name}-{turn}")
                if self.rank == 0:
                    lock(file, fcntl.LOCK_UN)
        said = self.together("locks-done", found)
        return "; ".join(f"{name}: " + ("works between machines" if (said[0][name], said[1][name]) == ("granted", "busy")
                                        else f"the first got '{said[0][name]}', the second '{said[1][name]}'")
                         for name in found) + " (not needed)"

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

    def late(self, study, changes):
        """Machines 0 and 1 each stop a writer right before its change gets its number, and wake it much later."""
        sleeper = self.child("sleep in a change") if self.rank < 2 else None
        self.together("late-asleep")
        if self.rank == self.of - 1:
            for n in range(changes):
                study.value("awake", n)
        self.together("late-awake")
        if sleeper:
            self.after(sleeper, "late", "Nothing of this change")
        self.together("late-done")
        with praxic.open_study(study.root) as fresh:
            self.expect("late", "asleep" not in fresh.names() and int(fresh.read("awake")) == changes - 1,
                        "a late change replaced later ones")
        return f"two writers woke after {changes} changes"

    def killed(self, study, times):
        saved = None  # what the last writer wrote that got as far as the link
        for n in range(times):
            self.together(f"killed-{n}")
            writer = None
            if self.rank == 0:
                dying = self.child(f"die {'after' if n % 2 else 'before'} the link")
                _, error = dying.communicate(timeout=WAIT)
                self.expect("killed", dying.returncode == -signal.SIGKILL, f"the writer failed: {error[-500:]}")
                writer = dying.pid
            writer = self.together(f"killed-{n}-dead", writer)[0]
            if n % 2:
                saved = writer
            study.value(f"next-{self.rank}", n)
            names = set(study.names())
            both = [int(study.read(name)) if name in names else None for name in ("dying", "dying-too")]
            self.expect("killed", both == [saved] * 2, f"found {both} instead of {saved}")
        return f"killed {times} writers at their link, whole changes only"

    def reader(self, study, count):
        """Machine 0 changes a value, forgets others and cleans up. The others read all the time."""
        path = self.directory / "reader-stop"
        if self.rank == 0:
            study.value("read-me", "0" * 100)
        self.together("reader-start")
        reads = 0
        if self.rank == 0:
            for n in range(1, count):
                study.value("read-me", str(n % 10) * 100)
                if n % 5 == 0:
                    study.clean()
            path.touch()
        else:
            study.names()
            while not path.exists():
                try:
                    data = study.read("read-me")
                    self.expect("reader", len(set(data)) == 1 and len(data) == 100, f"read {data}")
                    reads += 1
                except praxic.Error as exc:
                    self.expect("reader", False, str(exc))
                    break
        reads = self.together("reader-done", reads)
        return f"{count} changes with {count // 5} cleanups, meanwhile read {reads} times"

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

    def run(self, study, count):
        log = study.root / "log"
        if self.rank == 0:
            study.template("log", ["sh", "-c", f"echo {{n:value}} >> '{log}'; sleep 0.2; echo {{n:value}} > {{o}}"],
                           outputs=["o"])
            for n in range(count):
                study.use("log", name=f"log-{n}", inputs={"n": n}, outputs={"o": f"logged-{n}"})
        ran = 0
        for n in range(count):
            self.together(f"run-{n}")
            while True:
                try:
                    ran += len(study.run(f"logged-{n}")["ran"])
                    break
                except praxic.Error as exc:
                    self.expect("run", any(word in str(exc) for word in ("Busy", "Manage it on", "still working")), str(exc))
                    time.sleep(0.05)
            self.expect("run", study.read(f"logged-{n}") == b"%d\n" % n, "the result is not there after the run")
        counts = self.together("run-done", ran)
        lines = sorted(map(int, log.read_text().split()))
        self.expect("run", lines == list(range(count)), f"the commands ran {lines}")
        if not min(counts):
            self.unclear.append(f"run: one machine ran everything ({counts}), so this was no race. Use more --rounds")
        for n in range(self.of):
            self.together(f"run-drop-{n}")
            if self.rank == n:
                study.drop(f"logged-{n}")
            self.together(f"run-dropped-{n}")
            if self.rank == (n + 1) % self.of:
                self.expect("run", study.run(f"logged-{n}")["ran"] == [f"log-{n}"], "a dropped result was not made again")
                self.expect("run", study.read(f"logged-{n}") == b"%d\n" % n, "a dropped result did not come back")
        self.together("run-end")
        return f"{count} commands, each run once, by {counts}"

    def jobs(self, study):
        """Machine 0 submits to a pretended Slurm. Machine 1 adds work, and the last one collects it all."""
        tools, jobs, go = (self.directory / name for name in ("slurm", "jobs", "go"))
        if self.rank == 0:
            for folder in (tools, jobs):
                folder.mkdir()
            for name, script in SLURM.items():
                (tools / name).write_text("#!/bin/sh\n" + script.format(jobs=f"'{jobs}'") + "\n")
                (tools / name).chmod(0o755)
            study.template("wait", ["sh", "-c", f"while [ ! -e '{go}' ]; do sleep 0.05; done; echo {{n:value}} > {{o}}"],
                           outputs=["o"])
            for n in range(2):
                study.use("wait", name=f"job-{n}", inputs={"n": n}, outputs={"o": f"from-job-{n}"})
        self.together("jobs-start")
        with mock.patch.dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"):
            if any(Path(shutil.which(name)).parent != tools for name in SLURM):
                raise SystemExit("The real Slurm commands are in the way, so this check stops")
            pool = study.submit("from-job-0", cores=1, memory=100, minutes=5)["pool"] if self.rank == 0 else None
            pool = self.together("jobs-submitted", pool)[0]
            added = study.add(pool, "from-job-1")["batch"] if self.rank == 1 else None
            added = self.together("jobs-added", added)[1]
            if self.rank == 0:
                go.touch()
            self.together("jobs-go")
            if self.rank == self.of - 1:
                deadline = time.monotonic() + WAIT
                while (report := study.collect(pool)[pool])["running"] and time.monotonic() < deadline:
                    time.sleep(0.2)
                ran = report["ran"], report["additions"][added]["ran"]
                self.expect("jobs", ran == (["job-0"], ["job-1"]), f"collected {report}")
            self.together("jobs-done")
            self.expect("jobs", [study.read(f"from-job-{n}") for n in range(2)] == [b"0\n", b"1\n"], "a result is wrong")
            self.expect("jobs", study.collect() == {}, "something is left to collect")
            self.together("jobs-end")
        return "submitted, extended and collected on different machines"

    def take_over(self, study):
        """Machine 0 is lost while it changes pools."""
        lost = self.child("hold the pools") if self.rank == 0 else None
        self.together("take-over-held")
        if self.rank == 1:
            with mock.patch.object(batches, "LOCK_TIMEOUT", 1):
                try:
                    study.clean()
                    self.expect("take-over", False, "two machines changed pools at the same time")
                except praxic.Error as exc:
                    self.expect("take-over", "praxic take-over" in str(exc), str(exc))
                    study.take_over(str(exc).split()[-1])
                study.clean()
        self.together("take-over-done")
        if lost:
            self.after(lost, "take-over", "Someone confirmed that this process had stopped")
        self.together("take-over-woke")
        self.expect("take-over", "too-late" not in study.names(), "a lost machine still changed the study")
        return "a lost machine did not hold up the others, and changed nothing when it woke"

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


def child(act, root, name):
    """Runs in its own process. ``name`` is the machine that it simulates, or None."""
    link = os.link

    def at_link(source, target, **options):
        if not Path(target).name.isdigit():
            return link(source, target, **options)
        if act == "die after the link":
            link(source, target, **options)
        if act.startswith("die"):
            os.kill(os.getpid(), signal.SIGKILL)
        os.link = link
        stop()
        return link(source, target, **options)

    def stop():
        print("ready", flush=True)
        os.kill(os.getpid(), signal.SIGSTOP)

    if act == "sleep in a change":  # Others on this machine shall not wait for it.
        Changes.lock = lambda *_, **options: nullcontext()
    with on(name) if name else nullcontext(), praxic.open_study(root) as study:
        if act == "hold the pools":
            with study.batches.lock():
                stop()
                study.value("too-late", 1)
            return
        with study.edit():
            for value in ("asleep",) if act == "sleep in a change" else ("dying", "dying-too"):
                study.value(value, os.getpid())
            os.link = at_link


def filesystem(directory):
    """What this machine knows about the filesystem, for the report."""
    best = ""
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = line.split()[4]
        if (str(directory) + "/").startswith(mount.rstrip("/") + "/") and len(mount) >= len(best.split(" ")[0]):
            fields, _, source = line.partition(" - ")
            best = f"{mount} {source.split()[0]} {fields.split()[5]},{source.split()[2]}"
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="a new directory on the shared filesystem, the same everywhere")
    parser.add_argument("--rank", type=int, default=os.environ.get("SLURM_PROCID"), help="number of this machine")
    parser.add_argument("--of", type=int, default=os.environ.get("SLURM_NTASKS"), help="how many machines")
    parser.add_argument("--rounds", type=int, default=100, help="how many changes each machine makes (default 100)")
    parser.add_argument("--simulate", action="store_true",
                        help="only try out this script, with several processes on one computer")
    parser.add_argument("--any-user", action="store_true",
                        help="let every user write in the directory, if the machines run as different users")
    args = parser.parse_args()
    args.rank, args.of = (None if n is None else int(n) for n in (args.rank, args.of))
    if args.rank is None or args.of is None or not 0 <= args.rank < args.of or args.of < 2:
        parser.error("start this with srun on at least two nodes, or give --rank and --of")
    for name in [name for name in os.environ if name.startswith(("SLURM_", "SBATCH_"))]:
        del os.environ[name]  # Nothing here belongs to the job in which this runs.
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.any_user:
        os.umask(0)
    args.directory.mkdir(parents=True, exist_ok=True)
    node = Node(args.directory.resolve(), args.rank, args.of, args.simulate)
    if (node.directory / f"ready-{node.rank}").exists():
        parser.error(f"{node.directory} was used before. Give a new directory")
    with on(f"node-{node.rank}") if args.simulate else nullcontext():
        return check_all(node, args.rounds)


def check_all(node, rounds):
    everyone = node.together("ready", {
        "host": platform.node(), "boot": machine.BOOT, "local": machine.local_disk(str(node.directory)),
        "filesystem": filesystem(node.directory), "user": os.getuid(), "kernel": platform.release(),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version})
    if node.rank == 0:
        for one in everyone:
            print(", ".join(f"{key} {value}" for key, value in one.items() if key not in ("boot", "local")), flush=True)
    if len({one["boot"] for one in everyone}) < node.of:
        raise SystemExit("Some of these run on the same machine, so this would show nothing. Use one task per node")
    if any(one["local"] for one in everyone):
        raise SystemExit("This directory is on a local disk of a machine. Use the shared filesystem")
    if node.rank == 0:
        praxic.open_study(node.directory / "study", create=True).close()
    node.together("created")
    with praxic.open_study(node.directory / "study") as study:
        for name, check in (("links", lambda: node.links(rounds * 5)),
                            ("folders", node.folders),
                            ("locks", node.locks),
                            ("edits", lambda: node.edits(study, rounds)),
                            ("late", lambda: node.late(study, max(150, rounds))),
                            ("killed", lambda: node.killed(study, 6)),
                            ("reader", lambda: node.reader(study, rounds)),
                            ("claim", lambda: node.claim(study, rounds)),
                            ("run", lambda: node.run(study, max(node.of, rounds // 5))),
                            ("jobs", lambda: node.jobs(study)),
                            ("take-over", lambda: node.take_over(study)),
                            ("delay", lambda: node.delay(study, 20))):
            found = check()
            if node.rank == 0:
                print(f"{name}: {found}", flush=True)
        report = study.verify()
        node.expect("verify", report["intact"] and not report.get("missing_changes"), report)
    failures = [f for ones in node.together("end", node.failed) for f in ones]
    unclear = sorted({u for ones in node.together("end-unclear", node.unclear) for u in ones})
    if node.rank == 0:
        hosts = ", ".join(one["host"] for one in everyone)
        print(f"{'FAILED' if failures else 'INCONCLUSIVE' if unclear else 'OK'} on {hosts}",
              *failures, *unclear, sep="\n  ")
    return 1 if failures else 2 if unclear else 0


if __name__ == "__main__":
    raise SystemExit(main())

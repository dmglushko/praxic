"""Check on two or more real machines what Praxic needs from a shared filesystem.

The other tests simulate machines on one computer. They cannot show how a network
filesystem behaves between nodes. Run this from a checkout of Praxic, once per node and at about
the same time, as one user. The directory must be new or empty, on the filesystem that will hold
your studies, and a different one each time. On a cluster, both of these runs are needed, because login
nodes often mount the filesystem in another way than compute nodes, and agents work on both.

1. Two compute nodes:

    srun -N2 --ntasks-per-node=1 python3 -B -m tests.two_nodes /shared/new-directory-1

2. A login node and a compute node. Start the first line on the login node, and the second one in another
   terminal while the first one waits:

    python3 -B -m tests.two_nodes /shared/new-directory-2 --rank 0 --of 2
    srun -N1 -n1 python3 -B -m tests.two_nodes /shared/new-directory-2 --rank 1 --of 2

Without Slurm, start it on every machine like the login node, with numbers from 0.

It takes a few minutes, writes only into that directory, and in the end says how to delete it. It
submits nothing: small replacements for the Slurm commands are the only ones that it can find.
It stops at the first thing that fails. Exit codes: 0 if everything held, 1 if something failed, 2 if in
some check the machines hardly met, so it showed nothing. The checks are:

 1. links     Of all machines that link the same name, exactly one succeeds. Praxic relies on this.
              All of them looked for the name before, so they may remember that it was free.
 2. folders   A link into another folder is a second name of the same file, and no symbolic link.
 3. locks     Whether file locks work between machines. Only for information, Praxic does not need them.
 4. upgrade   Machines that make the first change to an older study at once all keep their change.
 5. edits     No change of any machine is lost, and nobody ever reads half of a change.
 6. late      Two writers that are suspended in the middle of a change cannot undo what others did since.
 7. killed    A writer that is killed right after its link has saved its whole change, or before it nothing.
 8. reader    A study that stays open can be read all the time while others change it and clean up.
 9. open      Cleaning up works while machines still read the deleted copy. They get its bytes or an error.
10. claim     Only one machine at a time changes pools, also right after another one gave them back.
11. run       Two machines that run the same command at once run it once. A dropped result comes back elsewhere.
12. submit    Two machines that submit the same work at once start one job.
13. jobs      A pool that one machine submits can be extended and collected by another one.
14. joined    A tagged decision waits on an installed adapter. Another machine follows it and imports the result.
15. take-over After a person confirmed that a machine is lost, others go on, and it can do nothing when it wakes.
16. deletion  The same for a machine that was not lost, but in the middle of deleting. Nothing is deleted then.
17. delay     How long a change takes to show up elsewhere. Only a measurement.
"""

import argparse
import ctypes
import errno
import fcntl
import json
import os
import platform
import random
import select
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path
from unittest import mock

import praxic
from praxic import machine
from praxic.graph.changes import PATIENCE, Changes
from praxic.store import digest
from praxic.workflow import batches
from tests.helpers import downgrade
from tests.machines import finish_decision, install_adapter, on, waiting_decision

WAIT = 600  # seconds, for the others or for anything that is repeated until it succeeds
REPEAT = "Nothing of this change was saved"
SOURCE = Path(__file__).resolve().parents[1]
# Pretends to be every Slurm command. A job is a process on the machine that submitted it.
SLURM = """#!{python} -IS
import os, subprocess, sys, time
name, jobs, first = os.path.basename(sys.argv[0]), {jobs!r}, {first}
def listing():
    start, retries = time.monotonic(), 0
    while True:
        try:
            names = os.listdir(jobs)
            break
        except OSError:
            if time.monotonic() - start >= {patience}:
                raise
            retries += 1
            time.sleep(0.02)
    if retries:
        with open(os.path.join(os.path.dirname(sys.argv[0]), "retries"), "a") as log:
            print(retries, time.monotonic() - start, file=log)
    return names
if name == "scontrol":
    print("ClusterName = only-a-test")
elif name == "sbatch":
    number = first + sum(first <= int(job) < first + 10**6 for job in listing())
    os.mkdir(os.path.join(jobs, str(number)))
    done = os.path.join(jobs, str(number), "done")
    with open(os.path.join(jobs, str(number), "name"), "w") as out:
        out.write(next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--job-name=")))
    subprocess.Popen(["sh", "-c", 'sh "$0" > "$1/log" 2>&1; echo > "$1/done"', sys.argv[-1], os.path.dirname(done)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(number)
elif name in ("squeue", "sacct"):
    for job in listing():
        if os.path.exists(os.path.join(jobs, job, "done")) == (name == "sacct"):
            try:
                with open(os.path.join(jobs, job, "name")) as label:
                    title = label.read()
            except FileNotFoundError:
                continue
            print(job + ("|" + title + "|COMPLETED" if name == "sacct" else " RUNNING " + title))
else:
    sys.exit(name + " is not available in this test")
"""
COMMANDS = "sbatch", "squeue", "sacct", "scancel", "scontrol", "srun", "salloc", "sinfo", "sacctmgr"
NEEDED = "sh", "sleep"  # besides Python, everything that this test runs


class Node:
    def __init__(self, directory, rank, of, simulate):
        self.directory, self.rank, self.of, self.simulate = directory, rank, of, simulate
        self.unclear, self.children = [], []
        self.retries, self.waited, self.longest = 0, 0.0, 0.0
        self.locking = False  # whether lockf works between machines
        self.go = directory / "go"  # what pretended jobs wait for

    def prepare(self):
        """See only our own commands from now on, and keep everything in the directory."""
        tools, temporary, jobs = (self.directory / name for name in (f"tools-{self.rank}", f"temporary-{self.rank}", "jobs"))
        found = {name: shutil.which(name) for name in NEEDED}
        for folder in (tools, temporary):
            folder.mkdir()
        jobs.mkdir(exist_ok=True)
        for name, path in found.items():
            (tools / name).symlink_to(path)
        for name in COMMANDS:
            (tools / name).write_text(SLURM.format(python=sys.executable, jobs=str(jobs),
                                                   first=(self.rank + 1) * 10**6, patience=PATIENCE))
            (tools / name).chmod(0o755)
        for name in [name for name in os.environ if name.startswith(("SLURM", "SBATCH", "SRUN", "SQUEUE", "SACCT"))]:
            del os.environ[name]  # Nothing here belongs to the job in which this runs.
        os.environ.update(PATH=str(tools), TMPDIR=str(temporary), PYTHONDONTWRITEBYTECODE="1")
        install_adapter(tools)
        os.environ["PRAXIC_MACHINES"] = str(tools)
        tempfile.tempdir = str(temporary)

    def end(self):
        """Leave no process behind, whatever happened."""
        for process in self.children:
            process.kill()  # This also ends a suspended one.
            process.communicate()
        with suppress(OSError):
            self.go.touch()
            self.tell("stopped")

    def report_retries(self):
        log = self.directory / f"tools-{self.rank}" / "retries"
        if self.present(log):
            for line in self.read(log).splitlines():
                count, elapsed = line.split()
                self.retries += int(count)
                self.waited += float(elapsed)
                self.longest = max(self.longest, float(elapsed))
        print(f"Machine {self.rank} retried its own reads {self.retries} times, "
              f"waited {self.waited:.4f} s in all, at most {self.longest:.4f} s for one read", flush=True)

    def read(self, path, get=Path.read_text):
        """Retry the test's own reads of files that should be visible. Never retry a Praxic call here."""
        start = time.monotonic()
        retried = False
        try:
            while True:
                try:
                    value = get(path)
                    if value == "" or value == b"":
                        raise OSError(f"{path} was empty")
                    return value
                except (OSError, ValueError):
                    if time.monotonic() - start >= PATIENCE:
                        raise
                    retried = True
                    self.retries += 1
                    machine.look_again(path.parent)
                    time.sleep(0.02)
        finally:
            if retried:
                elapsed = time.monotonic() - start
                self.waited += elapsed
                self.longest = max(self.longest, elapsed)

    def present(self, path):
        # A signal may not have been sent yet. Ordinary waiting is not a read failure.
        def exists(p):
            try:
                p.stat()
                return True
            except FileNotFoundError:
                return False

        return self.read(path, exists)

    def tries(self, check):
        """For a loop that has to come to its end."""
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            yield
        raise SystemExit(f"{check}: this did not succeed in {WAIT} s")

    def met(self, check, mine):
        """``mine`` are the turns that this machine got. If they hardly alternate, there was no race."""
        turns = sorted((turn, rank) for rank, own in enumerate(self.together(f"{check}-turns", mine)) for turn in own)
        changes = sum(a[1] != b[1] for a, b in zip(turns, turns[1:]))
        if changes < len(turns) // 10:
            self.unclear.append(f"{check}: the machines took turns only {changes} times in {len(turns)}, so they hardly "
                                "met. Use more --rounds")
        return f"took turns {changes} times"

    @contextmanager
    def at_once(self, name, statement):
        """Whoever is about to save the first change with this statement waits for the others, so all try at once.

        Yields a list that is not empty afterwards if all of them tried to save it under the same number.
        """
        add, tried, same = Changes.add, [], []

        def wait(files, number, change, **options):
            if not tried and any(sql.startswith(statement) for sql, _ in change["sql"]):
                tried.append(number)
                self.tell(f"{name}-tries", number)
                end = time.monotonic() + 30
                paths = [self.directory / f"{name}-tries-{rank}" for rank in range(self.of)]
                while not (there := all(self.present(path) for path in paths)) and time.monotonic() < end:
                    machine.look_again(self.directory)
                    time.sleep(0.001)
                if there and {self.hear(f"{name}-tries", rank) for rank in range(self.of)} == {number}:
                    same.append(number)
            return add(files, number, change, **options)

        with mock.patch.object(Changes, "add", wait):
            yield same

    def raced(self, check, times, count):
        """Whether the machines really tried the same thing at once. That others won now and then does not show it."""
        times = min(self.together(f"{check}-raced", times))
        if times < (count + 1) // 2:
            self.unclear.append(f"{check}: all machines tried the same at once in only {times} of {count} rounds")
        return f"tried by all machines at once {times} times"

    def tell(self, what, value=None):
        """Leave a file for the others. They see it as a whole or not at all."""
        temp = self.directory / f".{what}-{self.rank}"
        temp.write_text(json.dumps(value))
        os.replace(temp, self.directory / f"{what}-{self.rank}")

    def hear(self, what, rank):
        path = self.directory / f"{what}-{rank}"
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            if self.present(path) or self.present(self.directory / f"stopped-{rank}"):
                try:
                    return self.read(path, lambda p: json.loads(p.read_bytes()))
                except FileNotFoundError:
                    if not self.present(self.directory / f"stopped-{rank}"):
                        raise
                    raise SystemExit(f"Machine {rank} stopped before it said {what}. See what it printed") from None
            machine.look_again(self.directory)
            time.sleep(0.01)
        raise SystemExit(f"Waited {WAIT} s for machine {rank} to say {what}. Is it running?")

    def together(self, what, value=None):
        """Wait until all machines are here. Returns what each of them said."""
        self.tell(what, value)
        return [self.hear(what, rank) for rank in range(self.of)]

    def expect(self, check, true, message):
        """Stop at the first thing that is wrong. What comes after it means little, and could be a lot."""
        if not true:
            message = str(message)
            raise SystemExit(f"FAILED {check}: {message[:2000]}{' and so on' * (len(message) > 2000)}")

    def child(self, act):
        """Do something in a process that this one can suspend or lose. It says one line when it is there."""
        name = f"node-{self.rank}" if self.simulate else None
        code = f"import tests.two_nodes as t; t.child({act!r}, {str(self.directory / 'study')!r}, {name!r})"
        process = subprocess.Popen([sys.executable, "-B", "-c", code], cwd=SOURCE, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.children.append(process)
        if not select.select([process.stdout], [], [], WAIT)[0]:
            raise SystemExit(f"A process that should {act} did not get there in {WAIT} s")
        if not process.stdout.readline() and not act.startswith("die"):
            raise SystemExit(f"A process that should {act} failed: {process.communicate()[1][-1500:]}")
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
                    self.expect("links", not self.present(folder / str(name)), f"{name} is there too early")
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
        self.expect("links", all(self.read(folder / str(n)) == str(rank) for rank, w in enumerate(everyone) for n in w),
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
            files = [self.read(path, Path.lstat) for path in paths]
            self.expect("folders", all(stat.S_ISREG(f.st_mode) for f in files) and os.path.samestat(*files),
                        f"{paths[1]} is not another name of the same file")
        return "links between folders are real hard links"

    def locks(self):
        """Machine 0 holds each lock while the others ask for it."""
        path, found = self.directory / "lock", {}
        if self.rank == 0:
            path.touch()
        self.together("locks-start")
        with self.read(path, lambda p: p.open("r+b")) as file:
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
                            with suppress(OSError):
                                lock(file, fcntl.LOCK_UN)
                    self.together(f"locks-{name}-{turn}")
                if self.rank == 0:
                    with suppress(OSError):
                        lock(file, fcntl.LOCK_UN)
        said = self.together("locks-done", found)
        works = {name: (said[0][name], said[1][name]) == ("granted", "busy") for name in found}
        self.locking = works["lockf"]
        return "; ".join(f"{name}: " + ("works between machines" if works[name] else
                                        f"the first got '{said[0][name]}', the second '{said[1][name]}'")
                         for name in found) + " (not needed)"

    def upgrade(self, rounds):
        """Everyone makes the first change to the same older study."""
        add, asked = Changes.add_base, []

        def counted(files, *args):
            """Wait a moment for the others, so that all try this at once."""
            name = files.home.parent.name
            asked.append(name)
            self.tell(f"{name}-asked")
            end = time.monotonic() + 0.5
            while time.monotonic() < end and not all(
                    self.present(self.directory / f"{name}-asked-{r}") for r in range(self.of)):
                machine.look_again(self.directory)
                time.sleep(0.001)
            return add(files, *args)

        for n in range(rounds):
            root = self.directory / f"older-{n}"
            if self.rank == 0:
                with praxic.open_study(root, create=True) as study:
                    study.value("count", 0)
                    study.tag("counted", "count")
                    downgrade(study, 12)
            self.together(f"upgrade-{n}")
            with praxic.open_study(root) as study, mock.patch.object(Changes, "add_base", counted):
                self.expect("upgrade", study.records.version == 12, "this was no older study")
                self.together(f"upgrade-{n}-open")
                for _ in self.tries("upgrade"):
                    try:
                        with study.edit():
                            study.value("count", int(study.read("count")) + 1)
                        break
                    except praxic.Error as exc:
                        self.expect("upgrade", REPEAT in str(exc), str(exc))
            self.together(f"upgrade-{n}-done")
            with praxic.open_study(root) as study:
                self.expect("upgrade", "counted" in study.tags(), "lost a tag")
                count = int(study.read("count"))
                self.expect("upgrade", count == self.of, f"{self.of} machines counted to {count}")
        asked = self.together("upgrade-asked", asked)
        raced = sum(all(f"older-{n}" in names for names in asked) for n in range(rounds))
        if not raced and not self.locking:
            self.unclear.append("upgrade: the machines never upgraded a study at the same time. Use more --rounds")
        return (f"{rounds} studies, {raced} of them upgraded by all machines at the same time"
                + (". The file locks here let only one do that" if self.locking else ""))

    def edits(self, study, count):
        """Everyone adds names, and moves two values together."""
        if self.rank == 0:
            with study.edit():
                study.value("left", 0)
                study.value("right", 0)
        self.together("edits-start")
        add, slower = Changes.add, []

        def counted(files, number, *args, **options):
            saved, problem = add(files, number, *args, **options)
            if not saved:
                slower.append(number)
            return saved, problem

        with mock.patch.object(Changes, "add", counted):
            turns = self._edits(study, count)
        slower = self.together("edits-done", len(slower))
        with praxic.open_study(study.root) as fresh:
            names = set(fresh.names())
            lost = [f"{r}-{n}" for r in range(self.of) for n in range(count) if f"value-{r}-{n}" not in names]
            total = int(fresh.read("left")), int(fresh.read("right"))
        self.expect("edits", not lost, f"lost {lost}")
        self.expect("edits", total == (self.of * count,) * 2, f"counted to {total}, not {self.of * count}")
        if not any(slower):
            self.unclear.append("edits: no machine ever tried to use a number that another one had just taken. "
                                "Use more --rounds")
        return (f"{self.of} machines, {count} changes of each kind, {self.met('edits', turns)}, "
                f"another one was faster {slower} times")

    def _edits(self, study, count):
        seen, turns = 0, []
        for n in range(count):
            time.sleep(0.02 * random.random())
            study.value(f"value-{self.rank}-{n}", n)
            for _ in self.tries("edits"):
                try:
                    with study.edit():
                        both = int(study.read("left")), int(study.read("right"))
                        study.value("left", both[0] + 1)
                        study.value("right", both[1] + 1)
                    break
                except praxic.Error as exc:
                    self.expect("edits", REPEAT in str(exc), str(exc))
            self.expect("edits", both[0] == both[1] and both[0] >= seen, f"read {both} after {seen}")
            seen = both[0]
            turns.append(seen)
        return turns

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
        reads, versions = 0, []  # what the others read, without repetitions
        if self.rank == 0:
            for n in range(1, count):
                study.value("read-me", str(n % 10) * 100)
                time.sleep(0.01)
                if n % 5 == 0:
                    study.clean()
            path.touch()
        else:
            study.names()
            for _ in self.tries("reader"):
                if self.present(path):
                    break
                try:
                    data = study.read("read-me")
                    self.expect("reader", len(set(data)) == 1 and len(data) == 100, f"read {data}")
                    reads += 1
                    if [data] != versions[-1:]:
                        versions.append(data)
                except praxic.Error as exc:
                    self.expect("reader", False, str(exc))
                    break
        reads, versions = zip(*self.together("reader-done", (reads, len(versions))))
        if min(versions[1:]) < count // 10:
            self.unclear.append(f"reader: the others only saw {versions[1:]} of {count} contents. Use more --rounds")
        return f"{count} changes with {count // 5} cleanups, meanwhile read {reads[1:]} times and saw {versions[1:]} contents"

    def open(self, study):
        """Every machine reads a stored copy while machine 1 deletes it."""
        size, kept = 4 << 20, 0
        if self.rank == 0:
            study.value("large-copy", "old " * (size // 4))
        self.together("open-start")
        key = study.digest_of(study.data("large-copy"))
        path = study.blobs.path(key)
        with self.read(path, lambda p: p.open("rb")) as source:
            start = self.read(path, lambda _: os.pread(source.fileno(), 100, 0))
            self.together("open-reading")
            if self.rank == 1:
                study.value("large-copy", "new")
                study.clean()
                self.expect("open", not study.blobs.has(key, sure=True), "the copy was not deleted")
            self.together("open-deleted")
            try:
                # Always read the original descriptor, even after a transient error.
                def finish(_):
                    data = bytearray(start)
                    while part := os.pread(source.fileno(), size, len(data)):
                        data.extend(part)
                    return data

                data = self.read(path, finish)
                kept = digest(data) == key
                self.expect("open", kept, f"{len(data)} other bytes instead of those of the deleted copy")
            except OSError as exc:
                self.expect("open", exc.errno == errno.ESTALE, str(exc))
        self.together("open-closed")
        self.expect("open", study.read("large-copy") == b"new", "the new contents are wrong")
        kept = self.together("open-done", kept)
        return f"the copy was deleted, and machines could read it to the end: {kept}"

    def claim(self, study, count):
        """A counter in a plain file, which only stays right if one machine at a time changes it."""
        def count_now(path):
            text = path.read_text()
            self.expect("claim", text.isdecimal(), f"another writer left the counter at {text!r}")
            return int(text)

        counter = study.root / "counter"
        if self.rank == 0:
            counter.write_text("0")
        self.together("claim-start")
        busy, turns = 0, []
        for _ in self.tries("claim"):
            if len(turns) == count:
                break
            time.sleep(0.05 * random.random())
            study.records.refresh()
            busy += study.batches.state.claim() is not None
            try:
                with study.batches.lock():
                    # Opened anew after the claim, so the filesystem has to show the last content.
                    value = self.read(counter, count_now)
                    time.sleep(0.002)
                    with counter.open("w") as target:
                        target.write(str(value + 1))
                        target.flush()
                        os.fsync(target.fileno())
                turns.append(value)
            except praxic.Error as exc:
                self.expect("claim", "Busy" in str(exc) or REPEAT in str(exc), str(exc))
        waits = self.together("claim-done", busy)
        total = self.read(counter, count_now)
        self.expect("claim", total == self.of * count, f"counted to {total}, not {self.of * count}")
        if not any(waits):
            self.unclear.append("claim: no machine ever had to wait for another one. Use more --rounds")
        return f"counted to {total}, {self.met('claim', turns)}, had to wait {waits} times"

    def run(self, study, count):
        log = study.root / "log"
        if self.rank == 0:
            study.template("log", ["sh", "-c", f"echo {{n:value}} >> '{log}'; sleep 0.2; echo {{n:value}} > {{o}}"],
                           outputs=["o"])
            for n in range(count):
                study.use("log", name=f"log-{n}", inputs={"n": n}, outputs={"o": f"logged-{n}"})
        ran = raced = 0
        for n in range(count):
            self.together(f"run-{n}")
            with self.at_once(f"run-{n}", "INSERT INTO pool") as same:
                for _ in self.tries("run"):
                    try:
                        ran += len(study.run(f"logged-{n}")["ran"])
                        break
                    except praxic.Error as exc:
                        self.expect("run", any(word in str(exc) for word in ("Busy", "Manage it on", "still working")), str(exc))
                        time.sleep(0.05)
            raced += bool(same)
            self.expect("run", study.read(f"logged-{n}") == b"%d\n" % n, "the result is not there after the run")
        counts = self.together("run-done", ran)
        lines = self.read(log, lambda p: sorted(map(int, p.read_text().split())) or "")
        self.expect("run", lines == list(range(count)), f"the commands ran {lines}")
        raced = self.raced("run", raced, count)
        for n in range(self.of):
            self.together(f"run-drop-{n}")
            if self.rank == n:
                study.drop(f"logged-{n}")
            self.together(f"run-dropped-{n}")
            if self.rank == (n + 1) % self.of:
                self.expect("run", study.run(f"logged-{n}")["ran"] == [f"log-{n}"], "a dropped result was not made again")
                self.expect("run", study.read(f"logged-{n}") == b"%d\n" % n, "a dropped result did not come back")
        self.together("run-end")
        return f"{count} commands, {raced}, each run once, by {counts}"

    def submit(self, study, count):
        """Everyone submits the same work. Its command waits, so nobody can find it done."""
        if self.rank == 0:
            self.waiting(study, "submitted", range(count))
        self.together("submit-start")
        before, mine, raced = len(self.read(self.directory / "jobs", os.listdir)), 0, 0
        for n in range(count):
            self.together(f"submit-{n}")
            with self.at_once(f"submit-{n}", "INSERT INTO pool") as same:
                try:
                    mine += bool(study.submit(f"submitted-{n}", cores=1, memory=100, minutes=5)["pool"])
                except praxic.Error as exc:
                    self.expect("submit", any(word in str(exc) for word in ("Busy", "still", "uncertain", "Collect")), str(exc))
            raced += bool(same)
        mine = self.together("submit-done", mine)
        machine.look_again(self.directory / "jobs")
        started = len(self.read(self.directory / "jobs", os.listdir)) - before
        self.expect("submit", sum(mine) == started == count, f"{count} times the same work, but {started} jobs, by {mine}")
        raced = self.raced("submit", raced, count)
        self.together("submit-counted")
        if self.rank == 0:
            self.go.touch()
        self.together("submit-go")
        if self.rank == self.of - 1:
            self.collect(study, "submit")
        self.together("submit-collected")
        self.expect("submit", all(study.read(f"submitted-{n}") == b"%d\n" % n for n in range(count)), "a result is wrong")
        self.together("submit-end")
        if self.rank == 0:
            self.go.unlink()
        self.together("submit-over")
        return f"{count} times the same work, {raced}, one job each, by {mine}"

    def waiting(self, study, name, numbers):
        """Commands that end once ``go`` is there, or after a few minutes."""
        study.template("wait", ["sh", "-c", f"n=0; while [ ! -e '{self.go}' ] && [ $n -lt {WAIT * 5} ]; do sleep 0.2; "
                                "n=$((n+1)); done; echo {n:value} > {o}"], outputs=["o"])
        for n in numbers:
            study.use("wait", name=f"{name}-op-{n}", inputs={"n": n}, outputs={"o": f"{name}-{n}"})

    def collect(self, study, check):
        """Returns all reports, once no pool is left."""
        reports = {}
        for _ in self.tries(check):
            reports.update(study.collect())
            if not any(report["running"] for report in reports.values()) and not study.batches.active():
                return reports
            time.sleep(0.2)

    def jobs(self, study):
        """Machine 0 submits, machine 1 adds work, and the last one collects it all."""
        if self.rank == 0:
            self.waiting(study, "job", (100, 101))
        self.together("jobs-start")
        pool = study.submit("job-100", cores=1, memory=100, minutes=5)["pool"] if self.rank == 0 else None
        pool = self.together("jobs-submitted", pool)[0]
        added = study.add(pool, "job-101")["batch"] if self.rank == 1 else None
        added = self.together("jobs-added", added)[1]
        if self.rank == 0:
            self.go.touch()
        self.together("jobs-go")
        if self.rank == self.of - 1:
            report = self.collect(study, "jobs")[pool]
            ran = report["ran"], report["additions"][added]["ran"]
            self.expect("jobs", ran == (["job-op-100"], ["job-op-101"]), f"collected {report}")
        self.together("jobs-done")
        self.expect("jobs", [study.read(f"job-{n}") for n in (100, 101)] == [b"100\n", b"101\n"], "a result is wrong")
        self.expect("jobs", study.collect() == {}, "something is left to collect")
        self.together("jobs-end")
        return "submitted, extended and collected on different machines"

    def joined(self, study):
        gate, part = self.directory / "proceed", self.directory / "part"
        if self.rank == 0:
            waiting_decision(study, gate)
        self.together("waiting")
        if self.rank == 1:
            finish_decision(study, gate)
            study.extract(part, ["answer"])
        self.together("followed")
        with praxic.open_study(self.directory / f"mine-{self.rank}", create=True) as mine:
            mine.import_study(part, "sent")
            self.expect("joined", mine.read("sent/answer") == b"17" and "sent/chosen" in mine.tags(), mine.tags())
        self.together("joined")
        return "waited on an adapter, followed a decision and imported the chosen result"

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

    def deletion(self, study):
        """Machine 0 stops while it deletes the second of four copies. Machine 1 takes over by mistake."""
        names = [f"doomed-{n}" for n in range(4)]
        if self.rank == 0:
            study.template("doom", ["sh", "-c", "echo doomed {n:value} > {o}"], outputs=["o"])
            for n, name in enumerate(names):
                study.use("doom", name=f"doom-{n}", inputs={"n": n}, outputs={"o": name})
            study.run(*names)
        deleting = self.child("stop while deleting") if self.rank == 0 else None
        self.together("deletion-held")
        if self.rank == 1:
            claim = study.batches.state.claim()
            self.expect("deletion", claim and claim.get("deleting"), f"nobody is deleting: {claim}")
            study.take_over(claim["id"])
            deleted = study.verify()["deleted"]
            self.expect("deletion", not deleted, f"after the take-over {deleted} are still away")
        self.together("deletion-taken")
        if deleting:
            self.after(deleting, "deletion", "Someone confirmed that this process had stopped")
        self.together("deletion-woke")
        if self.rank == 1:
            study.clean()
        self.together("deletion-cleaned")
        try:
            self.expect("deletion", [study.read(n) for n in names] == [b"doomed %d\n" % n for n in range(4)],
                        "a result is wrong")
        except praxic.Error as exc:
            self.expect("deletion", False, str(exc))
        self.together("deletion-end")
        return "a machine that was taken over while it deleted copies deleted none"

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
    with suppress(OSError, AttributeError):
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # End with the process that started this one, even if suspended.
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
        if act == "stop while deleting":
            replace, moved = os.replace, []

            def stop_at_second(source, target):
                if "/aside/" in str(target):
                    moved.append(source)
                    if len(moved) == 2:
                        stop()
                replace(source, target)

            os.replace = stop_at_second
            study.drop(*[f"doomed-{n}" for n in range(4)])
            return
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
    directory, best = directory.resolve(), ""  # Links can lead to another mount.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = line.split()[4]
        if (str(directory) + "/").startswith(mount.rstrip("/") + "/") and len(mount) >= len(best.split(" ")[0]):
            fields, _, source = line.partition(" - ")
            best = f"{mount} {source.split()[0]} {fields.split()[5]},{source.split()[2]}"
    return f"{best}, for {directory}"


def used_before(node):
    """Whether there is anything that the others of this run cannot have made by now, such as a study."""
    others = [rank for rank in range(node.of) if rank != node.rank]
    expected = {"jobs", *(f"{name}-{rank}" for name in ("chosen", ".chosen", "tools", "temporary", "ready", ".ready")
                          for rank in others)}
    if not node.present(node.directory):
        return []
    return sorted(set(node.read(node.directory, os.listdir)) - (expected if node.rank else set()))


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
    directory = args.directory.absolute()
    node = Node(directory, args.rank, args.of, args.simulate)
    if found := used_before(node):
        parser.error(f"{directory} is not empty, it has {', '.join(found[:3])}. Give a new directory")
    if node.rank == 0:
        directory.mkdir(parents=True, exist_ok=True)
    else:
        # Machine 0 looks if the directory is new. Until then nobody writes there.
        print(f"Machine {node.rank} waits for machine 0", flush=True)
        node.hear("chosen", 0)
        if found := used_before(node):
            parser.error(f"{directory} was used before, it has {', '.join(found[:3])}. Give a new directory")

    def give_up(number, _):
        raise SystemExit(f"Stopped by {signal.Signals(number).name}" + (
            f", as this check took more than {3 * WAIT} s" if number == signal.SIGALRM else ""))

    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(number, give_up)
    try:
        node.prepare()
        if node.rank == 0:
            node.tell("chosen")
        with on(f"node-{node.rank}") if args.simulate else nullcontext():
            return check_all(node, args.rounds)
    finally:
        signal.alarm(0)
        node.end()
        node.report_retries()
        if node.rank == 0:
            print(f"Everything that this wrote is in {directory}. To delete it: rm -r {shlex.quote(str(directory))}", flush=True)


def check_all(node, rounds):
    everyone = node.together("ready", {
        "host": platform.node(), "boot": machine.BOOT, "local": machine.local_disk(str(node.directory)),
        "filesystem": node.read(node.directory, filesystem), "user": os.getuid(), "kernel": platform.release(),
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
                            ("upgrade", lambda: node.upgrade(max(5, rounds // 5))),
                            ("edits", lambda: node.edits(study, rounds)),
                            ("late", lambda: node.late(study, max(150, rounds))),
                            ("killed", lambda: node.killed(study, 6)),
                            ("reader", lambda: node.reader(study, rounds)),
                            ("open", lambda: node.open(study)),
                            ("claim", lambda: node.claim(study, rounds)),
                            ("run", lambda: node.run(study, max(node.of, 4, rounds // 5))),
                            ("submit", lambda: node.submit(study, max(4, rounds // 10))),
                            ("jobs", lambda: node.jobs(study)),
                            ("joined", lambda: node.joined(study)),
                            ("take-over", lambda: node.take_over(study)),
                            ("deletion", lambda: node.deletion(study)),
                            ("delay", lambda: node.delay(study, 20))):
            signal.alarm(3 * WAIT)
            found = check()
            if node.rank == 0:
                print(f"{name}: {found}", flush=True)
        report = study.verify()
        node.expect("verify", report["intact"] and report["data_complete"] and not report["deleted"]
                    and not report.get("missing_changes"), report)
    unclear = sorted({u for ones in node.together("end-unclear", node.unclear) for u in ones})
    if node.rank == 0:
        hosts = ", ".join(one["host"] for one in everyone)
        only = "ONLY SIMULATED on one computer, so this shows nothing about a filesystem: " if node.simulate else ""
        print(f"{only}{'INCONCLUSIVE' if unclear else 'OK'} on {hosts}", *unclear, sep="\n  ")
    return 2 if unclear else 0


if __name__ == "__main__":
    raise SystemExit(main())

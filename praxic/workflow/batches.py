"""The life of a batch, from reserving its operations to its final report.

This module knows nothing about the graph. ``Study`` decides what to run and
passes a function that imports the results of one batch and reports on it.
"""

import errno
import json
import os
import platform
import secrets
import shutil
import tempfile
import time
from collections import Counter
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import NamedTuple

from .. import machine
from ..graph.records import NeedsClaim, claimed, takeover
from ..store import Error, Unclear, block, hash_file
from . import engine, failures, slurm
from .pools import Pool, poll, submitting
from .state import State

LOCK_TIMEOUT = 2
FINISH_TIMEOUT = 60  # for a run that has results to import and nothing else to do


def _missing_pool(pool):
    return (f"Pool {pool.name} is missing its files and has no archive. Wait for the files or restore them. "
            "Only if the entire folder was moved or lost and you verified all its workers stopped, "
            f"use praxic collect {pool.name} --confirm-ended to release its operations")


def _aside(pool):
    return (f"verify that all its work stopped and use praxic collect {pool.name} --set-aside "
            "to release it without importing results")


def _restore(pool):
    return f"Retry when its files are visible, restore them, or {_aside(pool)}"


class Outdated(Exception):
    """The plan of a new pool may no longer hold, so look again and make another one."""


class Progress(NamedTuple):
    operations: dict
    unreadable: dict
    pools: dict
    pending: dict
    incompatible: list


class Batches:
    def __init__(self, home, records):
        self.home = Path(home)
        self.state = State(records)
        self.history = self.home / "history"
        # A caller that prints reports sets this, and calls ``acknowledge``
        # once they are out. Otherwise returning a report is delivery enough.
        self.defer = False
        self.locked = False
        self._delivered = []
        self._moved = []  # pools in the archive, which the records learn with the end of our claim
        self._asked = {}  # what Slurm told the last look, for the call with a claim that follows at once
        self._issues = {}  # {pool that cannot be read or judged from here: why}, while locked
        self._elsewhere = set()  # those of them that are local runs on another machine
        self._new = None  # the folder of the pool that we are starting

    def path(self, name):
        return self.home / "batches" / name

    def active(self):
        """All pools that are not archived. Those of an older format only show up until the first change."""
        return sorted(map(self.path, [*self.state.owners(), *self._old()]))

    def _old(self):
        """Pools of a study in an older format, which only the version that submitted them can collect."""
        if self.state.ready:
            return []
        try:
            listed = json.loads((self.home / "active-pools.json").read_bytes())
        except (FileNotFoundError, ValueError):
            listed = []
        return sorted({*listed, *(p.parent.name for p in self.path("").glob("*/manifest.json"))})

    def check_format(self):
        """The first change to a study in one file makes it current."""
        self.state.records.refresh()
        if self.state.records.in_changes:
            return
        unread = [p.name for p in (self.home / "unreported").glob("*")
                  if (self.history / p.name / "report.json").is_file()]
        if old := [*self._old(), *unread]:
            raise Error(f"An older version of Praxic still has work here: {', '.join(old)}. "
                        "Collect it with the version that submitted it before changing the study")
        for name, record in self.state.active().items():
            # That version would write its results where nobody looks any more.
            for process in filter(None, (record.owner, record.submitter)):
                if not machine.here(process, self.home) or machine.running(process) is not False:
                    raise Error(f"An older version of Praxic may still work on pool {name}, as process "
                                f"{process['pid']} on {process['host']}. Finish and collect it with that version "
                                "before changing the study")

    def check_host(self, name, owner):
        """A local run can only be judged and controlled where its processes are visible."""
        if owner and not machine.here(owner, self.home):
            where = owner["host"]
            same = (", which has the same name as this machine but is another one, a container, or this one before "
                    "its last restart") if where == platform.node() else ""
            raise Error(f"Cannot check local pool {name} from here. Manage it on {where}{same}. "
                        f"Use praxic status to inspect it. Only after verifying the run has "
                        f"stopped on {where}, use praxic collect {name} --confirm-ended")

    def _claim(self, key, *, wait):
        """Become the one process on any machine that changes pools and stored copies.

        The lock of this machine only decides between processes here. The claim is a
        change of the study, so two machines cannot both make it.
        """
        claim = {**engine._identity(self.home), "id": key,
                 "since": time.strftime("%Y-%m-%d %H:%M:%S")}
        deadline = time.monotonic() + (FINISH_TIMEOUT if wait else LOCK_TIMEOUT)
        while other := self.state.take(claim):
            if time.monotonic() >= deadline:
                raise Error(f"Busy: {claimed(other)} is updating batches in this study since {other['since']} "
                            f"by its clock. Nothing was changed. {takeover(other)}")
            while time.monotonic() < deadline and self.state.claim() == other:
                time.sleep(0.05)
                self.state.records.refresh(now=True)
        self.state.records.fence = key

    @block
    def lock(self, *, wait=False, only=None, confirmed=False):
        """Change pools or stored copies, as the only one on any machine."""
        records = self.state.records
        with records.files.lock("batches", timeout=LOCK_TIMEOUT, wait=wait):
            self.check_format()
            records.require_current()
            key = secrets.token_hex(4)
            try:
                self._claim(key, wait=wait)
                try:
                    self._prepare(only, confirmed)
                    self.locked = True
                    yield
                finally:
                    self._unclaim(key)
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    self._unclaim(key)  # An interrupt can come right before we did that.
                raise

    @block
    def looking(self):
        """Do the same without a claim, as long as there is nothing to change. Otherwise raises ``NeedsClaim``.

        Most polls of a running pool are like that. They then disturb nobody and leave nothing behind.
        """
        records = self.state.records
        self.check_format()
        records.refresh(now=True)
        self._asked.clear()
        try:
            records.only_look = True
            self._prepare(None, False)
            self.locked = True
            yield
        finally:
            records.only_look = self.locked = False

    def _unclaim(self, key):
        """Whatever was done is done, so this never raises. The next one with a claim can clear it up.

        If someone took the claim from us meanwhile, that was after our last change.
        """
        self.locked, self.state.records.fence = False, None
        moved, self._moved = self._moved, []
        with suppress(Error, OSError):
            self.state.give_back(key, moved)

    def _prepare(self, only, confirmed):
        """Finish what an interrupted client left, and find out which pools we cannot use."""
        self._issues.clear()
        self._elsewhere.clear()
        self._restore_copies()
        for name, owner in self.state.owners().items():
            # A collector can die between moving the folder and saying so.
            if (self.history / name).is_dir() and not self.path(name).exists():
                self.state.archive(name)
            elif not (confirmed and name == only):
                try:
                    self.check_host(name, owner)
                except Error as exc:
                    self._issues[self.path(name)] = str(exc)
                    self._elsewhere.add(self.path(name))
        for name, record in self.state.active().items():
            try:
                record = self._reconcile(self.path(name), record)
            except (slurm.NewReceipt, OSError) as exc:
                self._issues[self.path(name)] = f"Cannot check the job receipt for {name}. {exc}"
                continue
            if not (confirmed and name == only) and (problem := foreign(name, record)):
                self._issues[self.path(name)] = problem
                self._elsewhere.add(self.path(name))
                continue
            for batch, info in record.batches.items():
                if not info.admitted and only in (None, name):
                    self._recover_add(self.path(name), batch, info)

    def _reconcile(self, batch, record, *, finished=False):
        """Keep the last receipt and release the submitter together, even after an interrupt."""
        if record.owner:
            return record
        told = slurm.announced(batch)

        def changes(current):
            fields = slurm.receipt(batch, current, told)
            if current.submitter and (finished or (batch / "ended").exists() or (
                    machine.here(current.submitter, batch) and not submitting(current, batch))):
                fields["submitter"] = None
            return fields

        def work():
            current = self.state.active().get(batch.name)
            if current and (fields := changes(current)):
                self.state.update(batch.name, **fields)
                return current._replace(**fields)
            return current or record

        if not changes(record):
            return record
        return self.state.records.repeat(work, self.state.edit)

    @staticmethod
    def leftovers(folder):
        """Files that nobody has written to for a day, by the clock of the filesystem and not by ours."""
        if not (found := list(folder.glob(".new-*"))):
            return set()
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".now-") as probe:
            now = os.fstat(probe.fileno()).st_mtime
        old = set()
        for path in found:
            with suppress(FileNotFoundError):
                if now - path.stat().st_mtime > 86400:
                    old.add(path)
        return old

    def _restore_copies(self):
        """Bring back copies that a lost process had moved aside, see ``remove_copies``."""
        for folder in self._aside.glob("*"):
            self.still_ours()
            self._bring_back(folder)
        # A late machine may have renamed an open copy after its folder was removed.
        self._restore_open()

    def _restore_open(self, claim=None):
        for path in (self.home / "blobs").glob(f".aside-{claim or '*'}-*"):
            if claim is None:
                self.still_ours()
            self._restore(path, path.name.split("-", 2)[2])

    @property
    def _aside(self):
        return self.home / "aside"

    def _restore(self, path, name):
        """Publish the copy before removing its private name. Either step can be repeated."""
        target = self.home / "blobs" / name
        target.parent.mkdir(exist_ok=True)
        with suppress(FileNotFoundError):
            try:
                os.link(path, target)
            except FileExistsError:
                pass  # The same bytes have already come back.
            except PermissionError:
                # Linux can forbid linking another user's read-only file. Keep the
                # private name until the complete copy has its public name again.
                if path.parent == target.parent:
                    os.replace(path, target)
                    return
                fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".new-")
                try:
                    with os.fdopen(fd, "wb") as out, path.open("rb") as source:
                        shutil.copyfileobj(source, out)
                        os.fchmod(out.fileno(), 0o444)
                    if not name.startswith(".new-") and hash_file(temp) != name:
                        raise Error(f"The private copy has the wrong contents. Restore it from a backup or "
                                    f"remove {path} and run again")
                    os.replace(temp, target)
                finally:
                    Path(temp).unlink(missing_ok=True)
            path.unlink()

    def _bring_back(self, folder):
        """Whoever was lost may still move one more copy in here, so only an empty folder is removed."""
        def copies():
            return [path for path in folder.glob("*") if not path.name.startswith(".nfs")]  # deleted, but still open

        while True:
            for path in copies():
                self._restore(path, path.name)
            try:
                folder.rmdir()
            except OSError:
                if copies():
                    continue
            return

    def remove_copies(self, paths):
        """Delete stored copies that nobody needs in the state after ``state.deleting``. Returns their size.

        If a person wrongly said that we are gone, someone may need them again, and we may
        not see that yet. So they are only moved, until another change proves that the claim is ours.
        """
        folder, moved, freed = self._aside / self.state.records.fence, [], 0
        folder.mkdir(parents=True)
        try:
            for path in paths:
                self.still_ours()
                with suppress(FileNotFoundError):
                    size = path.stat().st_size
                    target = folder / path.name
                    try:
                        os.replace(path, target)
                    except OSError as exc:
                        if exc.errno != errno.EBUSY:
                            raise
                        # BeeGFS can only rename an open file within its folder. A link followed by
                        # unlink here would let a late unlink delete a copy that just came back.
                        target = path.with_name(f".aside-{folder.name}-{path.name}")
                        self.still_ours()
                        os.replace(path, target)
                    moved.append(target)
                    freed += size
            if moved:
                self.state.deleting(False)
            else:
                self.still_ours()  # Someone may have taken over, and removed the folder.
        except BaseException:
            self._bring_back(folder)
            self._restore_open(folder.name)
            raise
        for path in moved:
            path.unlink(missing_ok=True)
        with suppress(OSError):
            folder.rmdir()
        return freed

    def busy_elsewhere(self):
        """A process on another machine that changes pools now, or was lost while it did."""
        claim = self.state.claim()
        if not claim or machine.here(claim, self.home):
            return None
        return (f"{claimed(claim).capitalize()} is updating batches since {claim['since']} by its clock. "
                f"Until it finishes, only the graph can change. {takeover(claim)}")

    def take_over(self, key):
        """A person says that the process with this claim is gone. Praxic itself cannot know."""
        state = self.state
        claim = state.claim()
        if not claim or claim["id"] != key:
            raise Error(f"No process holds the claim {key!r}" + (
                f". Now {claimed(claim)} has {claim['id']}" if claim else ", so nothing is waiting for it"))
        if machine.here(claim, self.home) and machine.running(claim) is not False:
            raise Error(f"Cannot take over, because {claimed(claim)} is still running. Stop it or try again later")
        if not state.give_back(key):
            raise Error("That process has just finished. Try again")
        with suppress(Error), self.lock():
            pass  # This brings back copies that it was deleting. If we have to wait, someone else is doing so.
        return {"taken_over": key, "from": claim["host"], "pid": claim["pid"]}

    def wait_for_others(self):
        """Start nothing whose results could not be collected, because someone holds the claim and may be lost."""
        deadline = time.monotonic() + LOCK_TIMEOUT / 2
        while (claim := self.state.claim()) and claim["id"] != self.state.records.fence:
            if self.state.over(claim) or time.monotonic() > deadline:
                raise NeedsClaim  # Then the usual rules and messages apply.
            time.sleep(0.02)
            self.state.records.refresh(now=True)

    def still_ours(self):
        """Check right before changing files. The records check it with every change."""
        self.state.records.check_fence()

    def _recover_add(self, pool, name, batch):
        """A client died while it gave this batch to the workers. Its complete manifest is there."""
        try:
            self.admit(pool, engine.addition(pool, batch.number, batch.attempt), batch.number, recovering=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._issues[pool] = f"Pool {pool.name} needs attention: {exc}"

    def new_pool(self):
        """Where to write a new pool. What earlier attempts of the same call left there is not needed."""
        self._give_up()
        batch = engine.new_pool(self.home)
        if batch.name in self.state.owners() or batch.exists() or (self.history / batch.name).exists():
            raise Error(f"Pool name {batch.name} is already in use. Try again")
        return batch

    def created(self, batch):
        """Only a successful mkdir makes this folder ours to clean up."""
        self._new = batch, batch.stat()

    @block
    def starting(self):
        """If the block fails or is interrupted, its new pool holds up nobody, not even in this process."""
        self._new = None
        try:
            yield
        except BaseException as exc:
            self._give_up(exc)
            raise
        self._new = None

    def _give_up(self, exc=None):
        """Delete a new pool that is certainly not listed. If it is or may be, say that its launcher ended."""
        new, self._new = self._new, None
        if not new:
            return
        batch, created = new
        with suppress(Error, OSError):
            if not os.path.samestat(created, batch.stat()):
                return
            with suppress(OSError):
                (batch / "ended").touch()
            self.state.records.refresh(now=True)
            record = self.state.active().get(batch.name)
            if record and record.submitter:
                self._reconcile(batch, record, finished=True)
            elif not record and not isinstance(exc, Unclear):
                shutil.rmtree(batch, ignore_errors=True)

    def register(self, batch, operations, check, **pool):
        """List a new pool before its first worker or sbatch can start.

        This needs no claim. The change that reserves the operations decides who gets them, and
        nobody deletes copies while a pool is listed. ``check`` raises if that happened before.
        """
        def work():
            check()
            if batch.name in self.state.owners():
                self.state.drop_pool(batch.name)  # Someone found the folder and listed it from its files.
            if self.state.holders(set(operations)):
                raise Outdated  # The next look says who has them.
            self.state.add_pool(batch.name, **pool)
            self.state.add_batch(batch.name, batch.name, 0, operations, admitted=True)

        self.state.records.repeat(work, partial(self.state.edit, unclaimed=True))

    def progress(self):
        """Read published files only. A launcher may archive its batch as we look."""
        progress, unreadable, pools, pending = {}, {}, {}, {}
        incompatible = self._old()
        for name in incompatible:
            unreadable[name] = f"Pool {name} is from an older version of Praxic"
        for name, record in self.state.active().items():
            batch = self.path(name)
            try:
                parts = _parts(batch)
                view = Pool(batch, parts[batch], parts.departed, record).resolve()
                remote = view.owner and not machine.here(view.owner, self.home)
                active = view.running
                pools[batch.name] = dict(_state(batch, parts), running=active)
                if view.conflicts:
                    pools[batch.name]["worker_conflicts"] = list(view.conflicts.values())
                if remote:
                    pools[batch.name]["remote_host"] = view.owner["host"]
                elif view.problem or view.pending:
                    pools[batch.name]["unknown"] = view.unknown
                rows = view.rows
                if rows:
                    pools[batch.name]["workers"] = rows
                claims = _claims(parts, active)
                for folder, manifest in parts.items():
                    results = engine.results(folder, manifest)
                    states = _operations(folder, manifest, results, active, batch, claims[folder])
                    progress[folder.name] = states
                    # A published result can still await import. Once released
                    # the same name can already be in progress in a later batch.
                    known = record.batches.get(folder.name)
                    for name, state in states.items():
                        if (known is None or name in known.reserved) and state != "unfinished":
                            pending[name] = {"batch": folder.name, "state": state}
                    if rows and (waiting := slurm.waiting(manifest, states, rows)):
                        pools[batch.name].setdefault("waiting", {}).update(waiting)
            except FileNotFoundError as exc:
                if not (self.history / batch.name / "report.json").is_file():
                    unreadable[batch.name] = (f"Missing pool file: {exc}. Retry when visible"
                                              if batch.exists() else _missing_pool(batch))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                unreadable[batch.name] = str(exc)
                if isinstance(exc, engine.BatchFormatError):
                    incompatible.append(batch.name)
        return Progress(progress, unreadable, pools, pending, incompatible)

    # Start ------------------------------------------------------------------

    def refuse_overlap(self, operations):
        """An active batch owns its operations, also those that share a command."""
        held = self._held(operations)
        for batch, (pool, names) in held.items():
            parts = self._read(pool)
            folder = next(f for f in parts if f.name == batch)
            _check_publications(pool, folder, parts[folder])
            view = Pool(pool, parts[pool], parts.departed, self.state.active()[pool.name]).resolve()
            raise Error(f"Batch {batch} is still working on {', '.join(sorted(names))}. "
                        f"Collect {pool.name} later, or cancel it.{view.runner}")

    def _held(self, operations):
        """{batch: (pool, those of the operations that it holds)}"""
        held = {}
        for operation, (pool, batch) in self.state.holders(operations).items():
            held.setdefault(batch, (self.path(pool), set()))[1].add(operation)
        return dict(sorted(held.items()))

    def pool(self, name):
        pool = self.path(name)
        if name not in self.state.owners():
            raise Error(f"No active pool {name!r}. Use praxic submit for new work")
        return pool

    def open_pool(self, name):
        pool = self.pool(name)
        parts = self._read(pool)
        if (pool / "cancel").exists():
            raise Error(f"Pool {name} was cancelled. Collect it and submit again")
        if _state(pool, parts)["closed"]:
            raise Error(f"Pool {name} is closed. Use praxic submit for new work")
        record = self.state.active()[name]
        if submitting(record, pool):
            raise Error(f"Still submitting {name}. Retry add after submission")
        if "additions" not in parts[pool]:
            raise Error(f"An earlier version of Praxic started {name}, and its workers would not see additions of "
                        "this one. Use praxic submit for new work")
        view = Pool(pool, parts[pool], parts.departed, record)
        poll([view], self.state)
        view.require_known()
        if view.conflicts:
            raise Error(" ".join(view.conflicts.values()) + " Close the pool and collect it before submitting again")
        available = [dict(row, eligible=slot.eligible) for row, slot in zip(view.rows, view.slots)]
        if view.owner and view.slots[0].eligible:
            capacity = pool / "capacity.json"
            if capacity.exists():
                available = [json.loads(capacity.read_bytes())]
        if not any(row.get("eligible", True) for row in available):
            raise Error(f"No live or pending worker for {name}. Collect it and submit again")
        return pool, parts, available

    def check_add(self, root, parts, upstream, requested, tasks, twins):
        """Check dependencies even if an old cached value could bypass a pending fresh run."""
        proposed = {**{t["name"]: t for t in tasks}, **twins}
        for batch, (pool, both) in self._held(upstream).items():
            pool_parts = parts if pool == root else self._read(pool)
            folder = next(f for f in pool_parts if f.name == batch)
            manifest = pool_parts[folder]
            results = _check_publications(pool, folder, manifest)
            if pool == root and both == proposed.keys() and requested <= both:
                queued = {**manifest["tasks"], **manifest["twins"]}
                if all(_same_request(queued[n], proposed[n], results) for n in both):
                    return batch
                reason = "a different recipe, input or request"
            else:
                reason = "unfinished work"
            raise Error(f"Batch {batch} has {reason} for {', '.join(sorted(both))}. "
                        f"Wait for those operations to finish, then run praxic collect {pool.name} "
                        "before adding work that needs them")
        return None

    def _check_pool(self, pool):
        if pool in self._issues:
            raise Error(self._issues[pool])

    def close_pool(self, name):
        pool = self.pool(name)
        self._check_pool(pool)
        self.still_ours()
        try:
            parts = _parts(pool)
            number = parts.next_slot
            while not (closed := engine.close_slot(pool, number)):
                winner = engine.read_slot(pool, number)
                if not winner or "departed" not in winner:
                    closed = winner == {}
                    break
                number += 1
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Error(f"Pool {name} needs attention: {exc}") from None
        if not closed:
            raise Error(f"Cannot confirm closure of {name}. Retry praxic close {name}")
        return {"closed": name}

    def add(self, pool, folder, number, operations, attempt, check):
        """Reserve the operations of a complete batch, then offer it to the workers. ``check`` as in ``register``."""
        try:
            self.state.add_batch(pool.name, folder.name, number, operations, admitted=False, attempt=attempt, check=check)
        except Outdated:
            shutil.rmtree(folder.parent, ignore_errors=True)  # This attempt has a folder of its own.
            raise
        self.admit(pool, folder, number)

    def admit(self, pool, folder, number, *, recovering=False):
        self.still_ours()
        slot = engine.entry(pool, number)
        try:
            os.link(folder / "manifest.json", slot)
        except OSError as exc:
            try:
                if (os.path.samefile(folder / "manifest.json", slot)
                        or slot.read_bytes() == (folder / "manifest.json").read_bytes()):
                    self.state.admitted(folder.name)
                    return
                winner = engine.read_slot(pool, number)
                if winner and "departed" in winner:
                    self._withdraw(folder)
                    if recovering:
                        return
                    raise Error(f"A worker left {pool.name} during add. Retry add to check remaining capacity")
                closed = winner == {}
            except OSError:
                closed = False
            if not closed:
                self.still_ours()
                raise Error(f"Cannot confirm addition to {pool.name}: {exc}. "
                            f"Run praxic collect {pool.name} before retrying") from None
            self._withdraw(folder)
            if recovering:
                return
            raise Error(f"Pool {pool.name} closed during add. Use praxic submit for new work") from None
        self.state.admitted(folder.name)

    def _withdraw(self, folder):
        """The workers never got this batch."""
        self.state.drop_batch(folder.name)
        self._discard(folder)
        with suppress(OSError):
            folder.parent.rmdir()

    def submit(self, batch, slots, done, bring_in):
        """Start the workers of a pool that names us as its submitter. If this process dies, any client here can go on."""
        known = []
        try:
            return slurm.submit(batch, slots, known, self.state, self.state.active()[batch.name].cluster)
        except (Error, OSError) as exc:
            if known:
                raise Error(f"{exc}. Already submitted {', '.join(known)}. "
                            f"Run praxic collect {batch.name}") from None
            if not isinstance(exc, slurm._Rejected):
                raise
            # A definite refusal of the first request ends the entire allocation.
            # Keep the report and deliver the error now, before anyone else collects it.
            with self.lock(wait=True):
                done()
                self.state.update(batch.name, submitter=None)
                report = self._collect(bring_in, {batch: self._read(batch)})[batch.name]
            self.deliver(batch.name, _problems(batch.name, report))
            self.hand_over()
            raise Error(f"{exc}. See praxic collect {batch.name}") from None

    def cancel(self, name):
        batch, pools = self.path(name), self.state.active()
        if name not in pools:
            for pool, record in pools.items():
                if name in record.batches:
                    raise Error(f"{name} shares its workers. To stop the entire pool run praxic cancel {pool}")
            raise Error(f"There is no batch {name!r}")
        record = pools[name]
        self.check_host(name, record.owner)
        try:
            manifest = engine.load(batch)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if record.owner and not batch.exists():
                raise Error(_missing_pool(batch)) from None
            # The database knows enough to stop the workers.
            manifest = {"owner": record.owner} if record.owner else {"capacities": [{}] * max(1, len(record.jobs or ()))}
            damage = f"Cannot read the manifest ({exc})"
        else:
            damage = None
        if problem := foreign(name, record):
            if batch.exists():
                self.still_ours()
                engine.cancel(batch)
            raise Error(f"Cancellation marked for the workers, but its jobs cannot be cancelled from here. {problem}")
        self._check_pool(batch)
        view = Pool(batch, manifest, record=record)
        try:
            poll([view], self.state)
        except slurm.NewReceipt:
            raise
        except Error:
            pass  # Stop what we know about. The report says what is unclear.
        if not view.running:
            raise Error(f"Pool {name} has ended. Run praxic collect {name}")
        self.still_ours()
        if batch.exists():
            engine.cancel(batch)  # Workers also look for this themselves.
        if view.submitting:
            raise Error(f"Cancellation marked. Submission in progress, retry praxic cancel {name} after the reply")
        jobs = sorted({*view.jobs, *(view.ids if view.unchecked else ())})
        if jobs:
            # Even a failed poll may have outlasted the last submission reply.
            if problem := foreign(name, self._reconcile(batch, record)):
                raise Error(f"Cancellation marked. {problem}")
            try:
                slurm._call("scancel", *jobs)
            except Error as exc:
                raise Error(f"Cancellation marked for the workers, but {exc}. Retry praxic cancel {name}") from None
        report = {"cancelled": name}
        late = view.elsewhere and (
            f"{view.elsewhere} may still be submitting a job of this pool, and then cancels it itself. "
            f"If that machine was lost, run praxic cancel {name} again")
        if warnings := [w for w in (damage, late, view.unknown, self._unread_warning({name})) if w]:
            report["warnings"] = warnings
        return report

    # Collect ----------------------------------------------------------------

    def collect(self, bring_in, name=None, *, confirm_ended=False, set_aside=False):
        """Report on active batches, or on a named one even after it ended."""
        if name is None:
            batches = self._readable()
            reports = {**self._unread(), **self._collect(bring_in, batches)}
            if self._issues:  # Only now, so that one damaged pool cannot hold up the others.
                raise self._interrupted(reports, Error(". ".join(self._issues.values())))
        else:
            parent, _, suffix = name.rpartition(".")
            if parent and suffix.isdigit():
                full = self._collect_one(bring_in, parent, False)[parent]
                if name not in full.get("additions", {}):
                    raise Error(f"There is no batch {name!r}")
                part = full["additions"][name]
                reports = {name: {**part, "pool_running": full["running"], "closed": full["closed"],
                                  "job_ids": full["job_ids"], "jobs": full["jobs"]}}
                if "workers" in full:
                    reports[name]["workers"] = full["workers"]
                if "archive" in full:
                    reports[name]["archive"] = full["archive"]
                if any(batch != name for batch, _, _ in self._outstanding(parent, full)):
                    reports[name].setdefault("warnings", []).append(
                        f"Unread failures in other batches of this pool. Run praxic collect {parent}")
            else:
                reports = self._collect_one(bring_in, name, confirm_ended, set_aside)
            if warning := self._unread_warning({reports[name].get("pool", name)}):
                reports[name].setdefault("warnings", []).append(warning)
        for key, report in reports.items():
            summarize(report, pool_running=report.get("pool_running"))
            self.deliver(report.get("pool", key), _problems(key, report))
        return reports

    def settle(self, bring_in, operations=None):
        """Collect before new work. Stop if something needs attention, else return warnings."""
        unread, batches = self._unread(), self._readable()
        records = self.state.active()
        for pool in self._issues:
            if operations is None or operations & records[pool.name].reserved:
                self._check_pool(pool)
        if operations is not None:
            batches = {b: parts for b, parts in batches.items()
                       if any(operations.intersection(m["order"]) for m in parts.values())}
        reports = {**unread, **self._collect(bring_in, batches, automatic=True)}
        problems = {}
        for name, report in reports.items():
            pending = self._outstanding(name, report)
            if operations is not None:
                pending = {key for key in pending if key[1] in operations}
            if pending:
                problems[name] = pending
        if notices := _notices(reports, problems):
            for name, keys in problems.items():
                self.deliver(name, keys)
            raise Error(". ".join([*notices, "No new work started"]))
        warnings = [f"Batch {name}: {warning}" for name, r in reports.items() for warning in r.get("warnings", [])]
        # A run elsewhere is no problem for work that it does not hold.
        warnings.extend(issue for pool, issue in self._issues.items() if pool not in self._elsewhere)
        if operations is not None and (warning := self._unread_warning(set())):
            warnings.append(warning)
        return warnings

    def _unread_warning(self, selected):
        pending = [name for name in self.unreported() if name not in selected]
        if pending:
            return f"Unread failures in other batches: {', '.join(pending)}. Run praxic collect"
        return None

    def finish_local(self, batch, bring_in):
        """Import what a local worker did. Keep its logs with the report."""
        (batch / "ended").touch()
        return self._collect(bring_in, {batch: self._read(batch)})[batch.name]

    def _discard(self, batch):
        """A crash during recursive removal must not leave a partial active batch."""
        retired = self.home / "discard" / secrets.token_hex(12)
        retired.parent.mkdir(exist_ok=True)
        self.still_ours()
        batch.rename(retired)
        # The study lock also covers earlier, interrupted removals.
        for folder in retired.parent.iterdir():
            shutil.rmtree(folder)

    def check_name(self, name):
        """Whether someone can confirm that this pool ended. Changes nothing."""
        if name is None:
            raise Error("Name the batch whose submission you checked")
        parent, _, suffix = name.rpartition(".")
        if parent and suffix.isdigit():
            raise Error(f"Name the whole pool, {parent}")
        self._archived(name)

    def _archived(self, name):
        """Whether only a report is left of this pool. Raises if there is no such pool."""
        if not name or Path(name).name != name or name == "..":
            raise Error(f"Invalid batch name {name!r}")
        pool = self.path(name)
        if name in self.state.owners() or (pool / "manifest.json").is_file():
            return False
        if not pool.exists() and ((self.history / name).is_dir() or name in self.state.unread()):
            return True
        raise Error(f"There is no batch {name!r}")

    def _collect_one(self, bring_in, name, confirm_ended, set_aside=False):
        if self._archived(name):
            return {name: self._saved(name)}
        pool = self.path(name)
        if name not in self.state.owners():
            self._adopt(pool, confirmed=confirm_ended or set_aside)
        if confirm_ended or set_aside:
            if not pool.exists():
                return {name: self._release_missing(pool)}
            if set_aside:
                return {name: self._set_aside(pool)}
            self._refuse_live(pool)
        try:
            return self._collect(bring_in, {pool: self._read(pool)}, confirm_ended=confirm_ended)
        except (Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if not confirm_ended:
                raise
            raise Error(f"{exc}. If this stays so, {_aside(pool)}") from None

    def _adopt(self, pool, *, confirmed):
        """List a pool whose folder came back, from its files alone."""
        try:
            parts = _parts(pool)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Error(f"Cannot read the folder of {pool.name}, which holds no work in this study: {exc}. "
                        "Restore its files or move it out of .praxic/batches") from None
        owner = parts[pool].get("owner")
        try:
            batches = json.loads((pool / "imported.json").read_bytes())
        except (FileNotFoundError, ValueError):
            batches = {}
        told = slurm.announced(pool)

        def work():
            self.state.drop_pool(pool.name)  # It may have been archived before.
            self.state.add_pool(pool.name, owner=owner, jobs=None if owner else told.jobs,
                                request=told.request, outcomes=told.outcomes, cluster=told.cluster)
            for folder, manifest in parts.items():
                number = 0 if folder == pool else int(folder.name.rpartition(".")[2])
                saved = batches.get(folder.name, {})
                self.state.add_batch(pool.name, folder.name, number, manifest["order"], admitted=True,
                                     attempt=manifest.get("attempt"), reserve=saved.get("reserved"))
                if "report" in saved:
                    self.state.save_report(folder.name, saved["report"], ())

        self.state.records.repeat(work, self.state.edit)
        if not confirmed:
            self.check_host(pool.name, owner)

    def _release_missing(self, pool):
        """Only explicit confirmation of this exact pool can release a missing directory."""
        error = self._refuse_live(pool)
        # A cached negative lookup cannot distinguish a moved pool from a
        # temporarily invisible one. Exclusive creation reaches the server.
        try:
            pool.mkdir(parents=True)
            pool.rmdir()
        except OSError as exc:
            raise Error(f"Cannot confirm the absence of pool {pool.name}: {exc}. Retry when visible") from None
        return self._released(pool, "Missing pool confirmed ended", error)

    def _set_aside(self, pool):
        """The way out if a pool cannot be collected. Keep all its files, but let the work run again."""
        error = self._refuse_live(pool)
        # If the folder comes back, never import again what a newer result may have replaced.
        engine.save(pool / "imported.json", {
            name: {"reserved": sorted(batch.reserved), "report": self.state.report(name)}
            for name, batch in self.state.active()[pool.name].batches.items() if len(batch.reserved) < len(batch.operations)})
        kept = self.home / "set-aside" / pool.name
        kept.parent.mkdir(exist_ok=True)
        if kept.exists():
            kept = kept.with_name(f"{pool.name}-{secrets.token_hex(3)}")
        self.still_ours()
        pool.rename(kept)
        return self._released(pool, f"Pool set aside. Its files are in {kept.relative_to(self.home.parent)}. If they "
                                    f"can be read again, move the folder back to .praxic/batches/{pool.name} "
                                    f"and run praxic collect {pool.name} before running its work", error)

    def _refuse_live(self, pool):
        """Confirmation never overrides a job or worker we can see. Return any queue error."""
        record = self.state.active()[pool.name]
        if submitting(record, pool):
            raise Error(f"Another process is still submitting {pool.name}. Retry afterwards")
        problem, here = foreign(pool.name, record), slurm.cluster()
        # Another cluster uses the same numbers. But the name of a job says for certain whose it is.
        ids = set() if problem and here else set(record.jobs or ())
        queue = slurm.Scheduler(ids)
        prefix = slurm.job_name(pool, 0)
        named = {job for name, jobs in queue.names.items()
                 if name == prefix or name.startswith(prefix + "-") for job in jobs}
        live = queue.live.keys() & (named | ids)
        if queue.error:
            live |= slurm.active_jobs(pool).keys()
            live |= {j for j, state in queue.outcomes.items() if state.partition(" ")[0] not in slurm.ENDED}
        if live:
            raise Error(f"Pool {pool.name} still has active jobs: {', '.join(sorted(live))}")
        if queue.live.keys() - set().union(*queue.names.values()):
            raise Error(f"Cannot rule out active jobs for pool {pool.name}. Check squeue for job names")
        if record.owner and engine._alive_here(record.owner, self.home):
            raise Error(f"Pool {pool.name} still has active work. The run with PID {record.owner['pid']} on "
                        f"{record.owner['host']} is still active. Stop it or retry later")
        if sign := engine.seen_alive(pool):
            raise Error(f"Pool {pool.name} still has active work. {sign}. Stop it or retry later")
        return problem or queue.error

    def _released(self, pool, stopped, error):
        self.state.drop_pool(pool.name)
        self._issues.pop(pool, None)
        report = dict(pool=pool.name, running=False, missing_pool=True, operations={}, ran=[], reused=[],
                      failed={}, blocked=[], unfinished=[],
                      stopped=f"{stopped}. Released its operations with no results imported")
        if error:
            _warn_unchecked(report, error)
        return report

    def _read(self, pool):
        """The batches of a pool. Raises unless all that the workers were given are visible."""
        self._check_pool(pool)
        if pool.name not in self.state.owners():
            raise Error(f"No active pool {pool.name!r}. See praxic collect {pool.name}")
        batches = self.state.active()[pool.name].batches
        try:
            return _parts(pool, {name for name, batch in batches.items() if batch.admitted})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if moved := self._moved_away(pool):
                raise moved from None
            self._issues[pool] = (f"Pool {pool.name} needs attention: {exc}. {_restore(pool)}"
                                  if pool.exists() else _missing_pool(pool))
        raise Error(self._issues[pool])

    def _moved_away(self, pool):
        """An error if a process that was taken over right before archived this pool. The next call records that."""
        if not pool.exists() and (self.history / pool.name).is_dir():
            return Error(f"Pool {pool.name} has just moved to the archive. Try again")
        return None

    def _readable(self):
        """{pool: batches}. The others need attention, but hold up only their own operations."""
        batches = {}
        for pool in map(self.path, self.state.owners()):
            try:
                batches[pool] = self._read(pool)
            except Error:
                pass  # It is among the issues now.
        return batches

    def _collect(self, bring_in, batches, *, confirm_ended=False, automatic=False):
        records = self.state.active()
        for batch in batches:
            if automatic and submitting(records[batch.name], batch):
                raise Error(f"Busy: another process is submitting batch {batch.name}. Try again")
        reports = {}
        try:
            views = {b: Pool(b, parts[b], parts.departed, records[b.name], confirmed=confirm_ended)
                     for b, parts in batches.items()}
            # A person who confirms something looked just now, so do the same.
            poll(views.values(), self.state, collecting=True, asked=None if confirm_ended else self._asked)
            for view in views.values():
                if automatic and not view.pending:
                    view.require_known()
            if not all(view.running for view in views.values()):
                self.still_ours()  # The rest looks for late results and archives the pool.
        except Error as exc:
            raise self._interrupted(reports, exc) from None
        for batch, view in views.items():
            try:
                parts = batches[batch]
                report = self._import(batch, parts, view, bring_in)
                rows = view.rows
                if rows:
                    report["workers"] = rows
                    for folder, manifest in parts.items():
                        part = report if folder == batch else report["additions"][folder.name]
                        if waiting := slurm.waiting(manifest, part["operations"], rows):
                            part["waiting"] = waiting
                if view.outcomes:
                    report["job_outcomes"] = view.outcomes
                    states = ", ".join(f"{j} {state}" for j, state in view.outcomes.items())
                    for part in _reports(report):
                        if "stopped" in part:
                            part["stopped"] += f". Slurm reported {states}"
                if view.submitting:
                    report["submitting"] = True
                elif view.request and view.problem == view.unchecked:
                    slurm.add_submission_details(view.request, report)
            except (Error, OSError, json.JSONDecodeError) as exc:
                raise self._interrupted(reports, exc, batch) from None
            if view.unknown:
                report.setdefault("warnings", []).append(view.unknown)
                if view.pending:
                    report["unconfirmed"] = view.pending
            reports[batch.name] = report
        # Archive last, so that an error in a later batch cannot hide an
        # earlier failure on retry. Importing again is harmless.
        for batch, view in views.items():
            report = reports[batch.name]
            if not report["running"]:
                if confirm_ended:
                    report["confirmed_ended"] = True
                    if view.unchecked:
                        _warn_unchecked(report, view.unchecked)
                try:
                    self._archive(batch, report)
                except OSError as exc:
                    raise self._interrupted(reports, exc, batch) from None
        return reports

    def _import(self, batch, parts, view, bring_in):
        """The graph, the failures, the released operations and what will be in the report change in one step."""
        found = _look(self.state, batch, parts, view.running)

        def work():
            report = _pool_report(self.state, batch, parts, bring_in, view.running, found,
                                  release=not view.submitting and not view.unknown)
            report.update(jobs=view.jobs, job_ids=view.ids, running=view.running)
            if view.conflicts:
                for part in _reports(report):
                    part["worker_conflicts"] = list(view.conflicts.values())
            if not view.running:  # The folder moves next. If that is all we get to do, the problems are known.
                self.state.update(batch.name, problems=sorted(_problems(batch.name, report)))
            return report

        return self.state.records.repeat(work, self.state.edit)

    def _interrupted(self, reports, exc, batch=None):
        """Name every known problem along with the error that stopped collection."""
        message = f"Cannot collect batch {batch.name}: {self._moved_away(batch) or exc}" if batch else str(exc)
        known = {**self._unread(), **reports}
        pending = [name for name, report in known.items() if self._outstanding(name, report)]
        return Error(". ".join([message, *_notices(known, pending)]))

    # Reports ----------------------------------------------------------------

    def _archive(self, batch, report):
        """Publish the report together with the original logs and worker results."""
        self.still_ours()
        destination = self.history / batch.name
        destination.parent.mkdir(exist_ok=True)
        report["archive"] = str(destination.relative_to(self.home.parent))
        engine.save(batch / "report.json", report)
        batch.rename(destination)
        self._moved.append(batch.name)

    def _saved(self, name):
        """The final report. If its file is lost, the database still knows what went wrong."""
        try:
            return json.loads((self.history / name / "report.json").read_bytes())
        except (OSError, ValueError) as exc:
            problems = sorted(self.state.problems(name))
            return dict(pool=name, running=False, missing_pool=True, operations={op: state for _, op, state in problems},
                        ran=[], reused=[], failed={}, blocked=[], unfinished=[], problems=problems,
                        stopped=f"The report in .praxic/history/{name} cannot be read ({exc})")

    def _unread(self):
        return {name: self._saved(name) for name in self.unreported()}

    def unreported(self):
        return self.state.unread()

    def _outstanding(self, name, report):
        seen = self.state.delivered(name)
        return set() if seen is None else _problems(name, report) - seen

    def deliver_report(self, name, report):
        self.deliver(name, _problems(name, report))

    def deliver(self, name, keys):
        """Acknowledge only the outcomes this caller actually received. They count from ``acknowledge`` on."""
        if keys:
            self._delivered.append((name, keys))

    def acknowledge(self):
        """After the reports are out. Only what was in them counts, whatever was collected since."""
        def work():
            for name, keys in self._delivered:
                self.state.deliver(name, keys)

        try:
            if self._delivered:
                self.state.records.repeat(work, self.state.edit)
        finally:
            self._delivered.clear()

    @block
    def delivering(self):
        """What the block delivers counts once the claim is given back. An ``Error`` tells its caller too."""
        self.forget_delivery()
        try:
            yield
        except Error:
            self.hand_over()
            raise
        self.hand_over()

    def forget_delivery(self):
        """Nothing that an earlier call left counts as delivered."""
        self._delivered.clear()

    def hand_over(self):
        """Python callers have a report as soon as it is returned. If this fails, they see its failures again."""
        if not self.defer:
            with suppress(Error, OSError):
                self.acknowledge()


def foreign(name, record):
    """Why the scheduler here says nothing for certain about these jobs, or None."""
    if not record.cluster or (here := slurm.cluster()) == record.cluster:
        return None
    return (f"The jobs of pool {name} are on the Slurm cluster {record.cluster}, and this machine "
            f"{f'uses {here}' if here else 'cannot tell which one it uses, as scontrol show config does not say. Try again'}. "
            f"Both can use the same job numbers. Manage the pool on {record.cluster}. Only after verifying there that its "
            f"jobs ended, use praxic collect {name} --confirm-ended")


def _problems(name, report):
    if "problems" in report:
        return set(map(tuple, report["problems"]))
    keys = set()
    for batch, part in [(name, report), *report.get("additions", {}).items()]:
        if part.get("worker_conflicts"):
            keys.update((batch, op, "worker conflict") for op in part["operations"])
        for state in ("failed", "blocked", "unfinished"):
            # Each failed command carries the notice for its descendants.
            # Independent failures still have their own keys.
            if state == "blocked" and part["failed"]:
                continue
            if state != "unfinished" or not report.get("running"):
                keys.update((batch, op, state) for op in part[state])
    return keys


def _reports(report):
    yield report
    yield from report.get("additions", {}).values()


def summarize(report, *, pool_running=None):
    """Derive the outcome on return, including when reading an older archive."""
    if pool_running is not None:
        report["running"] = pool_running and bool(report["unfinished"])
    running = report.get("running", False)
    additions = report.get("additions", {}).values()
    for part in additions:
        summarize(part, pool_running=running)
    if additions:
        # A later addition can retry a failed operation with the same name.
        report["pool_counts"] = dict(Counter(state for batch in _reports(report)
                                             for state in batch["operations"].values()))
    report["succeeded"] = (
        not (running or report["failed"] or report["blocked"] or report["unfinished"]
             or report.get("worker_conflicts") or report.get("missing_pool"))
        and all(part["succeeded"] for part in additions)
    )


def _warn_unchecked(report, error):
    report.setdefault("warnings", []).append(
        f"Released on your word alone, because the Slurm queue could not be checked ({error})")


def _notices(reports, problems):
    notices = [f"Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
               for name, r in reports.items() if "unconfirmed" in r]
    if problems:
        commands = ", ".join(f"praxic collect {name}" for name in problems)
        notices.append(f"Earlier work failed or ended early. See {commands}")
    return notices


def _claims(parts, active):
    # Take the whole pool's claim lists before reading the first result.
    # Otherwise one worker finishing a command and starting an addition
    # during the scan can make both look active at once.
    return {folder: os.listdir(folder / "claims") if active else [] for folder in parts}


def _operations(batch, manifest, results, active, pool, claim_names):
    states = {}
    claims = set()
    if active and len(results) < len(manifest["tasks"]):
        finished = {i for i, name in enumerate(manifest["tasks"]) if name in results}
        for claim in claim_names:
            index, _, attempt = claim.partition(".")
            if not index.isdigit() or not attempt.isdigit():
                continue
            if int(index) in finished:
                continue
            worker = engine._heartbeat(pool, batch / "claims" / claim, snapshot=True)
            if worker and not worker.get("left") and (
                not machine.here(worker, pool) or engine._alive_here(worker, pool)
            ):
                claims.add(int(index))
    for index, name in enumerate(manifest["tasks"]):
        if name in results:
            status = results[name]["status"]
            states[name] = "finished" if status in ("ran", "reused") else status
        elif not active:
            states[name] = "unfinished"
        else:
            states[name] = "running" if index in claims else "queued"
    for name, twin in manifest["twins"].items():
        state = states[twin["of"]]
        states[name] = "blocked" if state == "failed" else state
    return states


def _check_publications(pool, batch, manifest):
    results = engine.results(batch, manifest)
    if any(r.get("error", "").startswith("Damaged results/") for r in results.values()):
        raise Error(f"Damaged publication in {batch.name}. Run praxic close {pool.name}, "
                    f"then collect {pool.name} after the workers leave")
    return results


def _same_request(old, new, results):
    # A twin may now be requested on its own. Compare its original
    # inputs, including ignored ones, rather than its command's inputs.
    inputs = dict(old["inputs"])
    for port, ref in inputs.items():
        # A collected parent now appears as stored bytes in a fresh plan.
        if "task" in ref and "blob" in new["inputs"].get(port, {}):
            outputs = results.get(ref["task"], {}).get("outputs", {})
            inputs[port] = {"blob": outputs.get(ref["output"]), "name": ref["name"]}
    return (inputs == new["inputs"] and all(old[key] == new[key] for key in ("recipe", "ignored", "fresh"))
            and set(new["wanted"]) <= set(old["wanted"]))


class _Parts(dict):
    """The accepted manifests and departures in one contiguous prefix."""

    def __init__(self, pool):
        super().__init__({pool: engine.load(pool)})
        self.next_slot = 1
        self.departed = set()


def _parts(pool, expected=None):
    """Follow the entries as the workers do. A cached miss can hide one, which only ``expected`` shows."""
    parts = _Parts(pool)
    while record := engine.read_slot(pool, parts.next_slot):
        if "departed" in record:
            parts.departed.add(record["departed"])
        else:
            folder = engine.addition(pool, parts.next_slot, record.get("attempt"))
            parts[folder] = engine._manifest(folder, record)
        parts.next_slot += 1
    if expected is not None and (unseen := expected - {folder.name for folder in parts}):
        raise Error(f"Missing entry of {min(unseen)} in pool {pool.name}")
    return parts


def _state(pool, parts):
    return {"batches": [b.name for b in parts], "idle_seconds": parts[pool].get("idle_seconds", 0),
            "closed": engine.read_slot(pool, parts.next_slot) == {}, "cancelled": (pool / "cancel").exists()}


def _released(report):
    # A damaged publication may still be repaired. Keep the affected
    # commands and their blocked descendants reserved until final collection.
    damaged = {name for name, f in report.get("failed", {}).items()
               if f["error"].startswith("Damaged results/")}
    return {n for n, state in report.get("operations", {}).items()
            if state == "finished" or (state == "failed" and n not in damaged)
            or (state == "blocked" and not damaged)}


def _look(state, pool, parts, running):
    """{folder: (operations that were released before, claims, results)}, read before the change that needs them."""
    claims, found = _claims(parts, running), {}
    for folder, manifest in parts.items():
        done = set(manifest["order"]) - state.reserved(folder.name)
        # A local run too can be recovered from another host on shared storage.
        found[folder] = done, claims[folder], (
            None if len(done) == len(manifest["order"]) else engine.results(folder, manifest, final=not running))
    return found


def _pool_report(state, pool, parts, bring_in, running, found, *, release=True):
    report = _report(state, pool, pool, parts[pool], bring_in, running, release, *found[pool])
    report.update(_state(pool, parts), pool=pool.name)
    if not running:
        report["closed"] = True
    for folder, manifest in parts.items():
        if folder == pool:
            continue
        part = _report(state, pool, folder, manifest, bring_in, running, release, *found[folder])
        part.update(pool=pool.name, directory=str(folder.relative_to(pool)))
        report.setdefault("additions", {})[folder.name] = part
        if "warnings" in part:
            report.setdefault("warnings", []).extend(part["warnings"])
        if "worker_logs" in part:
            part.pop("worker_logs")
            report["worker_logs"] = sorted(f"logs/{p.name}" for p in (pool / "logs").glob("slurm-*"))
    return report


def _report(state, pool, batch, manifest, bring_in, running, release, done, claims, results):
    """Import what is new, and describe the batch. Part of a larger change."""
    previous = state.report(batch.name)
    if done != set(manifest["order"]) - state.reserved(batch.name):
        raise Error("Busy: another process collected at the same time. Try again")
    if results is None:
        return previous
    # Twins and their command finish together. Never bind a released
    # operation again, even if a later edit makes the old run fit better.
    pending = [n for n in manifest["order"] if n not in done]
    report = bring_in(batch, {**manifest, "order": pending}, results)
    report["operations"] = _operations(batch, manifest, results, running, pool, claims)
    if done:
        for name in done:
            report["operations"][name] = previous["operations"][name]
        for key in ("ran", "blocked"):
            names = set(report[key]) | done.intersection(previous[key])
            report[key] = [n for n in manifest["order"] if n in names]
        for key in ("failed", "executions", "work_files"):
            for name, value in previous.get(key, {}).items():
                if name in done:
                    report.setdefault(key, {})[name] = value
        for key in ("reused", "warnings"):
            if previous.get(key):
                report[key] = list(dict.fromkeys(previous[key] + report.get(key, [])))
    if report["failed"] or (not running and report["unfinished"]):
        logs = {}
        for file in sorted(p.name for p in (batch / "logs").glob("*")):
            logs.setdefault(file.partition("-")[0], []).append(f"logs/{file}")
        missing = set(report["unfinished"])
        report["logs"] = {name: logs.get(str(i), []) for i, name in enumerate(manifest["tasks"])
                          if name in report["failed"] or name in missing}
        report["worker_logs"] = logs.get("slurm", [])
    if not running and report["unfinished"]:
        if (pool / "cancel").exists():
            report["stopped"] = "A cancellation was requested before all results arrived"
        else:
            report["stopped"] = "No workers remain. No result was published for the unfinished operations"
    failures.update(state, pool, batch, manifest, pending, results, report)
    # A later poll must never bind these results again.
    if running and release and (released := _released(report) - done):
        state.save_report(batch.name, report, released)
    return report

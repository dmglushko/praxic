"""The life of a batch, from reserving its operations to its final report.

This module knows nothing about the graph. ``Study`` decides what to run and
passes a function that imports the results of one batch and reports on it.
"""

import fcntl
import json
import os
import platform
import secrets
import shutil
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from ..store import Error, dumps
from . import engine, failures, slurm
from .pools import Pool, poll

LOCK_TIMEOUT = 2


def _missing_pool(pool):
    return (f"Pool {pool.name} is missing files and has no visible archive. Its reservations are unknown. "
            "Wait for the files or restore the pool. Only if the entire folder was moved or lost and you "
            f"verified all its workers stopped, use praxic collect {pool.name} --confirm-ended to release its ID")


def _aside(pool):
    return (f"verify that all its work stopped and use praxic collect {pool.name} --set-aside "
            "to release it without importing results")


def _restore(pool):
    return f"Retry when its files are visible, restore them, or {_aside(pool)}"


class Progress(NamedTuple):
    operations: dict
    unreadable: dict
    pools: dict
    pending: dict
    incompatible: list


class Batches:
    def __init__(self, home):
        self.home = Path(home)
        self.history = self.home / "history"
        self.notices = self.home / "unreported"
        # A caller that prints reports sets this, and calls ``acknowledge``
        # once they are out. Otherwise returning a report is delivery enough.
        self.defer = False
        self._delivered = []
        self._issues = {}
        self._index = None

    @property
    def locked(self):
        return self._index is not None

    def check_host(self, *, only=None, confirmed=False, pools=None):
        """Check before recovery or import. The study lock may be local to this host.

        ``only`` one pool can be controlled whatever state the others are in.
        """
        if pools is None:
            pools = self.active()
        blocked, elsewhere = {}, set()
        for pool in pools:
            try:
                if host := engine.remote_host(pool):
                    elsewhere.add(pool.name)
                    blocked[pool.name] = (
                        f"Cannot check local pool {pool.name} from here. Manage it on {host}. "
                        f"Use praxic status to inspect it. Only after verifying the run has "
                        f"stopped on {host}, use praxic collect {pool.name} --confirm-ended")
            except FileNotFoundError:
                blocked[pool.name] = _missing_pool(pool)
            except engine.UnknownOwner as exc:
                blocked[pool.name] = str(exc)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                blocked[pool.name] = f"Cannot verify the workers of pool {pool.name}: {exc}. {_restore(pool)}"
        if only is not None:
            pools = [pool for pool in pools if pool.name == only]
            if confirmed:  # Releasing a blocked pool must work, but importing must not race another host.
                blocked = {} if only in blocked else {k: v for k, v in blocked.items() if k in elsewhere}
            else:
                blocked = {k: v for k, v in blocked.items() if k == only}
        if blocked:
            raise Error(next(iter(blocked.values())))
        return pools

    @contextmanager
    def _file_lock(self, *, wait):
        with (self.home / "batches.lock").open("a") as lock:
            deadline = time.monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Error("Busy: another process is updating batches in this study. Try again") from None
                    time.sleep(0.01)
            yield

    @contextmanager
    def lock(self, *, wait=False, only=None, confirmed=False):
        """Protect the set of batches across planning, registration and collection."""
        with self._file_lock(wait=wait):
            self._issues.clear()
            index = engine.ActivePools(self.home, locked=True)
            permitted = self.check_host(only=only, confirmed=confirmed, pools=sorted(index.active))
            index.save()  # Adopt visible pools submitted by earlier clients.
            for pool in permitted:
                try:
                    self._recover_add(pool)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    self._issues[pool] = f"Pool {pool.name} needs attention: {exc}"
            self._index = index
            try:
                yield
            finally:
                self._index = None

    def _recover_add(self, pool):
        # The study lock admits at most one staging client. Its complete
        # manifest is an intent, even if it died before linking the entry.
        try:
            folders = os.listdir(pool / "additions")
        except FileNotFoundError:
            return
        numbers = [int(n) for n in (name.rpartition(".")[2] for name in folders if "." in name) if n.isdecimal()]
        if not numbers:
            return
        last = max(numbers)
        folder = engine.addition(pool, last)
        try:
            manifest = (folder / "manifest.json").stat()
        except FileNotFoundError:
            # Empty staging directories are harmless. A retry can use them.
            return
        try:
            entry = engine.entry(pool, last)
            if (os.path.samestat(manifest, entry.stat())
                    or entry.read_bytes() == (folder / "manifest.json").read_bytes()):
                return
        except FileNotFoundError:
            pass
        self.admit(pool, folder, last, recovering=True)

    def active(self):
        return sorted(self._index.active) if self.locked else engine.batches(self.home)

    def register(self, batch):
        """Publish the pool ID before the first worker or sbatch can start."""
        self._index.active.add(batch)
        self._index.save()

    def progress(self):
        """Read published files only. A launcher may archive its batch as we look."""
        progress, unreadable, pools, pending, incompatible = {}, {}, {}, {}, []
        for batch in self.active():
            try:
                parts = _parts(batch, snapshot=True)
                view = Pool(batch, parts[batch], parts.departed, submitting=self._submitting(batch)).resolve()
                remote = view.owner and view.owner["host"] != platform.node()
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
                    released = _released(_imported(folder))
                    for name, state in states.items():
                        if name not in released and state != "unfinished":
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
        for pool, parts in self._distinct().items():
            for batch, manifest in parts.items():
                if both := operations.intersection(_reserved(batch, manifest)):
                    self._check_pool(pool)
                    _check_publications(pool, batch, manifest)
                    raise Error(f"Batch {batch.name} is still working on {', '.join(sorted(both))}. "
                                f"Collect {pool.name} later, or cancel it.{Pool(pool, parts[pool]).resolve().runner}")

    def pool(self, name):
        pool = self.home / "batches" / name
        if pool not in self.active():
            raise Error(f"No active pool {name!r}. Use praxic submit for new work")
        return pool

    def open_pool(self, name):
        pool = self.pool(name)
        pools = self._distinct()
        self._check_pool(pool)
        parts = pools[pool]
        if (pool / "cancel").exists():
            raise Error(f"Pool {name} was cancelled. Collect it and submit again")
        if _state(pool, parts)["closed"]:
            raise Error(f"Pool {name} is closed. Use praxic submit for new work")
        if self._submitting(pool):
            raise Error(f"Still submitting {name}. Retry add after submission")
        view = self._control(pool, parts)
        if view.conflicts:
            raise Error(" ".join(view.conflicts.values()) + " Close the pool and collect it before submitting again")
        available = [dict(row, eligible=slot.eligible) for row, slot in zip(view.rows, view.slots)]
        if view.owner and view.slots[0].eligible:
            capacity = pool / "capacity.json"
            if capacity.exists():
                available = [json.loads(capacity.read_bytes())]
        if not any(row.get("eligible", True) for row in available):
            raise Error(f"No live or pending worker for {name}. Collect it and submit again")
        return pool, pools, available

    def _control(self, batch, parts=None):
        view = Pool(batch, parts[batch] if parts else engine.load(batch), parts.departed if parts else (),
                    submitting=self._submitting(batch))
        poll([view])
        view.require_known()
        return view

    def check_add(self, root, pools, upstream, requested, tasks, twins):
        """Check dependencies even if an old cached value could bypass a pending fresh run."""
        proposed = {**{t["name"]: t for t in tasks}, **twins}
        for pool, parts in pools.items():
            for batch, manifest in parts.items():
                if not (both := upstream.intersection(_reserved(batch, manifest))):
                    continue
                self._check_pool(pool)
                results = _check_publications(pool, batch, manifest)
                if pool == root and both == proposed.keys() and requested <= both:
                    queued = {**manifest["tasks"], **manifest["twins"]}
                    if all(_same_request(queued[n], proposed[n], results) for n in both):
                        return batch.name
                    reason = "a different recipe, input or request"
                else:
                    reason = "unfinished work"
                raise Error(f"Batch {batch.name} has {reason} for {', '.join(sorted(both))}. "
                            f"Wait for those operations to finish, then run praxic collect {pool.name} "
                            "before adding work that needs them")

    def _check_pool(self, pool):
        if pool in self._issues:
            raise Error(self._issues[pool])

    def close_pool(self, name):
        pool = self.pool(name)
        self._check_pool(pool)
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

    def admit(self, pool, folder, number, *, recovering=False):
        slot = engine.entry(pool, number)
        try:
            os.link(folder / "manifest.json", slot)
        except OSError as exc:
            try:
                if (os.path.samefile(folder / "manifest.json", slot)
                        or slot.read_bytes() == (folder / "manifest.json").read_bytes()):
                    return
                winner = engine.read_slot(pool, number)
                if winner and "departed" in winner:
                    self._discard(folder)
                    if recovering:
                        return
                    raise Error(f"A worker left {pool.name} during add. Retry add to check remaining capacity")
                closed = winner == {}
            except OSError:
                closed = False
            if not closed:
                raise Error(f"Cannot confirm addition to {pool.name}: {exc}. "
                            f"Run praxic collect {pool.name} before retrying") from None
            self._discard(folder)
            if recovering:
                return
            raise Error(f"Pool {pool.name} closed during add. Use praxic submit for new work") from None

    @contextmanager
    def submission(self, batch, bring_in):
        """Take this under the study lock. A crash releases it for recovery."""
        with (batch / "manifest.json").open("r+") as manifest:
            fcntl.flock(manifest, fcntl.LOCK_EX)
            self.register(batch)
            known = []
            try:
                yield lambda slots: slurm.submit(batch, slots, known)
            except Error as exc:
                if known:
                    raise Error(f"{exc}. Already submitted {', '.join(known)}. "
                                f"Run praxic collect {batch.name}") from None
                if not isinstance(exc, slurm._Rejected):
                    raise
                # A definite refusal of the first request ends the entire
                # allocation. Keep the report and deliver the error now.
                with self.lock(wait=True):
                    fcntl.flock(manifest, fcntl.LOCK_UN)
                    report = self._collect(bring_in, {batch: _parts(batch)})[batch.name]
                    self._acknowledge(batch.name, _problems(batch.name, report))
                raise Error(f"{exc}. See praxic collect {batch.name}") from None

    @staticmethod
    def _submitting(batch):
        # Only the creator can start submitting. Once the lock is free it
        # stays free, so collection can safely recover IDs from then on.
        with (batch / "manifest.json").open("rb") as manifest:
            try:
                fcntl.flock(manifest, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False

    def cancel(self, name):
        batch = self.home / "batches" / name
        if batch not in self.active():
            parent, _, suffix = name.rpartition(".")
            pool = batch.parent / parent
            if suffix.isdigit() and pool in self.active() and (pool / "additions" / name).is_dir():
                raise Error(f"{name} shares its workers. To stop the entire pool run praxic cancel {parent}")
            raise Error(f"There is no batch {name!r}")
        view = Pool(batch, engine.load(batch), submitting=self._submitting(batch))
        try:
            poll([view])
        except Error:
            pass  # Stop what we know about. The report says what is unclear.
        if not view.running:
            raise Error(f"Pool {name} has ended. Run praxic collect {name}")
        engine.cancel(batch)  # Workers also look for this themselves.
        if view.submitting:
            raise Error(f"Cancellation marked. Submission in progress, retry praxic cancel {name} after the reply")
        jobs = sorted({*view.jobs, *(view.ids if view.unchecked else ())})
        if jobs:
            try:
                slurm._call("scancel", *jobs)
            except Error as exc:
                raise Error(f"Cancellation marked for the workers, but {exc}. Retry praxic cancel {name}") from None
        report = {"cancelled": name}
        if warnings := [w for w in (view.unknown, self._unread_warning({name})) if w]:
            report["warnings"] = warnings
        return report

    # Collect ----------------------------------------------------------------

    def collect(self, bring_in, name=None, *, confirm_ended=False, set_aside=False):
        """Report on active batches, or on a named one even after it ended."""
        if (confirm_ended or set_aside) and name is None:
            raise Error("Name the batch whose submission you checked")
        if name is None:
            reports = {**self._unread(), **self._collect(bring_in, self._distinct())}
        else:
            parent, _, suffix = name.rpartition(".")
            if parent and suffix.isdigit():
                if confirm_ended or set_aside:
                    raise Error(f"Name the whole pool, {parent}")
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
        unread, batches = self._unread(), self._distinct()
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
        warnings.extend(self._issues.values())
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
        return self._collect(bring_in, {batch: _parts(batch)})[batch.name]

    def _discard(self, batch):
        """A crash during recursive removal must not leave a partial active batch."""
        retired = self.home / "discard" / secrets.token_hex(12)
        retired.parent.mkdir(exist_ok=True)
        batch.rename(retired)
        # The study lock also covers earlier, interrupted removals.
        for folder in retired.parent.iterdir():
            shutil.rmtree(folder)

    def _collect_one(self, bring_in, name, confirm_ended, set_aside=False):
        if not name or Path(name).name != name or name == "..":
            raise Error(f"Invalid batch name {name!r}")
        saved = self.history / name / "report.json"
        if saved.is_file():
            return {name: json.loads(saved.read_text())}
        pool = self.home / "batches" / name
        if (confirm_ended or set_aside) and pool in self._index.active and not pool.exists():
            return {name: self._release_missing(pool)}
        if set_aside and pool in self._index.active:
            return {name: self._set_aside(pool)}
        if confirm_ended and pool in self._index.active:
            self._refuse_live(pool)
        batches = {b: m for b, m in self._distinct().items() if b.name == name}
        if not batches:
            raise Error(f"There is no batch {name!r}")
        try:
            return self._collect(bring_in, batches, confirm_ended=confirm_ended)
        except (Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if not confirm_ended:
                raise
            raise Error(f"{exc}. If this stays so, {_aside(pool)}") from None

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
        kept = self.home / "set-aside" / pool.name
        kept.parent.mkdir(exist_ok=True)
        if kept.exists():
            kept = kept.with_name(f"{pool.name}-{secrets.token_hex(3)}")
        pool.rename(kept)
        return self._released(pool, f"Pool set aside. Its files are in {kept.relative_to(self.home.parent)}. If they "
                                    f"can be read again, move the folder back to .praxic/batches/{pool.name} "
                                    "before running its work", error)

    def _refuse_live(self, pool):
        """Confirmation never overrides a job or worker we can see. Return any queue error."""
        if (pool / "manifest.json").exists() and self._submitting(pool):
            raise Error(f"Another process is still submitting {pool.name}. Retry afterwards")
        try:
            ids = {j for j in json.loads((pool / "jobs.json").read_bytes()) if isinstance(j, str) and j.isdigit()}
        except (OSError, ValueError, TypeError):
            ids = set()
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
        if sign := engine.seen_alive(pool):
            raise Error(f"Pool {pool.name} still has active work. {sign}. Stop it or retry later")
        return queue.error

    def _released(self, pool, stopped, error):
        self._index.active.remove(pool)
        self._index.save()
        report = dict(pool=pool.name, running=False, missing_pool=True, operations={}, ran=[], reused=[],
                      failed={}, blocked=[], unfinished=[],
                      stopped=f"{stopped}. Released its reservation with no results imported")
        if error:
            _warn_unchecked(report, error)
        return report

    def _distinct(self):
        """The lock may not reach another login host. Never let directory order choose a result."""
        batches = {}
        for pool in self.active():
            try:
                self._check_pool(pool)
                batches[pool] = _parts(pool)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # The staged manifests still reserve the work even when
                # we cannot determine the winner of the final link.
                self._issues[pool] = f"Pool {pool.name} needs attention: {exc}"
                batches[pool] = {}
                folders = [pool, *(p.parent for p in (pool / "additions").glob("*/manifest.json"))]
                for folder in folders:
                    try:
                        order = json.loads((folder / "names.json").read_bytes())
                        if not isinstance(order, list) or not order or not all(isinstance(n, str) for n in order):
                            raise ValueError("Invalid operation names")
                    except (OSError, ValueError):
                        try:
                            order = engine.load(folder)["order"]
                        except (OSError, ValueError, KeyError, TypeError, AttributeError) as problem:
                            if isinstance(problem, engine.BatchFormatError):
                                raise
                            raise Error(f"Cannot determine reservations for {folder.name}. "
                                        f"{_restore(pool)}") from None
                    batches[pool][folder] = {"order": order}
        owners = {}
        for batch, manifest in (item for group in batches.values() for item in group.items()):
            for name in _reserved(batch, manifest):
                if name in owners:
                    raise Error(
                        f"Both batches {owners[name]} and {batch.name} contain {name!r}. "
                        "Nothing collected. After verifying all jobs ended, inspect both pools and "
                        "move one out of .praxic/batches. Run praxic collect MOVED_POOL --confirm-ended "
                        "with the moved pool's ID, then collect the remaining pool"
                    )
                owners[name] = batch.name
        return batches

    def _collect(self, bring_in, batches, *, confirm_ended=False, automatic=False):
        if not confirm_ended:
            self.check_host(pools=batches)  # A pool can appear after we took the local lock.
        for pool in batches:
            self._check_pool(pool)
        submitting = {b for b in batches if self._submitting(b)}
        if automatic and submitting:
            raise Error(f"Busy: another process is submitting batch {min(submitting).name}. Try again")
        reports = {}
        try:
            views = {b: Pool(b, parts[b], parts.departed, submitting=b in submitting, confirmed=confirm_ended)
                     for b, parts in batches.items()}
            poll(views.values(), collecting=True)
            for view in views.values():
                if automatic and not view.pending:
                    view.require_known()
        except Error as exc:
            raise self._interrupted(reports, exc) from None
        for batch, view in views.items():
            try:
                parts = batches[batch]
                report = _pool_report(batch, parts, bring_in, view.running,
                                      release=not view.submitting and not view.unknown)
                report.update(jobs=view.jobs, job_ids=view.ids, running=view.running)
                if view.conflicts:
                    for part in _reports(report):
                        part["worker_conflicts"] = list(view.conflicts.values())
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
                if batch in submitting:
                    report["submitting"] = True
                elif (request := view.intent or view.refused) and view.problem == view.unchecked:
                    slurm.add_submission_details(request, report)
            except (Error, OSError, json.JSONDecodeError, sqlite3.OperationalError) as exc:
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

    def _interrupted(self, reports, exc, batch=None):
        """Name every known problem along with the error that stopped collection."""
        message = f"Cannot collect batch {batch.name}: {exc}" if batch else str(exc)
        known = {**self._unread(), **reports}
        pending = [name for name, report in known.items() if self._outstanding(name, report)]
        return Error(". ".join([message, *_notices(known, pending)]))

    # Reports ----------------------------------------------------------------

    def _archive(self, batch, report):
        """Publish the report together with the original logs and worker results."""
        destination = self.history / batch.name
        destination.parent.mkdir(exist_ok=True)
        report["archive"] = str(destination.relative_to(self.home.parent))
        (batch / "report.json").write_text(dumps(report))
        if self._outstanding(batch.name, report):
            # Mark it first. A crash before the rename leaves an active batch,
            # one after it leaves a report for the next collector.
            self.notices.mkdir(exist_ok=True)
            (self.notices / batch.name).touch()
        else:
            # A previous collector could have died just before the rename.
            (self.notices / batch.name).unlink(missing_ok=True)
        batch.rename(destination)
        self._index.active.remove(batch)
        self._index.save()

    def unreported(self):
        """A notice can precede the archive rename, so check both."""
        return [marker.name for marker in sorted(self.notices.glob("*"))
                if (self.history / marker.name / "report.json").is_file()]

    def _unread(self):
        return {name: json.loads((self.history / name / "report.json").read_bytes())
                for name in self.unreported()}

    def _seen(self, name):
        for root in (self.home / "batches", self.history):
            try:
                return {tuple(key) for key in json.loads((root / name / "delivered.json").read_bytes())}
            except (FileNotFoundError, ValueError):
                pass
        return set()

    def _outstanding(self, name, report):
        return _problems(name, report) - self._seen(name)

    def deliver_local(self, name, report):
        keys = _problems(name, report)
        if keys:
            with self.lock(wait=True):
                self.deliver(name, keys)

    def deliver(self, name, keys):
        """Acknowledge only the outcomes this caller actually received."""
        if not keys:
            return
        if self.defer:
            self._delivered.append((name, keys))
        else:
            self._acknowledge(name, keys)

    def _acknowledge(self, name, keys):
        seen = self._seen(name) | keys
        folder = self.home / "batches" / name
        archived = not folder.exists()
        if archived:
            folder = self.history / name
        engine.save(folder / "delivered.json", sorted(seen))
        if archived:
            report = json.loads((folder / "report.json").read_bytes())
            if not _problems(name, report) - seen:
                (self.notices / name).unlink(missing_ok=True)

    def acknowledge(self):
        """CLI delivery can race further failures or the archive rename."""
        if self._delivered:
            # Only mark reports we just delivered. Recovery of a different
            # pool might require confirmation by its own host.
            with self._file_lock(wait=True):
                while self._delivered:
                    self._acknowledge(*self._delivered.pop())


def _problems(name, report):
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
                worker["host"] != platform.node() or engine._alive_here(worker)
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


def _parts(pool, *, snapshot=False):
    parts = _Parts(pool)
    while record := engine.read_slot(pool, parts.next_slot):
        if "departed" in record:
            parts.departed.add(record["departed"])
        else:
            folder = engine.addition(pool, parts.next_slot)
            parts[folder] = engine._manifest(folder, record)
        parts.next_slot += 1
    if not snapshot:
        # A cached miss may hide a departure, with no manifest at that
        # number, followed by an accepted addition. Recovery already
        # resolved staging under the lock. Account for every manifest.
        # Keep the direct lookup too. The listing may itself be stale.
        unseen = {engine.addition(pool, parts.next_slot)}
        try:
            for name in os.listdir(pool / "additions"):
                folder = pool / "additions" / name
                if folder not in parts:
                    unseen.add(folder)
        except FileNotFoundError:
            pass
        for folder in unseen:
            if (folder / "manifest.json").exists():
                raise Error(f"Missing entry {parts.next_slot} in pool {pool.name}. "
                            "Retry collection when visible")
    return parts


def _state(pool, parts):
    return {"batches": [b.name for b in parts], "idle_seconds": parts[pool].get("idle_seconds", 0),
            "closed": engine.read_slot(pool, parts.next_slot) == {}, "cancelled": (pool / "cancel").exists()}


def _imported(batch):
    try:
        return json.loads((batch / "imported.json").read_bytes())
    except FileNotFoundError:
        return {}
    except ValueError:
        pool = batch.parent.parent if batch.parent.name == "additions" else batch
        raise Error(f"Cannot read imported.json in {batch.name}. {_restore(pool)}") from None


def _released(report):
    # A damaged publication may still be repaired. Keep the affected
    # commands and their blocked descendants reserved until final collection.
    if "released" in report:
        return set(report["released"])
    damaged = {name for name, f in report.get("failed", {}).items()
               if f["error"].startswith("Damaged results/")}
    return {n for n, state in report.get("operations", {}).items()
            if state == "finished" or (state == "failed" and n not in damaged)
            or (state == "blocked" and not damaged)}


def _reserved(batch, manifest):
    return set(manifest["order"]) - _released(_imported(batch))


def _pool_report(pool, parts, bring_in, running, *, release=True):
    claims = _claims(parts, running)
    report = _report(pool, pool, parts[pool], bring_in, running, release, claims[pool])
    report.update(_state(pool, parts), pool=pool.name)
    if not running:
        report["closed"] = True
    for folder, manifest in parts.items():
        if folder == pool:
            continue
        part = _report(pool, folder, manifest, bring_in, running, release, claims[folder])
        part.update(pool=pool.name, directory=f"additions/{folder.name}")
        report.setdefault("additions", {})[folder.name] = part
        if "warnings" in part:
            report.setdefault("warnings", []).extend(part["warnings"])
        if "worker_logs" in part:
            part.pop("worker_logs")
            report["worker_logs"] = sorted(f"logs/{p.name}" for p in (pool / "logs").glob("slurm-*"))
    return report


def _report(pool, batch, manifest, bring_in, running, release, claims):
    previous = _imported(batch)
    done = _released(previous)
    previous.pop("released", None)
    if len(done) == len(manifest["order"]):
        return previous
    # A local run too can be recovered from another host on shared storage.
    results = engine.results(batch, manifest, final=not running)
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
    failures.update(pool, batch, manifest, pending, results, report)
    # Commit the graph first. Only then can another batch reuse the
    # names, and a later poll must never rebind these old results.
    if running and release and _released(report) - done:
        engine.save(batch / "imported.json", {**report, "released": sorted(done | _released(report))})
    return report

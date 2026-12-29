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
from contextlib import contextmanager
from pathlib import Path

from ..store import Error, dumps
from . import engine, slurm

LOCK_TIMEOUT = 2


class Batches:
    def __init__(self, home):
        self.home = Path(home)
        self.history = self.home / "history"
        self.notices = self.home / "unreported"
        # A caller that prints reports sets this, and calls ``acknowledge``
        # once they are out. Otherwise returning a report is delivery enough.
        self.defer = False
        self._delivered = []

    @contextmanager
    def lock(self, *, wait=False):
        """Protect the set of batches across planning, registration and collection."""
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
            for pool in self.active():
                self._recover_add(pool)
            yield

    def _recover_add(self, pool):
        # The study lock admits at most one staging client. Its complete
        # manifest is an intent, even if it died before linking the entry.
        try:
            folders = os.listdir(pool / "additions")
        except FileNotFoundError:
            return
        if not folders:
            return
        last = max(int(name.rsplit(".", 1)[1]) for name in folders)
        folder = engine.addition(pool, last)
        try:
            manifest = (folder / "manifest.json").stat()
        except FileNotFoundError:
            # Empty staging directories are harmless. A retry can use them.
            return
        try:
            if os.path.samestat(manifest, engine.entry(pool, last).stat()):
                return
        except FileNotFoundError:
            pass
        self.admit(pool, folder, last, recovering=True)

    def active(self):
        return engine.batches(self.home)

    def progress(self):
        """Read published files only. A launcher may archive its batch as we look."""
        progress, unreadable, pools = {}, {}, {}
        for batch in self.active():
            try:
                parts = _parts(batch, snapshot=True)
                active = (batch / "jobs.json").exists() or engine.busy(batch)
                pools[batch.name] = _state(batch, parts)
                for folder, manifest in parts.items():
                    results = engine.results(folder, manifest)
                    progress[folder.name] = _operations(folder, manifest, results, active, batch)
            except FileNotFoundError:
                if (batch / "manifest.json").exists():
                    raise
            except (Error, json.JSONDecodeError) as exc:
                unreadable[batch.name] = str(exc)
        return progress, unreadable, pools

    # Start ------------------------------------------------------------------

    def refuse_overlap(self, operations):
        """An active batch owns its operations, also those that share a command."""
        for pool, parts in self._distinct().items():
            for batch, manifest in parts.items():
                if both := operations.intersection(_reserved(batch, manifest)):
                    raise Error(f"Batch {batch.name} is still working on {', '.join(sorted(both))}. "
                                f"Collect {pool.name} later, or cancel it.{engine.runner_note(pool)}")

    def pool(self, name):
        pool = self.home / "batches" / name
        if pool not in self.active():
            raise Error(f"No active pool {name!r}. Use praxic submit for new work")
        return pool

    def open_pool(self, name):
        pool = self.pool(name)
        pools = self._distinct()
        parts = pools[pool]
        if (pool / "cancel").exists():
            raise Error(f"Pool {name} was cancelled. Collect it and submit again")
        if _state(pool, parts)["closed"]:
            raise Error(f"Pool {name} is closed. Use praxic submit for new work")
        if self._submitting(pool):
            raise Error(f"Still submitting {name}. Retry add after submission")
        if (pool / "jobs.json").exists():
            live, _, _ = slurm.status([pool])[pool]
            active = any(state.partition(" ")[0] not in slurm.ENDED for state in live.values())
        else:
            owner = engine._active(pool)
            active = owner and engine._running(owner)
        if not active or not (pool / "capacity.json").exists():
            raise Error(f"No live or pending worker for {name}. Collect it and submit again")
        return pool, pools, json.loads((pool / "capacity.json").read_bytes())

    def check_add(self, root, pools, upstream, requested, tasks, twins):
        """Check dependencies even if an old cached value could bypass a pending fresh run."""
        failed = set()
        proposed = {**{t["name"]: t for t in tasks}, **twins}
        for pool, parts in pools.items():
            for batch, manifest in parts.items():
                if not (both := upstream.intersection(manifest["order"])):
                    continue
                if not _reserved(batch, manifest):
                    if pool == root:
                        report = json.loads((batch / "imported.json").read_bytes())
                        failed.difference_update(both)
                        failed.update(both.intersection(report["failed"]) | both.intersection(report["blocked"]))
                    continue
                # A collected parent can supply an input while its batch
                # still owns the name for the purpose of rerunning it.
                partial = batch / "collected.json"
                if partial.exists():
                    both -= set(json.loads(partial.read_bytes())) - proposed.keys()
                    if not both:
                        continue
                if pool == root and both == proposed.keys() and requested <= both:
                    queued = {**manifest["tasks"], **manifest["twins"]}
                    if all(_same_request(queued[n], proposed[n]) for n in both):
                        return batch.name
                    reason = "a different recipe, input or request"
                else:
                    reason = "unfinished work"
                raise Error(f"Batch {batch.name} has {reason} for {', '.join(sorted(both))}. "
                            f"Run praxic collect {pool.name} first")
        if parents := failed - requested:
            raise Error(f"Upstream work failed: {', '.join(sorted(parents))}. Correct it and add it first")

    def close_pool(self, name):
        pool = self.pool(name)
        number = len(_parts(pool))
        if not engine.close_slot(pool, number) and engine.read_slot(pool, number) != {}:
            raise Error(f"Cannot confirm closure of {name}. Retry praxic close {name}")
        return {"closed": name}

    def admit(self, pool, folder, number, *, recovering=False):
        slot = engine.entry(pool, number)
        try:
            os.link(folder / "manifest.json", slot)
        except OSError as exc:
            try:
                if os.path.samefile(folder / "manifest.json", slot):
                    return
                closed = engine.read_slot(pool, number) == {}
            except OSError:
                closed = False
            if not closed:
                raise Error(f"Cannot confirm addition to {pool.name}: {exc}. "
                            f"Run praxic collect {pool.name} before retrying") from None
            self._discard(folder)
            if recovering:
                return
            raise Error(f"Pool {pool.name} closed during add. Use praxic submit for new work")

    @contextmanager
    def submission(self, batch):
        """Take this under the study lock. A crash releases it for recovery."""
        with (batch / "manifest.json").open("r+") as manifest:
            fcntl.flock(manifest, fcntl.LOCK_EX)
            yield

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

    def submit(self, batch, **allocation):
        """Queue workers. Keep the batch if any of them might have reached Slurm."""
        try:
            return slurm.submit(batch, **allocation)
        except BaseException as exc:
            known = slurm.jobs_of(batch)
            if known and isinstance(exc, Error):
                raise Error(f"{exc}. Already submitted {', '.join(known)}. "
                            f"Run praxic collect {batch.name}") from None
            if not known and not (batch / "submitting.json").exists() and not (batch / "cancel").exists():
                with self.lock(wait=True):
                    self._discard(batch)
            raise

    def cancel(self, name):
        batch = self.home / "batches" / name
        if batch not in self.active():
            raise Error(f"There is no batch {name!r}")
        engine.cancel(batch)
        if self._submitting(batch):
            raise Error(f"Cancellation marked. Submission in progress, retry praxic cancel {name} after the reply")
        slurm.cancel(batch)
        report = {"cancelled": name}
        if warning := self._unread_warning({name}):
            report["warnings"] = [warning]
        return report

    # Collect ----------------------------------------------------------------

    def collect(self, bring_in, name=None, *, confirm_ended=False):
        """Report on active batches, or on a named one even after it ended."""
        if confirm_ended and name is None:
            raise Error("Name the batch whose submission you checked")
        if name is None:
            reports = {**self._unread(), **self._collect(bring_in, self._distinct())}
        else:
            reports = self._collect_one(bring_in, name, confirm_ended)
            if warning := self._unread_warning(reports):
                reports[name].setdefault("warnings", []).append(warning)
        for key, report in reports.items():
            if "archive" in report and _incomplete(report):
                self.deliver(key)
        return reports

    def settle(self, bring_in, operations=None):
        """Collect before new work. Stop if something needs attention, else return warnings."""
        unread, batches = self._unread(), self._distinct()
        if operations is not None:
            batches = {b: parts for b, parts in batches.items()
                       if any(operations.intersection(_reserved(f, m)) for f, m in parts.items())}
        reports = {**unread, **self._collect(bring_in, batches, automatic=True)}
        if operations is not None:
            reports = {k: r for k, r in reports.items() if _relevant(r, operations)}
        if notices := _notices(reports):
            for name, report in reports.items():
                if "archive" in report and _problem(report):
                    self.deliver(name)
            raise Error(". ".join([*notices, "No new work started"]))
        warnings = [f"Batch {name}: {warning}" for name, r in reports.items() for warning in r.get("warnings", [])]
        if operations is not None and (warning := self._unread_warning(reports)):
            warnings.append(warning)
        return warnings

    def _unread_warning(self, selected):
        pending = [name for name in self.unreported() if name not in selected]
        if pending:
            return f"Unread failures in other batches: {', '.join(pending)}. Run praxic collect"
        return None

    def finish_local(self, batch, launcher, bring_in):
        """Import what a local worker did. Keep its logs with the report."""
        launcher.unlink()
        report = _pool_report(batch, _parts(batch), bring_in, False)
        self._archive(batch, report)
        return report

    def _discard(self, batch):
        """A crash during recursive removal must not leave a partial active batch."""
        retired = self.home / "discard" / secrets.token_hex(12)
        retired.parent.mkdir(exist_ok=True)
        batch.rename(retired)
        # The study lock also covers earlier, interrupted removals.
        for folder in retired.parent.iterdir():
            shutil.rmtree(folder)

    def _collect_one(self, bring_in, name, confirm_ended):
        if not name or Path(name).name != name or name == "..":
            raise Error(f"Invalid batch name {name!r}")
        saved = self.history / name / "report.json"
        if saved.is_file():
            return {name: json.loads(saved.read_text())}
        batches = {b: m for b, m in self._distinct().items() if b.name == name}
        if not batches:
            raise Error(f"There is no batch {name!r}")
        return self._collect(bring_in, batches, confirm_ended=confirm_ended)

    def _distinct(self):
        """The lock may not reach another login host. Never let directory order choose a result."""
        batches = {b: _parts(b) for b in self.active()}
        owners = {}
        for batch, manifest in (item for group in batches.values() for item in group.items()):
            for name in _reserved(batch, manifest):
                if name in owners:
                    raise Error(
                        f"Both batches {owners[name]} and {batch.name} contain {name!r}. "
                        "Nothing collected. After the jobs end, inspect both batches and "
                        "move one out of .praxic/batches before collecting"
                    )
                owners[name] = batch.name
        return batches

    def _collect(self, bring_in, batches, *, confirm_ended=False, automatic=False):
        submitting = {b for b in batches if self._submitting(b)}
        if automatic and submitting:
            raise Error(f"Busy: another process is submitting batch {min(submitting).name}. Try again")
        reports = {}
        try:
            # One look at the queue before anything is archived.
            statuses = slurm.status([b for b in batches if b not in submitting], confirm_ended=confirm_ended)
            statuses.update({b: ({}, None, {}) for b in submitting})
        except Error as exc:
            raise self._interrupted(reports, exc) from None
        for batch, (live, pending, ended) in statuses.items():
            try:
                running = batch in submitting or bool(live or pending) or engine.busy(batch, collecting=True)
                if confirm_ended and running:
                    raise Error(f"Batch {batch.name} still has active or unconfirmed jobs.{engine.runner_note(batch)}")
                report = _pool_report(batch, batches[batch], bring_in, running,
                                      release=batch not in submitting and not pending)
                report.update(jobs=live, job_ids=slurm.jobs_of(batch), running=running)
                if ended:
                    report["job_outcomes"] = ended
                    states = ", ".join(f"{j} {state}" for j, state in ended.items())
                    for part in _reports(report):
                        if "stopped" in part:
                            part["stopped"] += f". Slurm reported {states}"
                if batch in submitting:
                    report["submitting"] = True
                else:
                    slurm.add_submission_details(batch, report)
            except (Error, OSError, json.JSONDecodeError, sqlite3.OperationalError) as exc:
                raise self._interrupted(reports, exc, batch) from None
            if pending:
                report["unconfirmed"] = pending
                report.setdefault("warnings", []).append(
                    f"Slurm has not confirmed submission of {pending}. Check squeue and sacct. "
                    f"Only after ruling out live jobs, use praxic collect {batch.name} --confirm-ended"
                )
            reports[batch.name] = report
        # Archive last, so that an error in a later batch cannot hide an
        # earlier failure on retry. Importing again is harmless.
        for batch in batches:
            report = reports[batch.name]
            if not report["running"]:
                if confirm_ended:
                    report["confirmed_ended"] = True
                try:
                    self._archive(batch, report)
                except OSError as exc:
                    raise self._interrupted(reports, exc, batch) from None
        return reports

    def _interrupted(self, reports, exc, batch=None):
        """Name every known problem along with the error that stopped collection."""
        message = f"Cannot collect batch {batch.name}: {exc}" if batch else str(exc)
        return Error(". ".join([message, *_notices({**self._unread(), **reports})]))

    # Reports ----------------------------------------------------------------

    def _archive(self, batch, report):
        """Publish the report together with the original logs and worker results."""
        destination = self.history / batch.name
        destination.parent.mkdir(exist_ok=True)
        report["archive"] = str(destination.relative_to(self.home.parent))
        saved = {"jobs": {}, "job_ids": [], "running": False, **report}
        (batch / "report.json").write_text(dumps(saved))
        if _incomplete(report):
            # Mark it first. A crash before the rename leaves an active batch,
            # one after it leaves a report for the next collector.
            self.notices.mkdir(exist_ok=True)
            (self.notices / batch.name).touch()
        else:
            # A previous collector could have died just before the rename.
            (self.notices / batch.name).unlink(missing_ok=True)
        batch.rename(destination)

    def unreported(self):
        """A notice can precede the archive rename, so check both."""
        return [marker.name for marker in sorted(self.notices.glob("*"))
                if (self.history / marker.name / "report.json").is_file()]

    def _unread(self):
        return {name: json.loads((self.history / name / "report.json").read_bytes())
                for name in self.unreported()}

    def deliver(self, name):
        """This report is on its way to the caller."""
        self._delivered.append(self.notices / name)
        if not self.defer:
            self.acknowledge()

    def acknowledge(self):
        """The caller has the reports, so do not repeat them."""
        while self._delivered:
            self._delivered.pop().unlink(missing_ok=True)


def _reports(report):
    yield report
    yield from report.get("additions", {}).values()


def _incomplete(report):
    return any(r["failed"] or r["blocked"] or r["unfinished"] for r in _reports(report))


def _relevant(report, operations):
    if _problem(report):
        return "unconfirmed" in report or any(
            operations.intersection(r["failed"]) or operations.intersection(r["blocked"])
            or (not report["running"] and operations.intersection(r["unfinished"]))
            for r in _reports(report))
    return True


def _problem(report):
    return any(r["failed"] or r["blocked"] or (not report["running"] and r["unfinished"])
               for r in _reports(report))


def _notices(reports):
    notices = [f"Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
               for name, r in reports.items() if "unconfirmed" in r]
    if problems := [name for name, r in reports.items() if _problem(r)]:
        commands = ", ".join(f"praxic collect {name}" for name in problems)
        notices.append(f"Earlier work failed or ended early. See {commands}")
    return notices


def _operations(batch, manifest, results, active, pool):
    states = {}
    claims = set()
    if active and len(results) < len(manifest["tasks"]):
        finished = {i for i, name in enumerate(manifest["tasks"]) if name in results}
        for path in (batch / "claims").iterdir():
            index, _, attempt = path.name.partition(".")
            if not index.isdigit() or not attempt.isdigit():
                continue
            if int(index) in finished:
                continue
            worker = engine._heartbeat(pool, path)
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


def _same_request(old, new):
    # A twin may now be requested on its own. Compare its original
    # inputs, including ignored ones, rather than its command's inputs.
    return (all(old[key] == new[key] for key in ("recipe", "inputs", "ignored", "fresh"))
            and set(new["wanted"]) <= set(old["wanted"]))


def _parts(pool, *, snapshot=False):
    parts = {pool: engine.load(pool)}
    while record := engine.read_slot(pool, len(parts)):
        folder = engine.addition(pool, len(parts))
        parts[folder] = engine._manifest(folder, record)
    if not snapshot and (engine.addition(pool, len(parts)) / "manifest.json").exists():
        # Recovery already resolved any pending intent under the lock.
        # Never archive or reserve from a shorter, cached prefix.
        raise Error(f"Missing entry {len(parts)} in pool {pool.name}. Retry collection when visible")
    return parts


def _state(pool, parts):
    return {"batches": [b.name for b in parts], "idle_seconds": parts[pool].get("idle_seconds", 0),
            "closed": engine.read_slot(pool, len(parts)) == {}, "cancelled": (pool / "cancel").exists()}


def _reserved(batch, manifest):
    return () if (batch / "imported.json").exists() else manifest["order"]


def _pool_report(pool, parts, bring_in, running, *, release=True):
    report = _report(pool, pool, parts[pool], bring_in, running, release)
    report.update(_state(pool, parts), pool=pool.name)
    if not running:
        report["closed"] = True
    for folder, manifest in parts.items():
        if folder == pool:
            continue
        part = _report(pool, folder, manifest, bring_in, running, release)
        part.update(pool=pool.name, directory=f"additions/{folder.name}")
        report.setdefault("additions", {})[folder.name] = part
        if "warnings" in part:
            report.setdefault("warnings", []).extend(part["warnings"])
        if "worker_logs" in part:
            part.pop("worker_logs")
            report["worker_logs"] = sorted(f"logs/{p.name}" for p in (pool / "logs").glob("slurm-*"))
    return report


def _report(pool, batch, manifest, bring_in, running, release):
    saved = batch / "imported.json"
    if saved.exists():
        return json.loads(saved.read_bytes())
    results = engine.results(batch, manifest, final=not running and (pool / "jobs.json").exists())
    report = bring_in(batch, manifest, results)
    report["operations"] = _operations(batch, manifest, results, running, pool)
    if report["failed"] or (not running and report["unfinished"]):
        logs = {}
        for file in sorted(os.listdir(batch / "logs")):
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
    # Commit the graph first. Only then can another batch reuse the
    # names, and a later poll must never rebind these old results.
    if running and release and not report["unfinished"] and not any(
            f["error"].startswith("Damaged results/") for f in report["failed"].values()):
        engine._publish(saved, report)
    elif running and report["unfinished"]:
        finished = [n for n, state in report["operations"].items() if state == "finished"]
        if finished:
            path = batch / "collected.json"
            if not path.exists() or json.loads(path.read_bytes()) != finished:
                temp = batch / ".collected"
                temp.write_text(dumps(finished))
                temp.replace(path)
    return report

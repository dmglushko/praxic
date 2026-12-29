"""The life of a batch, from reserving its operations to its final report.

This module knows nothing about the graph. ``Study`` decides what to run and
passes a function that imports the results of one batch and reports on it.
"""

import fcntl
import json
import os
import platform
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from ..store import Error, dumps
from . import engine, slurm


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
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Error("Busy: another process is updating batches in this study. Try again") from None
                    time.sleep(0.01)
            yield

    def active(self):
        return engine.batches(self.home)

    def progress(self):
        """Read published files only. A launcher may archive its batch as we look."""
        progress, unreadable = {}, {}
        for batch in self.active():
            try:
                manifest = engine.load(batch)
                results = engine.results(batch, manifest)
                active = (batch / "jobs.json").exists() or engine.busy(batch)
                progress[batch.name] = _operations(batch, manifest, results, active)
            except FileNotFoundError:
                if (batch / "manifest.json").exists():
                    raise
            except (Error, json.JSONDecodeError) as exc:
                unreadable[batch.name] = str(exc)
        return progress, unreadable

    # Start ------------------------------------------------------------------

    def refuse_overlap(self, operations):
        """An active batch owns its operations, also those that share a command."""
        for batch in self.active():
            if both := operations & set(engine.load(batch)["order"]):
                raise Error(f"Batch {batch.name} is still working on {', '.join(sorted(both))}. "
                            "Collect it later, or cancel it")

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
            batches = {b: m for b, m in batches.items() if operations.intersection(m["order"])}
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
        """Import what a local worker did. Only problems leave an archive."""
        launcher.unlink()
        manifest = engine.load(batch)
        report = _report(batch, manifest, bring_in, False)
        if _incomplete(report) or (batch / "cancel").exists():
            self._archive(batch, report)
        else:
            self._discard(batch)
        return report

    def _discard(self, batch):
        """A crash during recursive removal must not leave a partial active batch."""
        retired = self.home / "discard" / batch.name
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
        batches = {b: engine.load(b) for b in self.active()}
        owners = {}
        for batch, manifest in batches.items():
            for name in manifest["order"]:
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
                running = batch in submitting or bool(live or pending) or engine.busy(batch)
                if confirm_ended and running:
                    raise Error(f"Batch {batch.name} still has active or unconfirmed jobs")
                report = _report(batch, batches[batch], bring_in, running)
                report.update(jobs=live, job_ids=slurm.jobs_of(batch), running=running)
                if ended:
                    report["job_outcomes"] = ended
                    if "stopped" in report:
                        states = ", ".join(f"{j} {state}" for j, state in ended.items())
                        report["stopped"] += f". Slurm reported {states}"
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


def _incomplete(report):
    return report["failed"] or report["blocked"] or report["unfinished"]


def _relevant(report, operations):
    if _problem(report):
        return (not operations.isdisjoint(report["failed"]) or not operations.isdisjoint(report["blocked"])
                or (not report["running"] and not operations.isdisjoint(report["unfinished"]))
                or "unconfirmed" in report)
    return True


def _problem(report):
    return report["failed"] or report["blocked"] or (not report["running"] and report["unfinished"])


def _notices(reports):
    notices = [f"Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
               for name, r in reports.items() if "unconfirmed" in r]
    if problems := [name for name, r in reports.items() if _problem(r)]:
        commands = ", ".join(f"praxic collect {name}" for name in problems)
        notices.append(f"Earlier work failed or ended early. See {commands}")
    return notices


def _operations(batch, manifest, results, active):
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
            try:
                owner = json.loads(path.read_bytes())
                worker = json.loads((batch / "workers" / owner["id"]).read_bytes())
            except FileNotFoundError:
                continue  # released while polling
            if not worker.get("left") and (worker["host"] != platform.node() or engine._alive_here(worker)):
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


def _report(batch, manifest, bring_in, running):
    results = engine.results(batch, manifest, final=not running and (batch / "jobs.json").exists())
    report = bring_in(batch, manifest, results)
    report["operations"] = _operations(batch, manifest, results, running)
    if report["failed"] or (not running and report["unfinished"]):
        logs = {}
        for file in sorted(os.listdir(batch / "logs")):
            logs.setdefault(file.partition("-")[0], []).append(f"logs/{file}")
        missing = set(report["unfinished"])
        report["logs"] = {name: logs.get(str(i), []) for i, name in enumerate(manifest["tasks"])
                          if name in report["failed"] or name in missing}
        report["worker_logs"] = logs.get("slurm", [])
    if not running and report["unfinished"]:
        if (batch / "cancel").exists():
            report["stopped"] = "A cancellation was requested before all results arrived"
        else:
            report["stopped"] = "No workers remain. No result was published for the unfinished operations"
    return report

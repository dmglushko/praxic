"""The life of a batch, from reserving its operations to its final report.

This module knows nothing about the graph. ``Study`` decides what to run and
passes a function that imports the results of one batch and reports on it.
"""

import fcntl
import json
import shutil
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from ..store import Error, dumps
from . import engine, slurm


class Batches:
    def __init__(self, home):
        self.home = Path(home)
        self.history = self.home / "history"
        # A caller that prints reports sets this, and calls ``acknowledge``
        # once they are out. Otherwise returning a report is delivery enough.
        self.defer = False
        self._delivered = []

    @contextmanager
    def lock(self, *, wait=False):
        """Protect the set of batches across planning, registration and collection."""
        with (self.home / "batches.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                raise Error("Busy: another process is updating batches in this study. Try again") from None
            yield

    def active(self):
        return engine.batches(self.home)

    # Start ------------------------------------------------------------------

    def refuse_overlap(self, operations):
        """An active batch owns its operations, also those that share a command."""
        for batch in self.active():
            if both := operations & set(engine.load(batch)["order"]):
                raise Error(f"Batch {batch.name} is still working on {', '.join(sorted(both))}. "
                            "Collect it later, or cancel it")

    def submit(self, batch, **allocation):
        """Queue workers. Keep the batch if any of them might have reached Slurm."""
        try:
            return slurm.submit(batch, **allocation)
        except BaseException as exc:
            known = slurm.jobs_of(batch)
            if known and isinstance(exc, Error):
                raise Error(f"{exc}. Already submitted {', '.join(known)}. "
                            f"Run praxic collect {batch.name}") from None
            if not known and not (batch / "submitting.json").exists():
                shutil.rmtree(batch)
            raise

    def cancel(self, name):
        batch = self.home / "batches" / name
        if batch not in self.active():
            raise Error(f"There is no batch {name!r}")
        engine.cancel(batch)
        slurm.cancel(batch)

    # Collect ----------------------------------------------------------------

    def collect(self, bring_in, name=None, *, confirm_ended=False):
        """Report on active batches, or on a named one even after it ended."""
        if confirm_ended and name is None:
            raise Error("Name the batch whose submission you checked")
        if name is None:
            reports = {**self._unread(), **self._collect(bring_in, self._distinct())}
        else:
            reports = self._collect_one(bring_in, name, confirm_ended)
            reports = {**reports, **{k: r for k, r in self._unread().items() if k != name}}
        for key, report in reports.items():
            if "archive" in report and _incomplete(report):
                self.deliver(key)
        return reports

    def settle(self, bring_in):
        """Collect before new work. Stop if something needs attention, else return warnings."""
        reports = {**self._unread(), **self._collect(bring_in, self._distinct())}
        if notices := _notices(reports):
            for name, report in reports.items():
                if "archive" in report and _problem(report):
                    self.deliver(name)
            raise Error(". ".join([*notices, "No new work started"]))
        return [f"Batch {name}: {warning}" for name, r in reports.items() for warning in r.get("warnings", [])]

    def finish_local(self, batch, launcher, bring_in):
        """Import what a local worker did. Only problems leave an archive."""
        launcher.unlink()
        report = bring_in(batch)
        if report["failed"] or report["unfinished"]:
            self._archive(batch, report)
        else:
            shutil.rmtree(batch)
        return report

    def _collect_one(self, bring_in, name, confirm_ended):
        if not name or Path(name).name != name or name == "..":
            raise Error(f"Invalid batch name {name!r}")
        saved = self.history / name / "report.json"
        if saved.is_file():
            return {name: json.loads(saved.read_text())}
        batches = [b for b in self._distinct() if b.name == name]
        if not batches:
            raise Error(f"There is no batch {name!r}")
        return self._collect(bring_in, batches, confirm_ended=confirm_ended)

    def _distinct(self):
        """The lock may not reach another login host. Never let directory order choose a result."""
        batches, owners = self.active(), {}
        for batch in batches:
            for name in engine.load(batch)["order"]:
                if name in owners:
                    raise Error(
                        f"Both batches {owners[name]} and {batch.name} contain {name!r}. "
                        "Nothing collected. After the jobs end, inspect both batches and "
                        "move one out of .praxic/batches before collecting"
                    )
                owners[name] = batch.name
        return batches

    def _collect(self, bring_in, batches, *, confirm_ended=False):
        reports = {}
        try:
            # One look at the queue before anything is archived.
            statuses = slurm.status(batches, confirm_ended=confirm_ended)
        except Error as exc:
            raise self._interrupted(reports, exc) from None
        for batch, (live, pending) in statuses.items():
            try:
                running = bool(live or pending) or engine.busy(batch)
                if confirm_ended and running:
                    raise Error(f"Batch {batch.name} still has active or unconfirmed jobs")
                report = {**bring_in(batch), "jobs": live, "job_ids": slurm.jobs_of(batch), "running": running}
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
            (batch / "unreported").touch()
        batch.rename(destination)

    def _unread(self):
        """Archived problems that never reached a caller."""
        return {marker.parent.name: json.loads((marker.parent / "report.json").read_text())
                for marker in sorted(self.history.glob("*/unreported"))}

    def deliver(self, name):
        """This report is on its way to the caller."""
        self._delivered.append(self.history / name / "unreported")
        if not self.defer:
            self.acknowledge()

    def acknowledge(self):
        """The caller has the reports, so do not repeat them."""
        while self._delivered:
            self._delivered.pop().unlink(missing_ok=True)


def _incomplete(report):
    return report["failed"] or report["blocked"] or report["unfinished"]


def _problem(report):
    return report["failed"] or report["blocked"] or (not report["running"] and report["unfinished"])


def _notices(reports):
    notices = [f"Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
               for name, r in reports.items() if "unconfirmed" in r]
    if problems := [name for name, r in reports.items() if _problem(r)]:
        commands = ", ".join(f"praxic collect {name}" for name in problems)
        notices.append(f"Earlier work failed or ended early. See {commands}")
    return notices

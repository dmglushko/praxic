"""Poll from another client as workers, queue entries and notices change."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from praxic import Error, text
from praxic.workflow import engine
from tests.helpers import stranded
from tests.workflow.helpers import SOURCE, SlurmCase


class Polling(SlurmCase):
    def script(self, name, body):
        (self.home / name).write_text("#!/bin/sh\nset -e\n" + body + "\n")

    def status_text(self):
        return subprocess.run([sys.executable, "-m", "praxic", "status"], cwd=self.root, timeout=10,
                              env={**os.environ, "PYTHONPATH": str(SOURCE)}, text=True,
                              capture_output=True, check=True).stdout

    def test_running_parent_and_queued_child_are_visible_before_collection(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"touch {entered}; read x < {gate}; echo ok > {{o}}", 1)
        self.upper("o0", "later")
        s = self.study
        worker = self.start("run", "later", "--cores", "1")
        self.wait_for(entered.exists)
        try:
            status = s.status()
            pool, = status["running"]
            self.assertEqual(status["next"], ["praxic collect"])
            check, plan = s.check(), s.plan("later")
            self.assertFalse(check["current"])
            self.assertEqual(status["check"], check)
            self.assertEqual(plan["run"], ["w0", "make-later"])
            self.assertNotIn("unknown_pools", plan)
            self.assertNotIn("Would run", text.render("plan", plan))
            messages = (self.status_text(), text.render("check", check))
            for result, op, state in (("o0", "w0", "running"), ("later", "make-later", "queued")):
                pending = {"batch": pool, "state": state}
                self.assertEqual(plan["pending"][op], pending)
                self.assertEqual(check["problems"][result]["pending"], {"operation": op, **pending})
                self.assertIn(f"{op} {state}", text.render("plan", plan))
                for message in messages:
                    self.assertIn(f"{result}: {op} {state}", message)
                    self.assertNotIn(f"{result}: not run", message)
        finally:
            gate.write_text("go\n")
            worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0)
        self.assertTrue(s.check()["current"])
        self.assertNotIn("pending", s.plan())

    def test_an_active_name_does_not_make_changed_inputs_current(self):
        self.commands("echo {n:value} > {o}", 2)
        s = self.study
        s.run("o1")
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        pool = s.submit("o0")["pool"]
        added = s.add(pool, "o1", fresh=True)["batch"]
        self.assertTrue(s.check("o1")["current"])
        s.value("w1.n", 42)
        problem = s.check("o1")["problems"]["o1"]
        self.assertEqual(problem["state"], "out of date")
        self.assertEqual(problem["pending"]["batch"], added)
        self.assertEqual(s.plan("o1")["pending"], {"w1": {"batch": added, "state": "queued"}})
        self.assertIn("out of date", text.render("check", s.check("o1")))

    def test_status_lists_old_format_alongside_readable_batch(self):
        self.commands("echo ok > {o}", 2)
        old, current = [stranded(self.study, t) for t in ("o0", "o1")]
        path = old / "manifest.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "format": engine.BATCH_FORMAT - 1}))
        status = self.study.status()
        self.assertIn(old.name, status["running"])
        self.assertIn("version that submitted", status["unreadable"][old.name])
        self.assertEqual(status["next"], [f"Collect {old.name} with the version that submitted it"])
        self.assertIn("w1", status["operations"][current.name])
        self.assertIn("unreadable", self.status_text().lower())
        with self.assertRaisesRegex(Error, "format"):
            self.study.collect()

    def test_status_text_counts_progress_and_names_failures(self):
        self.commands("test {n:value} != 0 || exit 1; echo ok > {o}", 25)
        batch = self.batch()
        engine.work(batch)
        text = self.status_text()
        self.assertIn("24 finished", text)
        self.assertIn("1 failed", text)
        self.assertIn("w0", text)
        self.assertNotIn("w24", text)
        self.assertLess(len(text.splitlines()), 15)
        self.assertEqual(len(self.study.status()["operations"][batch.name]), 25)

    def test_heterogeneous_entries_do_not_block_collect_and_cancel(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 88+0 PENDING unrelated; echo 11+1 RUNNING; echo 110+1 RUNNING")
        self.script("scancel", f'echo "$@" > {self.home}/cancelled')
        name = self.study.submit()["batch"]
        self.assertEqual(self.study.collect(name)[name]["jobs"], {"11+1": "RUNNING"})
        with self.assertRaisesRegex(Error, "still has active"):
            self.study.collect(name, confirm_ended=True)
        self.study.cancel(name)
        self.assertEqual((self.home / "cancelled").read_text(), "11+1\n")

    def test_heterogeneous_components_recover_one_lost_id(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "exit 1")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        batch, = self.study.status()["running"]
        self.script("squeue", f"echo 11+0 RUNNING praxic-{batch}; echo 11+1 RUNNING praxic-{batch}")
        self.assertEqual(self.study.collect(batch)[batch]["job_ids"], ["11"])
        self.script("squeue", "echo 11+1 RUNNING")
        self.assertTrue(self.study.collect(batch)[batch]["running"])

    def numbered(self, queue=""):
        """A pool with job 48, of which no worker was ever seen."""
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 48")
        self.script("squeue", queue)
        self.script("scancel", f'echo "$@" >> {self.home}/stopped')
        return self.study.submit("o0")["pool"]

    def test_a_record_with_another_name_neither_cancels_nor_ends_a_job(self):
        pool = self.numbered()
        s, name = self.study, f"praxic-{pool}"
        rows = [f"48|{label}|{state}" for state in ("RUNNING", "PENDING", "COMPLETED", "CANCELLED by 1", "NODE_FAIL")
                for label in ("office", "praxic-20200101-000000-abcdef", f"{name}-2", f"{name[:12]}+", "", "a|b")]
        rows += [f"48|{name}|COMPLETED\n48|office|RUNNING", f"48|office|COMPLETED\n48|{name}|COMPLETED"]
        for row in rows:
            with self.subTest(row=row):
                self.script("sacct", f"echo '{row}'")
                report = s.collect(pool)[pool]
                self.assertEqual((report["running"], report["jobs"]), (True, {}))
                self.assertNotIn("job_outcomes", report)
                for warnings in (report["warnings"], s.cancel(pool)["warnings"]):
                    self.assertRegex(str(warnings), f"Slurm now calls job 48 .*not '{name}'.*reused.*renamed")
                self.assertFalse((self.home / "stopped").exists())
                with self.assertRaisesRegex(Error, "calls job 48.*--confirm-ended"):
                    s.run("o0")
        self.script("sacct", f"echo '48.batch|batch|COMPLETED\n48.0|sh|FAILED\n48|{name}|TIMEOUT'")
        self.assertEqual(s.collect(pool)[pool]["job_outcomes"], {"48": "TIMEOUT"})

    def test_a_job_with_another_name_is_not_cancelled_while_the_queue_is_silent(self):
        pool = self.numbered("exit 1")
        self.script("sacct", "echo '48|office|RUNNING'")
        self.assertIn("calls job 48 'office'", str(self.study.cancel(pool)["warnings"]))
        self.assertFalse((self.home / "stopped").exists())
        with self.assertRaisesRegex(Error, "still has active jobs: 48 .*'office'"):
            self.study.collect(pool, confirm_ended=True)
        self.script("sacct", f"echo '48|praxic-{pool}|RUNNING'")
        self.study.cancel(pool)
        self.assertEqual((self.home / "stopped").read_text(), "48\n")

    def test_a_queued_job_with_another_name_is_left_alone(self):
        pool = self.numbered("echo 48 RUNNING office")
        report = self.study.collect(pool)[pool]
        self.assertTrue(report["running"])
        self.assertIn("calls job 48 'office'", str(report["warnings"]))
        self.study.cancel(pool)
        self.assertFalse((self.home / "stopped").exists())
        with self.assertRaisesRegex(Error, "still has active jobs: 48 .*'office'"):
            self.study.collect(pool, confirm_ended=True)
        self.script("squeue", f"echo 48_1 RUNNING praxic-{pool}")
        self.study.cancel(pool)
        self.assertEqual((self.home / "stopped").read_text(), "48_1\n")

    def test_the_word_of_a_worker_or_a_person_ends_a_job_with_another_name(self):
        pool = self.numbered()
        for confirm in (False, True):
            with self.subTest(confirm=confirm):
                pool = self.study.submit("o0", fresh=True)["pool"] if confirm else pool
                if not confirm:
                    engine.work(self.study.batches.path(pool), slot=0, cores=1)
                self.script("sacct", "echo '48|office|RUNNING'")
                report = self.study.collect(pool, confirm_ended=confirm)[pool]
                self.assertFalse(report["running"])
                self.assertEqual(report["ran"], [] if confirm else ["w0"])

    def test_two_pools_with_one_job_number_keep_their_own_records(self):
        self.commands("echo ok > {o}", 2)
        self.script("sbatch", "echo 48")
        self.script("squeue", "")
        old = self.study.submit("o0")["pool"]
        new = self.study.submit("o1")["pool"]
        self.script("sacct", f"echo '48|praxic-{new}|COMPLETED'")
        reports = self.study.collect()
        self.assertEqual((reports[old]["running"], reports[new]["running"]), (True, False))

    def test_a_reused_number_is_not_recovered(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "exit 1")
        self.script("squeue", "")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        pool, = self.study.status()["running"]
        self.script("sacct", f"echo '48|praxic-{pool}|COMPLETED\n48|office|RUNNING'")
        report = self.study.collect(pool)[pool]
        self.assertEqual((report["job_ids"], report["unconfirmed"]), ([], f"praxic-{pool}"))

    def test_confirm_ended_overrides_accounting_only_for_absent_jobs(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        batch = self.study.submit()["batch"]
        self.script("sacct", f"echo '11|praxic-{batch}|RUNNING'")
        with self.assertRaisesRegex(Error, "still has active"):
            self.study.collect(batch, confirm_ended=True)
        self.script("squeue", "")
        self.assertEqual(self.study.collect(batch)[batch]["jobs"], {"11": "RUNNING"})
        report = self.study.collect(batch, confirm_ended=True)[batch]
        self.assertTrue(report["confirmed_ended"])
        self.assertFalse(report["running"])
        self.assertEqual(report["job_ids"], ["11"])
        self.assertEqual(self.study.run()["ran"], ["w0"])

    def test_confirm_ended_overrides_stale_accounting_by_name(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "exit 1")
        self.script("squeue", "")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        batch, = self.study.status()["running"]
        self.script("sacct", f"echo '92|praxic-{batch}|RUNNING'")
        self.assertTrue(self.study.collect(batch)[batch]["running"])
        report = self.study.collect(batch, confirm_ended=True)[batch]
        self.assertTrue(report["confirmed_ended"])
        self.assertEqual(report["job_ids"], ["92"])
        self.assertNotIn("unconfirmed", report)

    def test_confirm_ended_needs_no_live_candidate_in_the_queue_or_in_accounting(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "exit 1")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        batch, = self.study.status()["running"]
        self.script("squeue", "echo offline >&2; exit 1")
        self.script("sacct", f"echo '11|praxic-{batch}|RUNNING'")
        with self.assertRaisesRegex(Error, "still has active jobs: 11"):
            self.study.collect(batch, confirm_ended=True)
        self.script("squeue", f"echo 11 RUNNING praxic-{batch}")
        self.script("sacct", f"echo '11|praxic-{batch}|RUNNING'; echo '12|praxic-{batch}|FAILED'")
        with self.assertRaisesRegex(Error, "still has active"):
            self.study.collect(batch, confirm_ended=True)
        self.script("squeue", "")
        self.assertTrue(self.study.collect(batch, confirm_ended=True)[batch]["confirmed_ended"])

    def test_named_work_warns_once_per_call_without_acknowledging_other_failures(self):
        self.commands("test {n:value} -gt 1 || exit 1; echo ok > {o}", 4)
        bad = [stranded(self.study, t) for t in ("o0", "o1")]
        for batch in bad:
            engine.work(batch)
        self.study.batches.defer = True
        self.study.collect()
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        run = self.study.run("o2")
        sent = self.study.submit("o3")
        poll = self.study.collect(sent["batch"])[sent["batch"]]
        self.script("scancel", "")
        cancel = self.study.cancel(sent["batch"])
        for report in (run, sent, poll, cancel):
            with self.subTest(report=report):
                warning, = report["warnings"]
                for batch in bad:
                    self.assertIn(batch.name, warning)
        self.assertCountEqual(self.study.batches.unreported(), [b.name for b in bad])

    def test_recovered_completion_clears_an_interrupted_failure_notice(self):
        self.commands("echo hi > {o}", 1)
        batch = self.batch()
        with mock.patch.object(Path, "rename", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.study.collect(batch.name, confirm_ended=True)
        engine.work(batch)
        self.assertEqual(self.study.collect()[batch.name]["ran"], ["w0"])
        self.assertEqual(self.study.collect(), {})
        self.assertNotIn(f"praxic collect {batch.name}", self.study.status()["next"])

    def test_finishing_a_second_batch_after_the_first_already_collected_it(self):
        self.commands("echo hi > {o}", 2)
        first, second = [stranded(self.study, t) for t in ("o0", "o1")]
        for batch in (first, second):
            engine.work(batch)
        self.assertEqual(self.finish(first.name)["ran"], ["w0"])
        self.assertEqual(self.finish(second.name)["ran"], ["w1"])

    def test_interrupted_report_is_visible_from_status(self):
        self.commands("exit 7; echo ok > {o}", 1)
        batch = self.batch()
        engine.work(batch)
        self.study.batches.defer = True
        self.study.collect()
        self.assertIn(f"praxic collect {batch.name}", self.study.status()["next"])
        self.study.batches.acknowledge()
        self.assertNotIn(f"praxic collect {batch.name}", self.study.status()["next"])

"""Poll from another client as workers, queue entries and notices change."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from praxic import Error, text
from praxic.workflow import engine
from praxic.workflow.slurm import ENDED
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

    def test_confirmation_checks_for_a_renamed_live_job_on_the_last_poll(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 52")
        self.script("squeue", f"mkdir {self.home}/once 2>/dev/null || echo '52 RUNNING other'")
        pool = self.study.submit()["pool"]
        with self.assertRaisesRegex(Error, "still has active jobs.*52"):
            self.study.collect(pool, confirm_ended=True)
        self.assertIn(pool, self.study.status()["running"])

    def test_confirmation_checks_known_numbers_in_the_fallback_accounting_search(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 52")
        self.script("squeue", f"mkdir {self.home}/once 2>/dev/null || exit 1")
        self.script("sacct", 'if [ "$3" = -S ]; then echo "52|office|RUNNING"; fi')
        pool = self.study.submit()["pool"]
        with self.assertRaisesRegex(Error, "still has active jobs: 52 .*office"):
            self.study.collect(pool, confirm_ended=True)
        self.assertIn(pool, self.study.status()["running"])

    def test_a_recovery_lookup_can_disprove_an_earlier_receipt(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", f"mkdir {self.home}/once 2>/dev/null || exit 1; echo 52")
        self.script("squeue", "")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit(jobs=2)
        pool, = self.study.status()["running"]
        self.script("sacct", f"""case "$3" in
    -j) echo '52|praxic-{pool}|RUNNING' ;;
    -S) echo '52|other|RUNNING' ;;
esac""")
        report = self.study.cancel(pool)
        self.assertFalse((self.home / "stopped").exists())
        self.assertIn("other", str(report["warnings"]))

    def test_a_known_name_conflict_survives_queue_and_accounting_outages(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 52")
        self.script("squeue", "echo '52 RUNNING other'")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        pool = self.study.submit()["pool"]
        self.study.cancel(pool)
        self.assertFalse((self.home / "stopped").exists())
        self.script("squeue", "exit 1")
        for reply in ("exit 1", f"echo '52_1|praxic-{pool}|COMPLETED'",
                      f"echo '52|praxic-{pool}|COMPLETED'", f"echo '52|praxic-{pool}|RUNNING'"):
            self.script("sacct", reply)
            with self.assertRaisesRegex(Error, "other"):
                self.study.cancel(pool)
            self.assertFalse((self.home / "stopped").exists())
        self.script("squeue", f"echo '52 RUNNING praxic-{pool}   '")
        self.study.cancel(pool)
        self.assertEqual((self.home / "stopped").read_text(), "52\n")

    def test_a_worker_can_sign_off_after_its_job_was_renamed(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 52")
        self.script("squeue", "echo '52 RUNNING other'")
        self.script("scancel", f'touch {self.home}/stopped')
        pool = self.study.submit()["pool"]
        engine.work(self.study.batches.path(pool), slot=0, cores=1)
        cancelled = self.study.cancel(pool)
        self.assertFalse((self.home / "stopped").exists())
        report = self.study.collect(pool)[pool]
        self.assertFalse(report["running"])
        self.assertTrue(report["succeeded"])
        self.assertNotIn("job_outcomes", report)
        self.assertNotIn("No stop request", str(cancelled))
        self.assertEqual(self.study.read("o0"), b"ok\n")

    def test_cancellation_reaches_slurm_even_if_writing_the_stop_note_fails(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 52")
        self.script("squeue", "echo 52 RUNNING")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        pool = self.study.submit()["pool"]
        with mock.patch.object(engine, "cancel", side_effect=OSError("read-only")):
            report = self.study.cancel(pool)
        self.assertEqual((self.home / "stopped").read_text(), "52\n")
        self.assertIn("read-only", str(report["warnings"]))

    def test_interrupted_worker_check_during_cancel_does_not_report_an_end(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 52")
        self.script("squeue", "echo 52 RUNNING")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        pool = self.study.submit()["pool"]
        with mock.patch("praxic.workflow.pools.Pool._processes", side_effect=OSError("read failed")):
            warnings = str(self.study.cancel(pool)["warnings"])
        self.assertIn("read failed", warnings)
        self.assertIn("Worker status unknown", warnings)
        self.assertNotIn("has ended", warnings)
        self.assertEqual((self.home / "stopped").read_text(), "52\n")

    def test_failure_to_close_one_slot_cannot_prevent_stopping_another(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", f"echo call >> {self.home}/calls; wc -l < {self.home}/calls")
        self.script("squeue", "echo 1 FAILED; echo 2 RUNNING")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        pool = self.study.submit(jobs=2)["pool"]
        with mock.patch.object(engine, "prevent_start", side_effect=OSError("disk full")):
            report = self.study.cancel(pool)
        self.assertIn("disk full", str(report["warnings"]))
        self.assertEqual((self.home / "stopped").read_text(), "2\n")

    def test_foreign_accounting_cannot_cancel_or_release_a_job(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 48")
        self.script("squeue", "")
        self.script("scancel", f'echo "$@" > {self.home}/stopped')
        s = self.study
        pool = s.submit("o0")["pool"]
        batch = s.batches.path(pool)
        expected = f"praxic-{pool}"
        for state in sorted(ENDED | {"PENDING", "RUNNING", "SUSPENDED"}):
            with self.subTest(state=state):
                self.script("sacct", f"echo '48|office|{state}'")
                report = s.collect(pool)[pool]
                cancelled = s.cancel(pool)
                self.assertFalse((self.home / "stopped").exists())
                for response in (cancelled, report):
                    warning = str(response["warnings"])
                    for word in ("Slurm", "another job", "48", "office", expected):
                        self.assertIn(word, warning)
                self.assertTrue(report["running"])
                self.assertEqual(report["jobs"], {})
                self.assertNotIn("job_outcomes", report)
                self.assertFalse((batch / "started-0").exists())
                self.assertEqual(s.batches.state.active()[pool].reserved, {"w0"})
                with self.assertRaisesRegex(Error, "another job"):
                    s.run("o0")
        # A name restored by the user makes the original ticket usable again.
        self.script("sacct", f"echo '48|{expected}|CANCELLED'")
        self.assertFalse(s.collect(pool)[pool]["running"])

    def test_foreign_accounting_cannot_release_a_published_result(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 48")
        self.script("squeue", "")
        s = self.study
        pool = s.submit()["pool"]
        engine.work(s.batches.path(pool), slot=0, cores=1)
        # A published result alone cannot settle the slot. Hide the worker sign-off.
        worker, = (s.batches.path(pool) / "workers").iterdir()
        worker.unlink()
        for state in ("RUNNING", "COMPLETED"):
            with self.subTest(state=state):
                self.script("sacct", f"echo '48|office|{state}'")
                report = s.collect(pool)[pool]
                self.assertEqual(report["ran"], ["w0"])
                self.assertTrue(report["running"])
                self.assertEqual(s.batches.state.active()[pool].reserved, {"w0"})
        # A separate human confirmation can settle the slot, never the foreign outcome.
        final = s.collect(pool, confirm_ended=True)[pool]
        self.assertTrue(final["confirmed_ended"])
        self.assertNotIn("job_outcomes", final)
        self.assertIn("another job", str(final["warnings"]))
        self.assertEqual(s.read("o0"), b"ok\n")

    def test_foreign_accounting_vetoes_cancellation_even_when_squeue_fails(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 48")
        self.script("squeue", "exit 1")
        self.script("scancel", f'touch {self.home}/stopped')
        pool = self.study.submit()["pool"]
        for row in ("48|office|RUNNING", "48|office|COMPLETED", "48_1|office|RUNNING", "48+0|office|FAILED"):
            with self.subTest(row=row):
                self.script("sacct", f"echo '{row}'")
                with self.assertRaisesRegex(Error, "another job"):
                    self.study.cancel(pool)
                self.assertFalse((self.home / "stopped").exists())

    def test_shortened_names_and_mixed_rows_are_not_an_exact_receipt(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 48")
        self.script("squeue", "")
        pool = self.study.submit()["pool"]
        expected = f"praxic-{pool}"
        for rows in (f"48|{expected[:12]}+|COMPLETED", f"48|{expected}-2|COMPLETED",
                     f"48|office|RUNNING\n48|{expected}|COMPLETED",
                     f"48|{expected}|COMPLETED\n48|office|FAILED", "48||COMPLETED",
                     f"48|{expected}|COMPLETED\n48_1|other|RUNNING", "48|off|ice|FAILED"):
            with self.subTest(rows=rows):
                self.script("sacct", f"echo '{rows}'")
                report = self.study.collect(pool)[pool]
                self.assertTrue(report["running"])
                self.assertIn("another job", str(report["warnings"]))
                self.assertNotIn("job_outcomes", report)
        # Steps, array entries and heterogeneous components have their own IDs.
        parts = f"48.batch|batch|COMPLETED\n48_1|{expected}|COMPLETED\n48+1|{expected}|FAILED"
        self.script("sacct", f"echo '{parts}'")
        self.assertTrue(self.study.collect(pool)[pool]["running"])
        self.script("sacct", f"echo '{parts}\n48|{expected}|TIMEOUT'")
        self.assertEqual(self.study.collect(pool)[pool]["job_outcomes"], {"48": "TIMEOUT"})

    def test_recovery_rejects_reused_numbers_even_with_one_matching_name(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "exit 1")
        self.script("squeue", "")
        self.script("scancel", f'touch {self.home}/stopped')
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        batch, = self.study.batches.active()
        expected = f"praxic-{batch.name}"
        for state in ("RUNNING", "COMPLETED"):
            with self.subTest(state=state):
                self.script("sacct", f"echo '48|{expected}|COMPLETED\n48|office|{state}'")
                report = self.study.collect(batch.name)[batch.name]
                self.assertEqual(report["job_ids"], [])
                self.assertEqual(report["unconfirmed"], expected)
                self.assertIn("another job", str(report["warnings"]))
                self.study.cancel(batch.name)
                self.assertFalse((self.home / "stopped").exists())
        self.script("sacct", f"echo '48|{expected}|COMPLETED'")
        self.assertEqual(self.study.collect(batch.name)[batch.name]["job_ids"], ["48"])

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

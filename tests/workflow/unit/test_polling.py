"""Poll from another client as workers, queue entries and notices change."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from praxic import Error
from praxic.workflow import engine
from tests.workflow.helpers import SOURCE, SlurmCase


class Polling(SlurmCase):
    def script(self, name, body):
        (self.home / name).write_text("#!/bin/sh\nset -e\n" + body + "\n")

    def status_text(self):
        return subprocess.run([sys.executable, "-m", "praxic", "status"], cwd=self.root, timeout=10,
                              env={**os.environ, "PYTHONPATH": str(SOURCE)}, text=True,
                              capture_output=True, check=True).stdout

    def test_launcher_leaves_after_listing_before_read(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        launcher = engine.register_launcher(batch)
        iterdir = Path.iterdir

        def leaving(folder):
            for entry in iterdir(folder):
                if entry == launcher:
                    launcher.unlink()
                yield entry

        with mock.patch.object(Path, "iterdir", leaving):
            self.assertEqual(self.study.status()["operations"][batch.name], {"w0": "unfinished"})
        self.assertFalse(launcher.exists())

    def test_status_lists_old_format_alongside_readable_batch(self):
        self.commands("echo ok > {o}", 2)
        old, current = [self.study._batch(self.study._plan(t)) for t in ("o0", "o1")]
        path = old / "manifest.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "format": engine.BATCH_FORMAT - 1}))
        status = self.study.status()
        self.assertIn(old.name, status["running"])
        self.assertIn("version that submitted", status["unreadable"][old.name])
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

    def test_confirm_ended_overrides_accounting_only_for_absent_jobs(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("sacct", "echo '11|job|RUNNING'")
        self.script("squeue", "echo 11 RUNNING")
        batch = self.study.submit()["batch"]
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

    def test_damaged_result_is_archived_after_workers_finish(self):
        self.commands("echo {n:value} > {o}", 2)
        batch = self.batch()
        engine.work(batch)
        bad = batch / "results" / "0"
        bad.write_bytes(b'{"status":')
        report = self.study.collect(batch.name)[batch.name]
        self.assertIn("results/0", report["failed"]["w0"]["error"])
        self.assertEqual((self.root / report["archive"] / "results" / "0").read_bytes(), b'{"status":')
        self.assertEqual(self.study.read("o1"), b"1\n")
        self.assertEqual(self.study.run()["ran"], ["w0"])
        self.assertEqual(self.study.collect(batch.name)[batch.name], report)

    def test_named_work_warns_once_per_call_without_acknowledging_other_failures(self):
        self.commands("test {n:value} -gt 1 || exit 1; echo ok > {o}", 4)
        bad = [self.study._batch(self.study._plan(t)) for t in ("o0", "o1")]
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
            self.study.collect()
        engine.work(batch)
        self.assertEqual(self.study.collect()[batch.name]["ran"], ["w0"])
        self.assertEqual(self.study.collect(), {})
        self.assertNotIn(f"praxic collect {batch.name}", self.study.status()["next"])

    def test_next_success_removes_leftovers_from_interrupted_cleanup(self):
        self.commands("echo hi > {o}", 1)
        old = self.study.home / "discard" / "old"
        old.mkdir(parents=True)
        (old / "manifest.json").touch()
        self.study.run()
        self.assertFalse(old.exists())

    def test_finishing_a_second_batch_after_the_first_already_collected_it(self):
        self.commands("echo hi > {o}", 2)
        first, second = [self.study._batch(self.study._plan(t)) for t in ("o0", "o1")]
        for batch in (first, second):
            engine.work(batch)
        self.assertEqual(self.finish(first.name)["ran"], ["w0"])
        self.assertEqual(self.finish(second.name)["ran"], ["w1"])

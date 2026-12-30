"""A pool must survive a fresh client's incomplete directory listing."""

import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from praxic import Error, open_study
from praxic.graph.records import VERSION
from praxic.workflow import engine
from tests.helpers import downgrade, stranded
from tests.workflow.helpers import SlurmCase


@contextmanager
def unlisted(batch):
    """Only direct lookups by pool ID still reach the manifest."""
    glob, listing, entries = Path.glob, os.listdir, Path.iterdir

    def stale_glob(path, pattern, *args, **kwargs):
        return (p for p in glob(path, pattern, *args, **kwargs)
                if p not in (batch, batch / "manifest.json"))

    def stale_listing(path):
        names = listing(path)
        return [n for n in names if n != batch.name] if path == batch.parent else names

    def stale_entries(path):
        return (p for p in entries(path) if p != batch)

    with patch.object(Path, "glob", stale_glob), patch.object(os, "listdir", stale_listing), \
            patch.object(Path, "iterdir", stale_entries):
        yield


class Discovery(SlurmCase):
    def pending(self):
        self.commands(f"echo start >> {self.root}/starts; echo {{n:value}} > {{o}}", 3)
        self.script("sbatch", f"echo submit >> {self.root}/starts; echo 11")
        self.script("squeue", "echo 11 PENDING")
        return self.study.home / "batches" / self.study.submit("o0")["pool"]

    def test_unlisted_pool_still_owns_its_work_in_a_new_client(self):
        batch = self.pending()
        addition = self.study.add(batch.name, "o1")["batch"]
        with unlisted(batch), open_study(self.root) as client:
            for attempt in (client.run, client.submit):
                for target in ("o0", "o1"):
                    with self.subTest(attempt=attempt, target=target), self.assertRaisesRegex(Error, batch.name):
                        attempt(target, fresh=True)
            self.assertEqual((self.root / "starts").read_text(), "submit\n")
            self.assertEqual(client.status()["operations"][addition], {"w1": "queued"})
            self.assertTrue(client.collect(batch.name)[batch.name]["running"])
            self.assertEqual(client.run("o2")["ran"], ["w2"])
            with self.assertRaisesRegex(Error, batch.name):
                client.submit("o1")
            with self.assertRaisesRegex(Error, "unfinished"):
                client.clean()

    def test_missing_pool_is_unknown_while_there_may_be_a_live_job(self):
        batch = self.pending()
        hidden = batch.rename(self.root / "invisible")
        with open_study(self.root) as client:
            for attempt in (client.submit, client.run, client.collect, client.clean,
                            lambda: client.collect(batch.name, confirm_ended=True)):
                with self.subTest(attempt=attempt), self.assertRaisesRegex(Error, batch.name):
                    attempt()
            status = client.status()
            self.assertIn(batch.name, status["unreadable"])
            self.assertNotIn("praxic run", str(status["next"]))
            self.assertEqual((self.root / "starts").read_text(), "submit\n")
            hidden.rename(batch)
            self.assertTrue(client.collect(batch.name)[batch.name]["running"])

    def test_missing_pool_confirmation_cannot_override_a_live_job(self):
        batch = self.pending()
        batch.rename(self.root / "quarantine")
        self.script("squeue", "exit 1")
        self.script("sacct", f"echo '11|praxic-{batch.name}|RUNNING'")
        with self.assertRaisesRegex(Error, "active jobs"):
            self.study.collect(batch.name, confirm_ended=True)
        self.script("sacct", "")
        for reply in ("echo 11 PENDING", f"echo 11 RUNNING praxic-{batch.name}",
                      f"echo 12 RUNNING praxic-{batch.name}-2"):
            self.script("squeue", reply)
            with self.subTest(reply=reply), self.assertRaisesRegex(Error, batch.name):
                self.study.collect(batch.name, confirm_ended=True)
            self.assertEqual(self.study.batches.active(), [batch])
        self.script("squeue", "echo 12 RUNNING unrelated")
        self.assertFalse(self.study.collect(batch.name, confirm_ended=True)[batch.name]["succeeded"])

    def test_missing_pool_can_be_released_while_the_queue_is_unreachable(self):
        batch = self.pending()
        batch.rename(self.root / "quarantine")
        self.script("squeue", "echo offline >&2; exit 1")
        report = self.study.collect(batch.name, confirm_ended=True)[batch.name]
        self.assertIn("offline", report["warnings"][0])
        self.assertEqual(self.study.batches.active(), [])

    def test_cached_directory_miss_is_not_a_moved_pool(self):
        batch = self.pending()
        self.script("squeue", "")
        exists = Path.exists
        with (patch.object(Path, "exists", lambda p: False if p == batch else exists(p)),
              self.assertRaisesRegex(Error, batch.name)):
            self.study.collect(batch.name, confirm_ended=True)
        self.assertEqual(self.study.batches.active(), [batch])

    def test_any_damaged_pool_can_be_set_aside_with_all_its_files(self):
        s = self.study
        for file, content in (("logs", None), ("additions/stray", "x"), ("manifest.json", None), ("manifest.json", "{"),
                              ("manifest.json", '{"format": 3}'),
                              ("entries/1", "{"), ("results", None)):
            with self.subTest(file=file, content=content):
                self.script("squeue", "")
                self.commands("echo {n:value} > {o}", 3)
                batch = s.home / "batches" / s.submit("o0", fresh=True)["pool"]
                path = batch / file
                path.parent.mkdir(exist_ok=True)
                if content is not None:
                    path.write_text(content)
                elif path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
                with self.assertRaisesRegex(Error, batch.name):
                    s.run("o0")
                self.assertTrue(batch.exists())
                for live in ("echo 11 RUNNING", f"echo 12 RUNNING praxic-{batch.name}-2"):
                    self.script("squeue", live)
                    with self.assertRaisesRegex(Error, "active jobs"):
                        s.collect(batch.name, set_aside=True)
                self.script("squeue", "")
                beat = batch / "workers/remote"
                beat.write_text("{")  # Even an unreadable sign of life counts while it is recent.
                with self.assertRaisesRegex(Error, "active work"):
                    s.collect(batch.name, set_aside=True)
                beat.unlink()
                report = s.collect(batch.name, set_aside=True)[batch.name]
                self.assertFalse(report["succeeded"])
                self.assertIn(f"set-aside/{batch.name}", report["stopped"])
                self.assertTrue((s.home / "set-aside" / batch.name / "job.sh").exists())
                self.assertEqual(s.run("o0", fresh=True)["ran"], ["w0"])

    def test_a_file_that_is_briefly_hidden_costs_no_results(self):
        s = self.study
        batch = self.pending()
        engine.work(batch, slot=0)
        self.script("squeue", "")
        hidden = (batch / "results").rename(self.root / "hidden")
        with self.assertRaisesRegex(Error, "--set-aside"):
            s.collect(batch.name, confirm_ended=True)
        self.assertTrue(batch.exists())
        hidden.rename(batch / "results")
        self.assertTrue(s.collect(batch.name, confirm_ended=True)[batch.name]["succeeded"])
        self.assertEqual(s.run("o0")["ran"], [])

    def test_a_pool_that_was_moved_back_can_be_set_aside_again(self):
        s = self.study
        batch = self.pending()
        self.script("squeue", "")
        s.collect(batch.name, set_aside=True)
        kept = s.home / "set-aside" / batch.name
        shutil.copytree(kept, batch)
        s.collect(batch.name, set_aside=True)
        self.assertEqual(len(list(kept.parent.iterdir())), 2)
        self.assertEqual(s.batches.active(), [])

    def test_a_pool_that_was_moved_back_can_still_be_collected(self):
        s = self.study
        batch = self.pending()
        added = s.add(batch.name, "o1")["batch"]
        engine.work(batch, slot=0)
        self.script("squeue", "")
        s.collect(batch.name, set_aside=True)
        kept = s.home / "set-aside" / batch.name
        kept.rename(batch)
        self.assertEqual(s.run("o2")["ran"], ["w2"])  # Until someone names it, it is only a folder.
        report = s.collect(batch.name)[batch.name]
        self.assertTrue(report["succeeded"])
        self.assertEqual(report["job_ids"], ["11"])
        self.assertEqual(report["additions"][added]["ran"], ["w1"])

    def test_a_pool_that_was_moved_back_cannot_take_work_from_another(self):
        s = self.study
        first = self.pending()
        self.script("squeue", "")
        s.collect(first.name, set_aside=True)
        second = s.submit("o0")["pool"]
        (s.home / "set-aside" / first.name).rename(first)
        with self.assertRaisesRegex(Error, f"{second} already holds 'w0'"):
            s.collect(first.name)
        self.assertEqual([p.name for p in s.batches.active()], [second])

    def test_a_pool_without_known_jobs_needs_confirmation(self):
        s = self.study
        batch = self.pending()
        self.script("squeue", "")
        s.collect(batch.name, set_aside=True)
        (s.home / "set-aside" / batch.name).rename(batch)
        (batch / "jobs.json").unlink()
        report = s.collect(batch.name)[batch.name]
        self.assertTrue(report["running"])
        self.assertIn("--confirm-ended", str(report["warnings"]))
        self.assertFalse(s.collect(batch.name, confirm_ended=True)[batch.name]["running"])

    def test_a_damaged_pool_holds_up_only_its_own_work(self):
        s = self.study
        damaged = self.pending()
        (damaged / "manifest.json").write_text("{")
        healthy = stranded(s, "o1")
        engine.work(healthy)
        with self.assertRaisesRegex(Error, damaged.name):
            s.collect()
        self.assertEqual(s.read("o1"), b"1\n")
        self.assertEqual(s.batches.active(), [damaged])
        s.value("unrelated", 1)
        self.assertEqual(s.run("o2")["ran"], ["w2"])
        for attempt in (s.run, s.submit):
            with self.assertRaisesRegex(Error, damaged.name):
                attempt("o0")

    def test_a_submission_from_another_host_is_unknown_not_over(self):
        s = self.study
        batch = self.pending()
        s.batches.state.update(batch.name, submitter={"host": "elsewhere", "pid": 1, "start_ticks": 1}, jobs=[])
        self.script("squeue", "")
        with self.assertRaisesRegex(Error, "elsewhere.*confirm-ended"):
            s.collect()
        self.assertFalse(s.collect(batch.name, confirm_ended=True)[batch.name]["running"])

    def test_pools_of_an_earlier_version_are_shown_and_stop_changes(self):
        s = self.study
        batch = self.pending()
        path = batch / "manifest.json"
        path.write_text(path.read_text().replace(f'"format":{engine.BATCH_FORMAT}', '"format":7'))
        downgrade(s, 10)
        with open_study(self.root, read_only=True) as reader:
            status = reader.status()
            self.assertIn(batch.name, status["unreadable"])
            self.assertIn(f"Collect {batch.name} with the version that submitted it", status["next"])
        for change in (lambda: s.value("x", 1), s.run, s.collect):
            with self.assertRaisesRegex(Error, f"{batch.name}.*version that submitted"):
                change()
        self.assertEqual(s.records.version, 10)
        shutil.rmtree(batch)
        (s.home / "unreported").mkdir()
        (s.home / "unreported/unread").touch()
        with self.assertRaisesRegex(Error, "unread"):
            s.value("x", 1)
        shutil.rmtree(s.home / "unreported")
        s.value("x", 1)
        self.assertEqual(s.records.version, VERSION)

    def test_confirmation_waits_for_a_local_run_on_another_host(self):
        s = self.study
        batch = self.pending()
        self.script("squeue", "")
        other = stranded(s, "o1", host="elsewhere")
        with self.assertRaisesRegex(Error, f"{other.name}.*elsewhere"):
            s.collect(batch.name, confirm_ended=True)
        s.collect(other.name, confirm_ended=True)
        self.assertFalse(s.collect(batch.name, confirm_ended=True)[batch.name]["running"])

    def test_cancel_reaches_every_known_job_when_the_queue_fails(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", f"echo x >> {self.root}/n; echo $((10 + $(wc -l < {self.root}/n)))")
        batch = self.study.submit(jobs=2)["pool"]
        self.script("squeue", "exit 1")
        self.script("sacct", "echo '11|job|RUNNING'")
        self.script("scancel", f'echo "$@" > {self.root}/cancelled')
        self.study.cancel(batch)
        self.assertEqual((self.root / "cancelled").read_text(), "11 12\n")

    def test_unlisted_local_worker_still_owns_its_pool(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"touch {entered}; read x < {gate}; echo ok > {{o}}", 1)
        worker = self.start("run", "o0")
        self.wait_for(entered.exists)
        batch, = self.study.batches.active()
        try:
            with unlisted(batch), open_study(self.root) as client:
                self.assertEqual(client.status()["operations"][batch.name]["w0"], "running")
                with self.assertRaisesRegex(Error, batch.name):
                    client.submit("o0")
        finally:
            gate.write_text("go\n")
            _, stderr = worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0, stderr)
        self.assertEqual(self.study.read("o0"), b"ok\n")

    def test_archive_rename_is_enough_after_an_interrupted_collector(self):
        batch = self.pending()
        self.script("squeue", "")
        self.script("sacct", "echo '11|worker|CANCELLED'")
        rename = Path.rename

        def interrupt(path, destination):
            result = rename(path, destination)
            if path == batch:
                raise KeyboardInterrupt
            return result

        with patch.object(Path, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
            self.study.collect()
        with open_study(self.root) as client:
            self.assertFalse(client.status()["running"])
            self.assertEqual(client.collect()[batch.name]["unfinished"], ["w0"])
            self.assertEqual(client.run("o0")["ran"], ["w0"])

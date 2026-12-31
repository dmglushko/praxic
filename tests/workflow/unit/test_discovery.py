"""A pool must survive a fresh client's incomplete directory listing."""

import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from praxic import Error, open_study, text
from praxic.graph.records import VERSION
from praxic.workflow import engine, submission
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
        self.script("sbatch", "echo 11")  # A real worker could still be running below.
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

    def test_set_aside_preserves_broken_files_and_rebuilds_receipts_from_the_study(self):
        s = self.study
        read = Path.read_bytes
        for damage in ("directory", "unreadable", "null", "[]", '{"jobs":false}', '{"jobs":["11"],"outcomes":[]}',
                       '{"jobs":["11"],"outcomes":{"0":[]}}', '{"jobs":["11"],"request":{"name":1}}'):
            with self.subTest(damage=damage):
                batch = self.pending()
                jobs = batch / "jobs.json"
                if damage == "directory":
                    jobs.unlink()
                    jobs.mkdir()
                elif damage != "unreadable":
                    jobs.write_text(damage)
                (batch / "imported.json").mkdir()

                def read_file(path, denied=jobs if damage == "unreadable" else None):
                    if path == denied:
                        raise PermissionError
                    return read(path)

                with patch.object(Path, "read_bytes", read_file):
                    self.assertIsNone(submission.announced(batch).jobs)
                    with self.assertRaisesRegex(Error, "active jobs"):
                        s.collect(batch.name, set_aside=True)
                    self.script("squeue", "")
                    self.script("sacct", "echo '11|another|COMPLETED'")
                    s.collect(batch.name, set_aside=True)
                kept = s.home / "set-aside" / batch.name
                self.assertEqual(s.batches.active(), [])
                self.assertTrue(next(kept.glob("imported.json.previous-*")).is_dir())
                self.assertEqual(next(kept.glob("jobs.json.previous-*")).is_dir(), damage == "directory")
                restored = submission.announced(kept)
                self.assertEqual(restored.jobs, ["11"])
                self.assertEqual(restored.outcomes["disputes"], {"11": "another"})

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
        (first / "manifest.json").write_text("{")
        with self.assertRaisesRegex(Error, "holds no work"):
            s.collect(first.name)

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
        (batch / "jobs.json").unlink()  # No reply has reached either the records or the workers yet.
        s.batches.state.update(batch.name, submitter={"host": "elsewhere", "pid": 1, "start_ticks": 1}, jobs=[])
        self.script("squeue", "")
        report = s.collect()[batch.name]
        self.assertTrue(report["running"])
        self.assertRegex(str(report["warnings"]), "elsewhere.*confirm-ended")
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
        (s.home / "unreported/no-report").touch()
        (s.home / "history/unread").mkdir(parents=True)
        (s.home / "history/unread/report.json").write_text("{}")
        with self.assertRaisesRegex(Error, "unread"):
            s.value("x", 1)
        shutil.rmtree(s.home / "unreported")
        s.value("x", 1)
        self.assertEqual(s.records.version, VERSION)

    def failed_unread(self):
        """A failure in the archive that no caller has seen."""
        self.commands("test {n:value} = 1 && echo ok > {o}", 2)
        batch = stranded(self.study, "o0")
        engine.work(batch)
        self.study.batches.defer = True
        self.study.collect(batch.name)
        self.study.batches.defer = False
        self.study.batches._delivered.clear()
        return self.study.home / "history" / batch.name

    def test_an_unread_failure_in_an_older_study_is_not_unfinished_work(self):
        archived = self.failed_unread()
        s = self.study
        downgrade(s, 12)
        report = s.extract(self.root / "part", ["o0"])
        self.assertNotIn("unknown_pools", report["part"])
        self.assertNotIn("could not be read there", text.render("extract", report))
        self.assertEqual(s.status()["running"], [])
        self.assertEqual(s.status()["next"], [f"Collect {archived.name} with the version that submitted it"])
        with self.assertRaisesRegex(Error, archived.name):
            s.value("extra", 1)

    def test_a_lost_or_damaged_report_neither_blocks_work_nor_hides_the_failure(self):
        for damage in (lambda f: shutil.rmtree(f), lambda f: (f / "report.json").write_text("")):
            with self.subTest(damage=damage):
                archive = self.failed_unread()
                damage(archive)
                self.assertEqual(self.study.run("o1", fresh=True)["ran"], ["w1"])
                report = self.study.collect()[archive.name]
                self.assertFalse(report["succeeded"])
                self.assertEqual(report["operations"], {"w0": "failed"})
                self.assertIn("cannot be read", report["stopped"])
                self.assertEqual(self.study.collect(), {})

    def test_an_archived_pool_can_be_moved_back(self):
        archive = self.failed_unread()
        archive.rename(self.study.batches.path(archive.name))
        self.assertIn("w0", self.study.collect(archive.name)[archive.name]["failed"])

    def test_a_report_damaged_before_the_archive_was_noted_stops_nobody(self):
        self.commands("exit {n:value}", 3)
        batch = stranded(self.study, "o2")
        engine.work(batch)
        with patch.object(self.study.batches.state, "archive", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.study.collect(batch.name)
        (self.study.home / "history" / batch.name / "report.json").write_text("")
        self.assertIn("w1", self.study.run("o1")["failed"])
        self.assertEqual(self.study.collect()[batch.name]["operations"], {"w2": "failed"})

    def test_cancel_reaches_the_jobs_of_a_pool_without_a_manifest(self):
        self.script("scancel", f'echo "$@" > {self.root}/cancelled')
        batch = self.pending()
        manifest = batch / "manifest.json"
        for damage in (lambda: manifest.write_text("{"), manifest.unlink, lambda: shutil.rmtree(batch)):
            damage()
            self.assertIn("manifest", str(self.study.cancel(batch.name)["warnings"]))
            self.assertEqual((self.root / "cancelled").read_text(), "11\n")
            (self.root / "cancelled").unlink()

    def test_a_pool_moved_back_does_not_import_twice(self):
        s = self.study
        self.commands("date +%s%N > {o}", 2)
        batch = stranded(s, "o0", "o1", jobs=["11"])
        self.script("squeue", "echo 11 RUNNING")
        engine.work(batch)
        (batch / "results/1").rename(self.root / "late")
        s.collect(batch.name)
        self.script("squeue", "")
        s.collect(batch.name, set_aside=True)
        s.run("o0", fresh=True)
        newer = s.read("o0")
        s.clean()
        (s.home / "set-aside" / batch.name).rename(batch)
        (self.root / "late").rename(batch / "results/1")
        self.script("sacct", f"echo '11|praxic-{batch.name}|COMPLETED'")
        self.assertEqual(s.collect(batch.name)[batch.name]["ran"], ["w0", "w1"])
        self.assertEqual(s.read("o0"), newer)

    def test_final_job_states_survive_a_move(self):
        s = self.study
        batch = self.pending()
        self.script("squeue", "")
        self.script("sacct", f"echo '11|praxic-{batch.name}|FAILED'")
        with patch.object(s.batches, "_archive", side_effect=OSError("full")), self.assertRaises(Error):
            s.collect(batch.name)
        s.collect(batch.name, set_aside=True)
        self.script("sacct", "")  # Slurm forgot the job.
        (s.home / "set-aside" / batch.name).rename(batch)
        self.assertFalse(s.collect(batch.name)[batch.name]["running"])

    def test_a_dead_submitter_is_forgotten_and_does_not_stop_other_hosts(self):
        s = self.study
        batch = self.pending()
        dead = {**engine._identity(), "start_ticks": 1, "id": "x"}
        s.batches.state.update(batch.name, submitter=dead)
        with patch.object(engine.platform, "node", return_value="login2"):
            self.assertTrue(s.collect(batch.name)[batch.name]["running"])
        s.collect(batch.name)
        self.assertIsNone(s.batches.state.active()[batch.name].submitter)

    def test_a_failed_note_that_submission_ended_does_not_lock_this_process_out(self):
        s = self.study
        batch = self.pending()
        s.batches.state.update(batch.name, submitter={**engine._identity(), "id": "failed to clear"})
        self.assertNotIn("submitting", s.collect(batch.name)[batch.name])

    def test_a_refusal_is_reported_even_if_others_collect_meanwhile(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "echo 'sbatch: error: invalid partition' >&2; exit 1")
        s = self.study
        lock = s.batches.lock

        def crowded(**options):
            if options.get("wait"):
                with open_study(self.root) as other:
                    self.assertTrue(all(r["running"] for r in other.collect().values()))
            return lock(**options)

        with patch.object(s.batches, "lock", crowded), self.assertRaisesRegex(Error, "invalid partition"):
            s.submit()
        self.assertEqual(s.batches.active(), [])

    def test_workers_learn_the_known_jobs_when_a_later_request_is_unclear(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", f"echo x >> {self.root}/n; [ $(wc -l < {self.root}/n) = 1 ] && echo 11")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit(jobs=3)
        told = submission.announced(self.study.batches.active()[0])
        self.assertEqual((told.jobs, told.request["slot"]), (["11"], 1))

    def test_confirmation_does_not_wait_for_a_local_run_on_another_host(self):
        s = self.study
        batch = self.pending()
        self.script("squeue", "")
        other = stranded(s, "o1", host="elsewhere")
        with self.assertRaisesRegex(Error, f"{other.name}.*elsewhere"):
            s.collect(other.name)
        self.assertFalse(s.collect(batch.name, confirm_ended=True)[batch.name]["running"])
        s.collect(other.name, confirm_ended=True)

    def test_cancel_reaches_every_known_job_when_the_queue_fails(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", f"echo x >> {self.root}/n; echo $((10 + $(wc -l < {self.root}/n)))")
        batch = self.study.submit(jobs=2)["pool"]
        self.script("squeue", "exit 1")
        self.script("sacct", f"echo '11|praxic-{batch}|RUNNING'")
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
        self.script("sacct", f"echo '11|praxic-{batch.name}|CANCELLED'")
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

"""A pool must survive a fresh client's incomplete directory listing."""

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from praxic import Error, open_study
from praxic.workflow import engine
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

    def test_confirm_only_the_moved_pool_after_a_collision(self):
        s = self.study
        first = self.pending()
        index = s.home / "active-pools.json"
        # A stale valid list and an incomplete listing hid the original.
        index.write_text("[]")
        self.script("sbatch", "echo 12")
        with unlisted(first):
            second = first.parent / s.submit("o0")["pool"]
        engine.work(first, slot=0)
        engine.work(second, slot=0)
        self.script("squeue", "")
        with self.assertRaisesRegex(Error, "move one out.*--confirm-ended"):
            s.collect(first.name)
        held = second.rename(self.root / "quarantine")
        with self.assertRaisesRegex(Error, f"collect {second.name} --set-aside"):
            s.collect(first.name, confirm_ended=True)
        self.assertIn(second.name, json.loads(index.read_bytes()))
        release = s.collect(second.name, confirm_ended=True)[second.name]
        self.assertFalse(release["running"])
        self.assertFalse(release["succeeded"])
        self.assertIn("no results", release["stopped"])
        self.assertTrue((held / "manifest.json").is_file())
        self.assertEqual(json.loads(index.read_bytes()), [first.name])
        self.assertTrue(s.collect(first.name)[first.name]["succeeded"])
        self.assertEqual(s.read("o0"), b"0\n")
        self.assertEqual(s.run("o0")["ran"], [])
        self.assertEqual(json.loads(index.read_bytes()), [])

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
        for file, content in (("logs", None), ("submitting.json", '{"slot": 0, "name": []}'),
                              ("additions/stray", "x"), ("manifest.json", None), ("manifest.json", "{"),
                              ("manifest.json", '{"format": 3}'),
                              ("imported.json", "{"), ("entries/1", "{"), ("results", None)):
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

    def test_confirmation_waits_for_a_local_run_on_another_host(self):
        s = self.study
        batch = self.pending()
        self.script("squeue", "")
        other = s._batch(s._plan("o1"))
        with patch.object(engine.platform, "node", return_value="elsewhere"):
            engine.register_launcher(other)
        with self.assertRaisesRegex(Error, f"{other.name}.*elsewhere"):
            s.collect(batch.name, confirm_ended=True)
        s.collect(other.name, confirm_ended=True)
        self.assertFalse(s.collect(batch.name, confirm_ended=True)[batch.name]["running"])

    def test_damaged_delivery_notes_only_repeat_a_report(self):
        batch = self.pending()
        (batch / "delivered.json").write_text("{")
        engine.work(batch, slot=0)
        self.script("squeue", "")
        self.assertTrue(self.study.collect(batch.name, confirm_ended=True)[batch.name]["succeeded"])

    def test_cancel_reaches_every_known_job_when_the_queue_fails(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", f"echo x >> {self.root}/n; echo $((10 + $(wc -l < {self.root}/n)))")
        batch = self.study.submit(jobs=2)["pool"]
        self.script("squeue", "exit 1")
        self.script("sacct", "echo '11|job|RUNNING'")
        self.script("scancel", f'echo "$@" > {self.root}/cancelled')
        self.study.cancel(batch)
        self.assertEqual((self.root / "cancelled").read_text(), "11 12\n")

    def test_move_a_damaged_list_aside_after_shutdown_to_rebuild_from_visible_pools(self):
        batch = self.pending()
        index = self.study.home / "active-pools.json"
        index.write_text('["broken')
        with self.assertRaisesRegex(Error, "active-pools.json.*move"):
            self.study.collect()
        self.script("squeue", "")
        self.script("sacct", "echo '11|demo|CANCELLED'")
        index.rename(self.root / "damaged")
        report = self.study.collect()[batch.name]
        self.assertEqual(report["unfinished"], ["w0"])
        self.assertEqual(json.loads(index.read_bytes()), [])
        self.assertEqual((self.root / "damaged").read_text(), '["broken')

    def test_a_missing_or_damaged_index_cannot_replace_an_unlisted_pool(self):
        batch = self.pending()
        read = Path.read_bytes
        index = self.study.home / "active-pools.json"
        original = read(index)
        for reply in (None, b"{", b'[".."]', b"null"):
            def missing(path, reply=reply):
                if path != index:
                    return read(path)
                if reply is None:
                    raise FileNotFoundError(path)
                return reply

            with self.subTest(reply=reply), unlisted(batch), patch.object(Path, "read_bytes", missing):
                with self.assertRaisesRegex(Error, "active pool"):
                    self.study.submit("o0")
            self.assertEqual(read(index), original)
        self.assertEqual((self.root / "starts").read_text(), "submit\n")

    def test_a_visible_earlier_pool_is_remembered_after_a_poll(self):
        batch = self.pending()
        (self.study.home / "active-pools.json").unlink()
        with open_study(self.root, read_only=True) as reader:
            self.assertIn(batch.name, reader.status()["running"])
        self.assertFalse((self.study.home / "active-pools.json").exists())
        self.assertTrue(self.study.collect(batch.name)[batch.name]["running"])
        with unlisted(batch), open_study(self.root) as client, self.assertRaisesRegex(Error, batch.name):
            client.run("o0")

    def test_incomplete_index_read_and_stale_listing_are_not_an_empty_study(self):
        batch = self.pending()
        read = Path.read_bytes

        def stale(path):
            return b"[]" if path.name == "active-pools.json" else read(path)

        with unlisted(batch), patch.object(Path, "read_bytes", stale):
            with self.assertRaisesRegex(Error, "incomplete"):
                self.study.submit("o0")
        self.assertEqual((self.root / "starts").read_text(), "submit\n")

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

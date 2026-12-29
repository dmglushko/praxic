"""Simulate delayed directory metadata without changing a real worker's view."""

import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from praxic import Error, Graph, open_study
from praxic.workflow import engine
from tests.workflow.helpers import SlurmCase


@contextmanager
def hidden_workers(batch):
    read, listing = Path.read_bytes, Path.iterdir

    def stale_read(path):
        if path == batch / "workers/launcher":
            raise FileNotFoundError(path)
        return read(path)

    def stale_listing(path):
        return iter(()) if path == batch / "workers" else listing(path)

    with patch.object(Path, "read_bytes", stale_read), patch.object(Path, "iterdir", stale_listing):
        yield


class Ownership(SlurmCase):
    def test_idle_worker_survives_delayed_registration_and_listing(self):
        self.commands("echo ok > {o}", 2)
        worker = self.start("run", "w0", "--idle-seconds", "55")
        s = self.study
        self.wait_for(lambda: any((p / "results/0").exists() for p in s.batches.active()))
        batch, = s.batches.active()
        pool = batch.name
        host = engine.platform.node()
        with hidden_workers(batch):
            with patch.object(engine.platform, "node", return_value="login-node"):
                with self.assertRaisesRegex(Error, host):
                    s.collect(pool)
                status = s.status()
                self.assertEqual(status["pools"][pool]["remote_host"], host)
                self.assertIn("may lag", str(status["warnings"]))
                self.assertNotIn("praxic collect", str(status["next"]))
                with self.assertRaisesRegex(Error, host):
                    s.run("o0")
                with self.assertRaisesRegex(Error, host):
                    s.value("cannot-edit", 1)
            self.assertTrue(s.collect(pool)[pool]["running"])
            with self.assertRaisesRegex(Error, "still has active"):
                s.collect(pool, confirm_ended=True)
        self.assertIsNone(worker.poll())
        self.assertTrue(batch.exists())
        s.add(pool, "w1")
        s.close_pool(pool)
        out, err = worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0, err)
        self.assertTrue(json.loads(out)["succeeded"])
        self.assertTrue(s.check()["current"])

    def test_startup_has_an_owner_before_any_worker_is_visible(self):
        self.commands("echo ok > {o}", 1)
        batch = self.study._batch(self.study._plan(), local=True)
        with hidden_workers(batch):
            with patch.object(engine.platform, "node", return_value="login-node"):
                with self.assertRaisesRegex(Error, "Manage it on"):
                    self.study.collect()
            self.assertTrue(self.study.collect()[batch.name]["running"])

    def test_missing_legacy_owner_prevents_collection_and_edits_until_confirmed(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        with patch.object(engine.platform, "node", return_value="compute"):
            engine.register_launcher(batch)
        s = self.study
        with hidden_workers(batch):
            for act in (s.collect, s.run, s.submit, lambda: s.value("cannot-edit", 1)):
                with self.assertRaisesRegex(Error, "owner.*confirm-ended"):
                    act()
            status = s.status()
            self.assertIn("owner", status["unreadable"][batch.name])
            self.assertNotIn("praxic collect", str(status["next"]))
            self.assertFalse((batch / "imported.json").exists())
            result = s.collect(batch.name, confirm_ended=True)[batch.name]
            self.assertTrue(result["confirmed_ended"])
            self.assertEqual(result["unfinished"], ["w0"])

    def test_no_abbreviated_override_or_other_long_options(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        with patch.object(engine.platform, "node", return_value="compute"):
            engine.register_launcher(batch)
        for args in (("collect", batch.name, "--c"), ("collect", batch.name, "--confirm-end"),
                     ("--roo", str(self.root), "status"), ("run", "--cor", "1")):
            proc = self.start(*args)
            out, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 2, out)
            self.assertIn("usage:", err)
            self.assertTrue(batch.exists())

    def test_failed_local_import_can_be_retried_in_the_same_process(self):
        self.commands("echo ok > {o}", 1)
        s = self.study
        with patch.object(s, "_import", side_effect=Error("import interrupted")):
            with self.assertRaisesRegex(Error, "import interrupted"):
                s.run()
        batch, = s.batches.active()
        self.assertTrue(s.collect(batch.name)[batch.name]["succeeded"])
        self.assertEqual(s.read("o0"), b"ok\n")

    def test_verify_leaves_an_absent_digest_cache_absent(self):
        s = self.study
        s.file(self.write("source", "text"))
        s.digests.close()
        cache = s.home / "digests.db"
        cache.unlink()
        proc = self.start("verify")
        _, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, err)
        self.assertFalse(cache.exists())

    def test_graph_edits_do_not_bypass_the_study_guard(self):
        self.commands("echo ok > {o}", 1)
        before = list((self.study.home / "blobs").rglob("*"))
        with Graph(self.root, read_only=True) as graph, self.assertRaisesRegex(Error, "read-only"):
            graph.value("cannot-edit", 42)
        self.assertEqual(list((self.study.home / "blobs").rglob("*")), before)
        self.study._batch(self.study._plan(), local=True)
        with patch.object(engine.platform, "node", return_value="login-node"):
            with Graph(self.root) as graph, self.assertRaisesRegex(Error, "open_study"):
                graph.value("cannot-edit", 42)
            with open_study(self.root, read_only=True) as reader:
                self.assertNotIn("cannot-edit", reader.names())

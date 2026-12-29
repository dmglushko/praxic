"""Cross-process observations of the batch lifecycle, using only temporary studies."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from praxic import Error, open_study
from praxic.workflow import engine
from tests.workflow.helpers import SOURCE, SlurmCase


class Lifecycle(SlurmCase):
    def script(self, name, body):
        path = self.home / name
        path.write_text("#!/bin/sh\nset -e\n" + body + "\n")
        path.chmod(0o755)

    def start(self, *args, code=None):
        cmd = ["-c", code] if code else ["-m", "praxic", "--json", *args]
        proc = subprocess.Popen([sys.executable, *cmd], cwd=self.root, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(SOURCE)})
        self.addCleanup(proc.communicate)
        self.addCleanup(proc.kill)
        return proc

    def wait_for(self, condition):
        until = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), until)

    def test_another_host_cannot_archive_a_waiting_local_run(self):
        self.commands("echo {n:value} > {o}", 2)
        s = self.study
        worker = self.start("run", "o0", "--idle-seconds", "60")
        self.wait_for(lambda: any(p.get("w0") == "finished" for p in s.status()["operations"].values()))
        batch, = s.batches.active()
        pool = batch.name
        host = engine.platform.node()
        with mock.patch.object(engine.platform, "node", return_value="second-host"):
            with self.assertRaisesRegex(Error, host):
                s.collect(pool)
            for action in (s.collect, s.run, s.submit, lambda: s.add(pool, "o1"),
                           lambda: s.close_pool(pool), lambda: s.cancel(pool), lambda: s.value("v", 1)):
                with self.subTest(action=action), self.assertRaisesRegex(Error, host):
                    action()
            status = s.status()
            self.assertEqual(status["pools"][pool]["remote_host"], host)
            self.assertIn(host, " ".join(status["next"]))
            self.assertFalse(status["pools"][pool]["closed"])
            self.assertIsNone(s.run_of("o0"))
            self.assertTrue((batch / "workers/launcher").exists())
            self.assertFalse((batch / "imported.json").exists())
        self.assertTrue(s.collect(pool)[pool]["running"])
        added = s.add(pool, "o1")["batch"]
        s.close_pool(pool)
        out, err = worker.communicate(timeout=10)
        self.assertEqual(worker.returncode, 0, err)
        self.assertEqual(json.loads(out)["additions"][added]["ran"], ["w1"])

    def test_local_owner_is_visible_as_soon_as_the_pool_is(self):
        self.commands("echo ok > {o}", 1)
        published = []
        publish = engine._publish

        def watch(path, *args, **kwargs):
            result = publish(path, *args, **kwargs)
            if path.name == "manifest.json":
                with mock.patch.object(engine.platform, "node", return_value="second-host"):
                    with open_study(self.root, read_only=True) as reader:
                        published.append(reader.status()["pools"][path.parent.name].get("remote_host"))
            return result

        with mock.patch.object(engine, "_publish", watch):
            self.study.run()
        self.assertEqual(published, [engine.platform.node()])

    def test_confirm_one_stranded_pool_without_touching_the_other(self):
        self.commands("true > {o}", 2)
        s = self.study
        first, second = [s._batch(s._plan(name)) for name in ("o0", "o1")]
        with mock.patch.object(engine.platform, "node", return_value="compute"):
            for batch in (first, second):
                engine.register_launcher(batch)
        cli = self.start("collect", first.name, "--confirm-ended")
        out, err = cli.communicate(timeout=10)
        self.assertEqual(cli.returncode, 1)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)[first.name]["unfinished"], ["w0"])
        self.assertEqual(s.batches.unreported(), [])
        self.assertEqual(s.batches.active(), [second])
        with self.assertRaisesRegex(Error, "compute"):
            s.collect(second.name)

    def test_only_explicit_confirmation_releases_an_unreachable_local_run(self):
        self.commands("echo ok > {o}", 1)
        s = self.study
        batch = self.batch()
        engine.work(batch)
        launcher = engine.register_launcher(batch)
        with self.assertRaisesRegex(Error, "still has active"):
            s.collect(batch.name, confirm_ended=True)
        with mock.patch.object(engine.platform, "node", return_value="other-host"):
            with self.assertRaisesRegex(Error, "confirm-ended"):
                s.collect(batch.name)
            self.assertTrue(launcher.exists())
            listing = os.listdir
            with mock.patch.object(os, "listdir", lambda p: [] if p == batch / "results" else listing(p)):
                with self.assertRaisesRegex(Error, "results/0"):
                    s.collect(batch.name, confirm_ended=True)
            report = s.collect(batch.name, confirm_ended=True)[batch.name]
        self.assertTrue(report["confirmed_ended"])
        self.assertEqual(s.read("o0"), b"ok\n")

    def test_remote_worker_without_launcher_is_distinct_from_a_slurm_worker(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        (batch / "workers" / "worker").write_text(json.dumps({"host": "remote", "beat": 1}))
        with self.assertRaisesRegex(Error, "remote"):
            self.study.collect(batch.name)
        self.assertEqual(self.study.status()["operations"][batch.name], {"w0": "queued"})
        (batch / "jobs.json").write_text("[\"11\"]")
        engine.save(batch / "capacity.json", [dict(kind=1, cores=1, nodes=1, gpus=0, memory=2048,
                                                    minutes=60, partition=None)])
        self.script("squeue", "")
        self.script("sacct", "echo '11|work|COMPLETED'")
        self.assertEqual(self.study.collect(batch.name)[batch.name]["unfinished"], ["w0"])

    def test_remote_status_uses_recent_claims_but_never_expires_the_pool(self):
        self.commands("echo {n:value} > {o}", 3)
        s = self.study
        batch = self.batch()
        engine.work(batch)
        for index in ("1", "2"):
            (batch / "results" / index).unlink()
        worker = {"id": "remote-worker", "host": "compute", "beat": 1}
        beat = batch / "workers" / worker["id"]
        beat.write_text(json.dumps(worker))
        (batch / "claims/1.1").write_text(json.dumps(worker))
        s.digests.close()
        (s.home / "digests.db").unlink()
        cli = self.start("status")
        out, err = cli.communicate(timeout=10)
        self.assertEqual(cli.returncode, 0, err)
        status = json.loads(out)
        self.assertFalse((s.home / "digests.db").exists())
        self.assertEqual(status["pools"][batch.name]["remote_host"], "compute")
        self.assertEqual(status["operations"][batch.name],
                         {"w0": "finished", "w1": "running", "w2": "queued"})
        os.utime(beat, (1, 1))
        with open_study(self.root, read_only=True) as reader:
            self.assertEqual(reader.status()["operations"][batch.name]["w1"], "queued")
            with self.assertRaisesRegex(Error, "read-only"):
                reader.collect(batch.name, confirm_ended=True)
            with self.assertRaisesRegex(Error, "read-only"):
                reader.value("x", 1)
        with self.assertRaisesRegex(Error, "compute"):
            s.collect(batch.name)

    def test_full_log_and_missing_log_are_explicit(self):
        self.commands("echo first; head -c 5000 /dev/zero; echo last; exit 23; true > {o}", 1)
        self.study.template("large", "true {x}", outputs=["x"], resources={"cores": 2})
        self.study.use("large", name="big")
        report = self.study.run(cores=1)
        self.assertNotIn("first", report["failed"]["w0"]["log"])
        log, = report["logs"]["w0"]
        self.assertTrue((self.root / report["archive"] / log).read_bytes().startswith(b"first"))
        self.assertEqual(report["logs"]["big"], [])

    def test_dead_job_reports_accounting_and_worker_log(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "echo 45")
        self.script("squeue", "")
        self.script("sacct", "echo '45|job|TIMEOUT'")
        name = self.study.submit()["batch"]
        batch, = engine.batches(self.study.home)
        (batch / "logs" / "slurm-45").write_text("worker stopped")
        report = self.study.collect(name)[name]
        self.assertEqual(report["operations"], {"w0": "unfinished"})
        self.assertIn("TIMEOUT", report["stopped"])
        self.assertIn("logs/slurm-45", report["worker_logs"])
        self.assertEqual(self.study.collect(name)[name], report)

    def test_bad_result_during_a_live_batch_still_imports_other_results(self):
        self.commands("echo {n:value} > {o}", 2)
        batch = self.batch()
        engine.work(batch)
        path = batch / "results" / "0"
        launcher = engine.register_launcher(batch)
        original = path.read_bytes()
        result = json.loads(original)
        bad_input = json.dumps({**result, "inputs": {"n": 123}}).encode()
        bad_reuse = json.dumps({"status": "reused", "run": 100000, "outputs": result["outputs"]}).encode()
        for bad in (bad_input, bad_reuse, b'{', b'{}', b'{"status":"ran"}', b'{"status":"failed"}', b'null', b'\xff'):
            with self.subTest(bad=bad):
                path.write_bytes(bad)
                report = self.study.collect(batch.name)[batch.name]
                self.assertIn("results/0", report["failed"]["w0"]["error"])
                self.assertNotIn("archive", report)
                self.assertEqual(self.study.read("o1"), b"1\n")
        path.write_bytes(original)
        launcher.unlink()
        self.assertEqual(self.study.collect(batch.name)[batch.name]["ran"], ["w0", "w1"])

    def test_failed_cancel_keeps_reservation_and_late_result(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        self.script("scancel", "echo refused >&2; exit 1")
        name = self.study.submit()["batch"]
        batch, = engine.batches(self.study.home)
        original = engine._publish

        def cancel_before_result(path, result, **options):
            if path.parent.name == "results":
                with open_study(self.root) as other:
                    with self.assertRaisesRegex(Error, "refused"):
                        other.cancel(name)
                    self.assertTrue(other.collect(name)[name]["running"])
            return original(path, result, **options)

        with mock.patch.object(engine, "_publish", cancel_before_result):
            engine.work(batch)
        self.script("squeue", "")
        self.assertEqual(self.study.collect(name)[name]["ran"], ["w0"])
        self.assertEqual(self.study.read("o0"), b"ok\n")

    def test_independent_failure_does_not_stop_named_work_or_consume_notice(self):
        self.commands("test {n:value} != 0 || exit 1; echo yes > {o}", 3)
        bad = self.study._batch(self.study._plan("o0"))
        engine.work(bad)
        self.assertEqual(self.study.run("o1")["ran"], ["w1"])
        self.study.batches.defer = True
        self.study.collect(bad.name)
        self.study.batches.defer = False
        good = self.study.submit("o2")["batch"]
        self.wait_for(lambda: not self.study.collect(good)[good]["running"])
        self.assertEqual(list(self.study.collect(good)), [good])
        self.assertIn(bad.name, self.study.collect())
        self.assertEqual(self.study.collect(), {})

    def test_lost_reply_for_array_element_keeps_the_whole_job_reserved(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", "exit 1")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        batch, = engine.batches(self.study.home)
        self.script("squeue", f"echo 41_0 RUNNING praxic-{batch.name}")
        self.assertTrue(self.study.collect()[batch.name]["running"])
        self.script("squeue", "echo 41_1 PENDING")
        self.assertTrue(self.study.collect()[batch.name]["running"])
        with self.assertRaisesRegex(Error, "still working"):
            self.study.submit()

    def test_reject_incompatible_node_counts_before_queueing(self):
        self.commands("echo hi > {o}", 1, nodes=2)
        with self.assertRaisesRegex(Error, "nodes"):
            self.study.submit(nodes=1)
        self.assertFalse((self.home / "1.args").exists())

    def test_malformed_queue_does_not_release_the_operation(self):
        self.commands("echo hi > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11")
        name = self.study.submit()["batch"]
        with self.assertRaisesRegex(Error, "squeue"):
            self.study.collect()
        self.assertIn(name, self.study.status()["running"])

    def test_collect_does_not_visit_each_old_archive(self):
        history = self.study.home / "history"
        old = history / "old"
        old.mkdir(parents=True)
        glob = Path.glob

        def no_scan(path, *args, **kwargs):
            self.assertNotEqual(path, history)
            return glob(path, *args, **kwargs)

        with mock.patch.object(Path, "glob", no_scan):
            self.assertEqual(self.study.collect(), {})

    def test_collector_killed_on_both_sides_of_import_and_rename(self):
        self.commands("test {n:value} = 0 || exit 1; echo ok > {o}", 2)
        for point in ("before_import", "after_import", "before_rename", "after_rename"):
            with self.subTest(point=point):
                batch = self.study._batch(self.study._plan("o0", "o1", fresh=True))
                engine.work(batch)
                proc = self.start(code=f"""
import os, signal, praxic
from pathlib import Path
study = praxic.open_study()
def stop(where):
    if where == {point!r}:
        os.kill(os.getpid(), signal.SIGKILL)
original_import, original_rename = study._import, Path.rename
def interrupted_import(*args):
    stop('before_import')
    report = original_import(*args)
    stop('after_import')
    return report
def interrupted_rename(path, dest):
    stop('before_rename')
    result = original_rename(path, dest)
    stop('after_rename')
    return result
study._import, Path.rename = interrupted_import, interrupted_rename
study.collect()
""")
                _, error = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, -signal.SIGKILL, error)
                report = self.study.collect()[batch.name]
                self.assertIn("w1", report["failed"])
                self.assertEqual(self.study.read("o0"), b"ok\n")
                self.assertEqual(self.study.collect(), {})
                self.assertEqual(self.study.collect(batch.name)[batch.name], report)

    def test_accounting_says_job_still_active_even_though_queue_is_empty(self):
        self.commands("echo hi > {o}", 1)
        self.script("sbatch", "echo queued >> " + str(self.home / "calls") + "; echo 11")
        self.script("squeue", "")
        self.script("sacct", "echo '11|job|RUNNING'")
        name = self.study.submit()["batch"]
        self.assertTrue(self.study.collect()[name]["running"])
        with self.assertRaisesRegex(Error, "still working"):
            self.study.submit()
        self.assertEqual((self.home / "calls").read_text(), "queued\n")

    def test_kill_between_submission_steps(self):
        self.commands("true > {o}", 1)
        self.script("sbatch", f"echo call >> {self.home}/calls; echo 23")
        self.script("sacct", "")
        for point in ("registered", "intent", "reply", "saved", "cleared"):
            with self.subTest(point=point):
                self.script("squeue", "")
                proc = self.start(code=f"""
import os, signal, praxic
from pathlib import Path
from praxic.workflow import slurm
def stop(stage):
    if stage == {point!r}:
        os.kill(os.getpid(), signal.SIGKILL)
save, call, unlink = slurm._save, slurm._call, Path.unlink
def write(path, value):
    save(path, value)
    stop('intent' if path.name == 'submitting.json' else 'saved' if value else 'registered')
def request(*args):
    reply = call(*args)
    stop('reply')
    return reply
def remove(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    if path.name == 'submitting.json':
        stop('cleared')
slurm._save, slurm._call, Path.unlink = write, request, remove
praxic.open_study().submit()
""")
                _, error = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, -signal.SIGKILL, error)
                batch, = engine.batches(self.study.home)
                if point in ("reply", "saved", "cleared"):
                    self.script("squeue", f"echo 23 PENDING praxic-{batch.name}")
                if point == "registered":
                    # The initial empty list looks the same as a delayed view.
                    with self.assertRaisesRegex(Error, "unknown.*confirm-ended"):
                        self.study.collect()
                else:
                    self.assertTrue(self.study.collect()[batch.name]["running"])
                with self.assertRaises(Error):
                    self.study.submit()
                self.script("squeue", "")
                self.study.collect(batch.name, confirm_ended=True)
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["call"] * 3)

    def test_worker_finishes_before_submit_returns(self):
        self.commands("echo ok > {o}", 1)
        gate = self.root / "gate"
        os.mkfifo(gate)
        self.script("sbatch", f"""
for last do :; done
sh "$last"
touch {self.home}/done
read answer < {gate}
echo 21""")
        self.script("squeue", "")
        first = self.start("submit")
        self.wait_for((self.home / "done").exists)
        try:
            batch, = self.study.status()["running"]
            poll = self.study.collect(batch)[batch]
            self.assertTrue(poll["running"])
            self.assertTrue(poll["submitting"])
            self.assertEqual(self.study.read("o0"), b"ok\n")
        finally:
            gate.write_text("answer\n")
            first.communicate(timeout=10)
        self.assertEqual(self.study.collect()[batch]["job_ids"], ["21"])

    def test_failed_sibling_does_not_stop_a_new_child(self):
        self.commands("test {n:value} != 0 || exit 1; echo ok > {o}", 2)
        batch = self.batch()
        engine.work(batch)
        self.upper("o1", "later")
        self.assertEqual(self.study.run("later")["ran"], ["make-later"])
        self.assertIn("w0", self.study.collect()[batch.name]["failed"])

    def test_cancel_during_submission_stops_later_requests(self):
        self.commands("echo ok > {o}", 1)
        gate = self.root / "gate"
        os.mkfifo(gate)
        self.script("sbatch", f"""
echo call >> {self.home}/calls
if mkdir {self.home}/first 2>/dev/null; then read answer < {gate}; fi
echo 21""")
        self.script("squeue", "")
        first = self.start("submit", "--jobs", "3")
        self.wait_for((self.home / "first").exists)
        try:
            batch, = self.study.status()["running"]
            with self.assertRaisesRegex(Error, "marked"):
                self.study.cancel(batch)
        finally:
            gate.write_text("answer\n")
            first.communicate(timeout=10)
        self.assertEqual((self.home / "calls").read_text(), "call\n")
        self.script("sacct", "echo '21|job|CANCELLED'")
        self.assertIn("cancel", self.study.collect()[batch]["stopped"])

    def test_worker_publication_outweighs_apparent_refusal(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", """
for last do :; done
sh "$last"
echo 'sbatch: error: No such partition' >&2
exit 1""")
        self.script("squeue", "")
        self.script("sacct", "")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit()
        batch, = self.study.collect().values()
        self.assertIn("unconfirmed", batch)
        self.assertEqual(self.study.read("o0"), b"ok\n")

    def test_status_skips_reading_nonclaim_inputs(self):
        self.commands("echo hi > {o}", 10)
        self.study.claim("unsupported", "An assumption")
        original = self.study.contents

        def claims_only(row):
            self.assertEqual(row["kind"], "claim")
            return original(row)

        with mock.patch.object(self.study, "contents", claims_only):
            claim, = self.study.status()["unsupported_claims"]
            self.assertEqual(claim["name"], "unsupported")

    def test_dead_worker_does_not_leave_a_running_claim_in_status(self):
        self.commands(f"echo $$ > {self.root}/pid; exec sleep 60; echo hi > {{o}}", 1)
        launcher = self.start("run")
        pid = self.root / "pid"
        self.wait_for(lambda: pid.exists() and pid.read_text())
        launcher.kill()
        launcher.wait(timeout=10)
        try:
            batch, = self.study.status()["running"]
            self.wait_for(lambda: self.study.status()["operations"][batch]["w0"] == "unfinished")
            report = self.study.collect(batch)[batch]
            self.assertIn("No workers", report["stopped"])
            self.assertTrue(report["logs"]["w0"])
        finally:
            try:
                os.kill(int(pid.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_collection_text_distinguishes_empty_and_missing_logs(self):
        self.commands("exit 7; echo ok > {o}", 1)
        self.study.template("large", "true {x}", outputs=["x"], resources={"cores": 2})
        self.study.use("large", name="big")
        batch = self.batch()
        engine.work(batch, cores=1)
        proc = subprocess.run([sys.executable, "-m", "praxic", "collect", batch.name], cwd=self.root,
                              capture_output=True, text=True, timeout=10,
                              env={**os.environ, "PYTHONPATH": str(SOURCE)})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertRegex(proc.stdout, r"w0: logs/[0-9]+-")
        self.assertIn("big: No command log", proc.stdout)

    def test_stale_listing_cannot_hide_a_published_result_at_archive(self):
        self.commands("echo saved > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        name = self.study.submit()["batch"]
        self.assertEqual(self.study.collect()[name]["unfinished"], ["w0"])
        batch, = engine.batches(self.study.home)
        engine.work(batch)
        self.script("squeue", "")
        listing = os.listdir

        def stale(path):
            return [] if path == batch / "results" else listing(path)

        with mock.patch.object(os, "listdir", stale):
            with self.assertRaisesRegex(Error, "results/0"):
                self.study.collect()
        self.assertTrue(batch.exists())
        self.assertEqual(self.study.collect()[name]["ran"], ["w0"])
        self.assertEqual(self.study.read("o0"), b"saved\n")

    def test_import_releases_names_and_an_older_poll_cannot_undo_newer_reuse(self):
        self.commands("echo {n:value} > {o}", 2)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        name = self.study.submit("o0")["batch"]
        batch, = engine.batches(self.study.home)
        engine.work(batch)
        self.study.collect(name)
        self.study.value("w0.n", 3)
        self.assertEqual(self.study.run("o0")["ran"], ["w0"])
        self.study.value("w0.n", 1)
        self.study.run("o1")
        self.assertEqual(self.study.run("o0")["reused"], ["o0"])
        newer = self.study.run_of("o0")["id"]
        self.study.value("w0.n", 0)
        self.study.collect(name)
        self.assertEqual(self.study.run_of("o0")["id"], newer)

    def test_live_batch_failure_leaves_unrelated_targets_alone(self):
        self.commands("test {n:value} != 0 || exit 1; echo ok > {o}", 3)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        name = self.study.submit("o0")["batch"]
        batch, = engine.batches(self.study.home)
        engine.work(batch)
        self.assertIn("w0", self.study.collect(name)[name]["failed"])
        self.assertEqual(self.study.run("o1")["ran"], ["w1"])
        self.script("sbatch", "echo 12")
        self.assertEqual(self.study.submit("o2")["jobs"], ["12"])
        self.assertIn("w0", self.study.collect(name)[name]["failed"])

    def test_interrupted_absence_check_can_be_repeated(self):
        self.commands("echo hi > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "")
        name = self.study.submit()["batch"]
        batch, = engine.batches(self.study.home)
        path = batch / "results" / "0"
        self.script("sacct", "echo '11|job|TIMEOUT'")
        with mock.patch.object(Path, "rmdir", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.study.collect()
        self.assertTrue(path.is_dir())
        self.assertIn(name, self.study.status()["running"])
        self.assertEqual(self.study.collect()[name]["unfinished"], ["w0"])

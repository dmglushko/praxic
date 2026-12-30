"""A collector's view may lag behind a worker on another host."""

import io
import json
import os
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from praxic import Error
from praxic.cli import main
from praxic.workflow import engine, slurm
from tests.workflow.helpers import SlurmCase
from tests.workflow.unit.test_ownership import hidden_workers


class PoolEnd(SlurmCase):
    def collect_cli(self, batch):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = main(["--json", "--root", str(self.root), "collect", batch.name])
        return code, json.loads(out.getvalue())

    def test_idle_local_cli_with_both_owner_lookups_delayed(self):
        self.commands("echo ok > {o}", 1)
        worker = self.start("run", "--idle-seconds", "55", "--cores", "1")
        self.wait_for(lambda: any((b / "results/0").exists() for b in self.study.batches.active()))
        batch, = self.study.batches.active()
        with patch.object(engine.platform, "node", return_value="login"):
            self.assertEqual(self.collect_cli(batch)[0], 2)
            with hidden_workers(batch):
                code, report = self.collect_cli(batch)
                self.assertEqual(code, 2)
                self.assertIn("--confirm-ended", report["error"])
        self.assertIsNone(worker.poll())
        self.assertTrue(batch.exists())
        self.study.close_pool(batch.name)
        self.assertEqual(worker.wait(10), 0)

    def test_idle_slurm_cli_with_delayed_initial_or_partial_job_list(self):
        self.commands("echo ok > {o}", 2)
        s = self.study
        with patch.object(slurm, "_call", side_effect=["71\n", "72\n"]):
            pool = s.submit("o0", workers=[dict(cores=1), dict(gpus=1)], idle_seconds=100)["pool"]
        batch, = s.batches.active()
        worker = subprocess.Popen(["sh", batch / "job.sh"], cwd=self.root)
        self.addCleanup(worker.wait, 10)
        self.addCleanup(worker.terminate)
        self.wait_for(lambda: (batch / "results/0").exists())

        def scheduler(*args, **kwargs):
            self.assertEqual(args[0], "squeue")
            return "71 RUNNING job1\n72 PENDING job2\n"

        read = Path.read_text
        with (patch.object(engine.platform, "node", return_value="login"),
              patch.object(slurm, "_call", side_effect=scheduler)):
            self.assertEqual(self.collect_cli(batch)[0], 1)
            for view in ("[]", '["71"]', "{", "null"):
                def delayed(path, *args, view=view, **kwargs):
                    return view if path == batch / "jobs.json" else read(path, *args, **kwargs)

                with self.subTest(view=view), patch.object(Path, "read_text", delayed):
                    code, report = self.collect_cli(batch)
                    self.assertNotEqual(code, 0)
                    self.assertIn("--confirm-ended", str(report))
                    self.assertTrue(batch.exists())
                    self.assertIsNone(worker.poll())
                    self.assertIn("unknown", str(s.status()["pools"][pool]).lower())
                    for action in (lambda: s.add(pool, "o1"), lambda: s.close_pool(pool),
                                   lambda: s.cancel(pool), lambda: s.run("o0")):
                        with self.assertRaisesRegex(Error, "unknown|Unknown"):
                            action()
                    for path in ("cancel", "ended.json", "entries/1", "report.json"):
                        self.assertFalse((batch / path).exists(), path)
            s.close_pool(pool)
        self.assertEqual(worker.wait(10), 0)
        self.script("squeue", "")
        self.script("sacct", "echo '72|job2|CANCELLED'")
        self.assertTrue(s.collect(pool)[pool]["succeeded"])

    def test_ended_prefix_does_not_cover_a_missing_identical_job(self):
        self.commands("echo ok > {o}", 1)
        s = self.study
        with patch.object(slurm, "_call", side_effect=["71", "72"]):
            name = s.submit(jobs=2)["pool"]
        batch, = s.batches.active()
        engine.work(batch, slot=0, cores=1)
        self.script("sacct", "echo '71|first|COMPLETED'")
        self.script("squeue", f"echo 72 PENDING {slurm.job_name(batch, 1)}")
        for prefix in (["71"], []):
            engine.save(batch / "jobs.json", prefix)
            with self.assertRaisesRegex(Error, "unknown.*jobs.json"):
                s.collect(name)
            with self.assertRaisesRegex(Error, "still has active"):
                s.collect(name, confirm_ended=True)
            self.assertTrue(batch.exists())
            self.assertFalse((batch / "imported.json").exists())
        self.script("squeue", "")
        self.assertTrue(s.collect(name, confirm_ended=True)[name]["succeeded"])

    def test_old_pool_requeued_job_with_only_the_first_signoff_visible(self):
        self.commands("echo 211 > {o}", 1)
        self.script("sbatch", "echo 71")
        pool = self.study.submit(idle_seconds=120)["pool"]
        batch, = self.study.batches.active()
        # A format 6 pool submitted before Praxic disabled requeue.
        capacity = json.loads((batch / "capacity.json").read_text())
        capacity[0].pop("requeue", None)
        engine.save(batch / "capacity.json", capacity)
        script = batch / "job.sh"
        script.write_text(script.read_text().replace("--claim-slot", "--slot"))

        def start():
            worker = subprocess.Popen(["sh", batch / "job.sh"], cwd=self.root,
                                      env={**os.environ, "SLURM_JOB_ID": "71"})
            self.addCleanup(worker.wait, 10)
            self.addCleanup(worker.terminate)
            beat = self.wait_for(lambda: next((path for path, info in engine._registrations(batch)
                                               if info["pid"] == worker.pid), None))
            return worker, beat

        first, old = start()
        self.wait_for((batch / "results/0").exists)
        first.send_signal(signal.SIGUSR1)
        self.assertEqual(first.wait(10), 0)
        self.assertTrue(json.loads(old.read_text())["left"])
        second, new = start()
        listing = Path.iterdir

        def cached(path):
            return (entry for entry in listing(path) if entry != new)

        self.script("sacct", f"echo '71|praxic-{pool}|RUNNING'")
        with patch.object(engine.platform, "node", return_value="login"):
            for queued, visible in ((True, False), (False, True), (False, False)):
                self.script("squeue", f"echo 71 RUNNING praxic-{pool}" if queued else "")
                with patch.object(Path, "iterdir", listing if visible else cached):
                    code, answer = self.collect_cli(batch)
                self.assertEqual(code, 1)
                self.assertTrue(batch.exists())
                self.assertIsNone(second.poll())
                self.assertEqual(answer[pool]["jobs"], {"71": "RUNNING"})
                self.assertEqual(answer[pool]["workers"][0]["lifetime"], "alive")
            for response in ("", "exit 1"):
                self.script("sacct", response)
                with patch.object(Path, "iterdir", cached):
                    code, answer = self.collect_cli(batch)
                self.assertEqual(code, 1)
                self.assertTrue(batch.exists())
                self.assertIsNone(second.poll())
                self.assertEqual(answer[pool]["workers"][0]["lifetime"], "unknown")
        second.terminate()
        self.assertEqual(second.wait(10), 0)
        self.script("sacct", f"echo '71|praxic-{pool}|COMPLETED'")
        self.assertEqual(self.collect_cli(batch)[0], 0)

    def test_job_script_can_start_only_one_worker_even_if_replayed(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "")
        pool = self.study.submit()["pool"]
        batch, = self.study.batches.active()
        script = ["sh", batch / "job.sh"]
        subprocess.run(script, check=True, timeout=10)
        again = subprocess.run(script, capture_output=True, timeout=10)
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(len(list(engine._registrations(batch))), 1)
        self.assertTrue(self.study.collect(pool)[pool]["succeeded"])

    def test_concurrent_script_starts_cannot_share_one_slot(self):
        self.commands("echo {n:value} > {o}", 4)
        self.script("sbatch", "echo 11")
        # Some mkdir implementations returned success to several contenders.
        self.script("mkdir", '/usr/bin/mkdir "$@" 2>/dev/null || true')
        pool = self.study.submit(cores=1)["pool"]
        batch, = self.study.batches.active()
        barrier = threading.Barrier(4)

        def replay(_):
            barrier.wait(timeout=10)
            return subprocess.run(["sh", batch / "job.sh"], cwd=self.root, capture_output=True,
                                  env={**os.environ, "SLURM_RESTART_COUNT": "9"}, timeout=10).returncode

        with ThreadPoolExecutor(4) as executor:
            self.assertEqual(sorted(executor.map(replay, range(4))), [0, 1, 1, 1])
        self.assertEqual(len(list(engine._registrations(batch))), 1)
        self.assertTrue(self.study.collect(pool)[pool]["succeeded"])
        self.assertEqual([self.study.read(f"o{i}") for i in range(4)], [f"{i}\n".encode() for i in range(4)])

    def test_multiple_workers_for_one_single_use_slot_are_a_pool_failure(self):
        self.commands("echo ok > {o}", 3)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        pool = self.study.submit("o0")["pool"]
        batch, = self.study.batches.active()
        added = self.study.add(pool, "o1")["batch"]
        engine.save(batch / "workers/second", dict(id="second", host="other", slot=0, left=True))
        engine.work(batch, slot=0)
        self.assertIn("multiple workers", str(self.study.status()["warnings"]))
        self.script("squeue", "")
        self.study.batches.defer = True  # A poll that never reached the caller.
        self.assertTrue(self.study.collect(pool)[pool]["running"])
        self.study.batches.defer = False
        self.script("sacct", "echo '11|worker|COMPLETED'")
        self.assertFalse(self.study.collect(added)[added]["succeeded"])
        self.assertEqual(self.study.batches.unreported(), [pool])
        for _ in range(2):
            code, collected = self.collect_cli(batch)
            report = collected[pool]
            self.assertEqual(code, 1)
            self.assertFalse(report["running"])
            self.assertFalse(report["succeeded"])
            self.assertIn("multiple workers", str(report["worker_conflicts"]))
            self.assertIn("slot 1", str(report["worker_conflicts"]))
            self.assertEqual(self.study.read("o0"), b"ok\n")
            self.assertEqual(self.study.read("o1"), b"ok\n")
        self.assertFalse(self.study.batches.unreported())

    def test_conflicting_registrations_stop_new_additions(self):
        self.commands("echo ok > {o}", 2)
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        pool = self.study.submit("o0")["pool"]
        batch, = self.study.batches.active()
        for name in ("live", "old"):
            engine.save(batch / "workers" / name, dict(engine._identity(), id=name, slot=0, left=name == "old"))
        with self.assertRaisesRegex(Error, "multiple workers"):
            self.study.add(pool, "o1")
        self.study.close_pool(pool)

    def test_initial_metadata_miss_does_not_consume_or_refuse_a_slot(self):
        create = os.mkdir
        missed = []

        def late(path):
            if not missed:
                missed.append(path)
                raise FileNotFoundError(path)
            create(path)

        with patch.object(engine.os, "mkdir", late), patch.object(engine.time, "sleep"):
            until = engine.time.monotonic() + 5
            engine._claim_slot(self.root, 0, until)
            with self.assertRaisesRegex(SystemExit, "already started"):
                engine._claim_slot(self.root, 0, until)
            engine._claim_slot(self.root, 1, until)
        self.assertEqual(missed, [self.root / "started-0"])

    def test_shell_guarded_job_needs_fresh_scheduler_evidence(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 11")
        pool = self.study.submit()["pool"]
        batch, = self.study.batches.active()
        capacity = json.loads((batch / "capacity.json").read_text())
        capacity[0].pop("exclusive_start", None)
        engine.save(batch / "capacity.json", capacity)
        engine.work(batch, slot=0)
        self.assertTrue(self.study.collect(pool)[pool]["running"])
        self.script("sacct", "echo '11|worker|COMPLETED'")
        self.assertTrue(self.study.collect(pool)[pool]["succeeded"])

    def test_one_claim_survives_late_metadata_and_first_heartbeat(self):
        self.commands(f"echo start >> {self.root}/starts; echo ok > {{o}}", 1)
        self.script("sbatch", "echo 11")
        pool = self.study.submit()["pool"]
        batch, = self.study.batches.active()
        held = self.root / "held"
        hidden = [batch / name for name in ("manifest.json", "capacity.json", "workers")]
        hidden[0].rename(held)

        def reveal(_):
            held.rename(hidden.pop(0))
            if hidden:
                hidden[0].rename(held)

        with (patch("sys.argv", ["worker", str(batch), "--claim-slot", "0", "--cores", "1"]),
              patch.object(engine.signal, "signal"), patch.object(engine.time, "sleep", reveal)):
            engine.main()
            with self.assertRaisesRegex(SystemExit, "already started"):
                engine.main()
        self.assertFalse(hidden)
        self.assertEqual(len(list(engine._registrations(batch))), 1)
        self.assertEqual((self.root / "starts").read_text(), "start\n")
        self.assertTrue(self.study.collect(pool)[pool]["succeeded"])

    def test_a_persistently_missing_manifest_stops_before_registration(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 11")
        self.study.submit()
        batch, = self.study.batches.active()
        (batch / "manifest.json").rename(self.root / "held")
        with (patch("sys.argv", ["worker", str(batch), "--claim-slot", "0", "--walltime", "1"]),
              patch.object(engine.time, "monotonic", side_effect=[0, 0.9, 1]),
              patch.object(engine.time, "sleep") as pause,
              self.assertRaisesRegex(SystemExit, "manifest.json")):
            engine.main()
        self.assertAlmostEqual(pause.call_args.args[0], 0.1)
        self.assertTrue((batch / "started-0").is_dir())
        self.assertFalse(list(engine._registrations(batch)))

    def test_job_failure_before_registration_is_visible_in_history(self):
        self.commands("echo ok > {o}", 1)
        self.script("sbatch", "echo 11")
        self.script("squeue", "")
        self.script("sacct", "echo '11|worker|FAILED'")
        name = self.study.submit()["pool"]
        for _ in range(2):
            report = self.study.collect(name)[name]
            self.assertEqual(report["job_outcomes"], {"11": "FAILED"})
            self.assertIn("11 FAILED", report["stopped"])
            self.assertEqual(report["unfinished"], ["w0"])
            self.assertFalse(report["failed"])
            self.assertFalse(report["succeeded"])

    def test_pool_ends_only_when_every_slot_has_positive_evidence(self):
        self.commands("echo ok > {o}", 1)
        s = self.study
        # The same operation has already finished in each case. Only the
        # evidence for the workers varies. A live queue entry wins a conflict.
        cases = [
            ("local", "here", "", "", "alive"),
            ("local", "gone", "", "", "ended"),
            ("local", "remote", "", "", "unknown"),
            ("local", "absent", "", "", "unknown"),
            ("slurm", "absent", "PENDING", "", "alive"),
            ("slurm", "absent", "COMPLETED", "", "ended"),
            ("slurm", "absent", "", "TIMEOUT", "ended"),
            ("slurm", "absent", "", "", "unknown"),
            ("slurm", "absent", "offline", "", "unknown"),
            ("slurm", "incomplete", "", "", "unknown"),
            ("slurm", "left", "", "", "ended"),
            ("slurm", "left", "PENDING", "", "alive"),
            ("slurm", "left", "", "RUNNING", "alive"),
            ("slurm", "left", "", "RUNNING\n11|name|COMPLETED", "alive"),
            ("slurm", "left", "RUNNING\n11 COMPLETED", "", "alive"),
            ("slurm", "gone", "", "CONFIGURING", "alive"),
            ("slurm", "here", "", "COMPLETED", "alive"),
            ("mixed", "absent", "", "", "unknown"),
            ("mixed", "remote", "", "", "unknown"),
            ("mixed", "absent", "PENDING", "", "alive"),
            ("mixed", "left", "", "", "ended"),
            ("mixed", "left", "", "PENDING", "alive"),
            ("mixed", "absent", "", "CANCELLED", "ended"),
        ]
        for kind, witness, queue, accounting, expected in cases:
            with self.subTest(kind=kind, witness=witness, queue=queue, accounting=accounting):
                local = kind == "local"
                if local:
                    batch = s._batch(s._plan("o0", fresh=True))
                    engine.work(batch)
                    for path in (batch / "workers").iterdir():
                        path.unlink()
                else:
                    kinds = [{}] if kind == "slurm" else [{}, {"gpus": 1}]
                    with patch.object(slurm, "_call", side_effect=["11", "12"]):
                        s.submit("o0", workers=kinds, fresh=True)
                    batch, = s.batches.active()
                    engine.work(batch, slot=0, cores=1)
                    if kind == "slurm":
                        for path in (batch / "workers").iterdir():
                            path.unlink()
                slot = int(kind == "mixed")
                job = str(11 + slot)
                if witness != "absent":
                    identity = engine._identity()
                    if witness == "gone":
                        identity["start_ticks"] -= 1
                    if witness == "remote":
                        identity["host"] = "elsewhere"
                    if not local:
                        identity.update(slot=slot, id="test", left=witness == "left")
                    if witness == "incomplete":
                        identity = {"left": True}
                    engine.save(batch / "workers" / ("launcher" if local else "test"), identity)
                self.script("squeue", "exit 1" if queue == "offline" else f"echo '{job} {queue}'" if queue else "")
                self.script("sacct", f"echo '{job}|name|{accounting}'" if accounting else "")
                if not local:
                    self.assertEqual(len(s.status()["pools"][batch.name]["workers"]), slot + 1)
                try:
                    report = s.collect(batch.name)[batch.name]
                except Error as exc:
                    self.assertEqual(expected, "unknown", str(exc))
                    self.assertIn("--confirm-ended", str(exc))
                else:
                    self.assertEqual(report["succeeded"], expected == "ended")
                    self.assertEqual(report["running"], expected != "ended")
                    if expected == "unknown":
                        self.assertIn("--confirm-ended", str(report["warnings"]))
                self.assertEqual(batch.exists(), expected != "ended")
                if expected == "alive" and (queue or witness == "here"):
                    with self.assertRaisesRegex(Error, "still has active"):
                        s.collect(batch.name, confirm_ended=True)
                    if witness == "here":
                        (batch / "workers" / ("launcher" if local else "test")).unlink()
                if batch.exists():
                    self.script("squeue", "")
                    final = s.collect(batch.name, confirm_ended=True)[batch.name]
                    self.assertTrue(final["succeeded"])

    def test_older_pool_can_still_have_a_replacement_after_a_long_wait(self):
        self.commands("echo ok > {o}", 1)
        s = self.study
        with patch.object(slurm, "_call", side_effect=["11", "12"]):
            name = s.submit(workers=[{}, {"gpus": 1}])["pool"]
        batch, = s.batches.active()
        engine.work(batch, slot=0, cores=1)
        capacity = json.loads((batch / "capacity.json").read_text())
        for size in capacity:
            del size["requeue"]
        engine.save(batch / "capacity.json", capacity)
        engine.save(batch / "ended.json", {"1": "NODE_FAIL"})
        engine.save(batch / "workers/first", dict(id="first", host="remote", slot=1,
                                                  left=True, reason="interrupted"))
        cpu = engine.Worker(batch, slot=0, cores=1)
        self.assertIn(cpu.capacities[1], cpu._suppliers())
        with patch.object(engine.time, "monotonic", return_value=1000) as clock:
            for state in ("PENDING", "RUNNING"):
                self.script("squeue", f"echo 12 {state}")
                self.assertIn(cpu.capacities[1], cpu._suppliers())
                poll = s.collect(name)[name]
                self.assertEqual(poll["workers"][1]["lifetime"], "alive")
                self.assertFalse(poll["succeeded"])
                with self.assertRaisesRegex(Error, "still has active"):
                    s.collect(name, confirm_ended=True)
                clock.return_value += 1200
        self.script("squeue", "")
        self.script("sacct", "echo '11|worker|COMPLETED'; echo '12|worker|COMPLETED'")
        self.assertTrue(s.collect(name)[name]["succeeded"])

    def test_unseen_job_keeps_work_reserved_until_named_confirmation(self):
        self.commands("echo ok > {o}", 2)
        s = self.study
        self.script("sbatch", "echo 11")
        self.script("squeue", "")
        name = s.submit("o0")["pool"]
        batch, = s.batches.active()
        report = s.collect(name)[name]
        self.assertTrue(report["running"])
        self.assertEqual(report["workers"][0]["lifetime"], "unknown")
        self.assertIn("unknown", report["waiting"]["w0"])
        self.assertIn("--confirm-ended", str(report["warnings"]))
        for act in (lambda: s.run("o0"), lambda: s.submit("o0"), lambda: s.add(name, "o1"),
                    lambda: s.close_pool(name), lambda: s.cancel(name)):
            with self.assertRaisesRegex(Error, "unknown.*11.*confirm-ended"):
                act()
        for path in ("ended.json", "cancel", "imported.json", "entries/1"):
            self.assertFalse((batch / path).exists())
        self.assertEqual(s.collect(name, confirm_ended=True)[name]["unfinished"], ["w0"])
        self.assertTrue(s.run("o0")["succeeded"])

"""Private Slurm queue with manually started job scripts and pipe barriers."""

import json
import os
import select
import shlex
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from praxic import Error
from praxic.workflow import engine
from tests.workflow.helpers import SOURCE, SlurmCase

CPU = dict(cores=1, memory=4096, partition="cpu", extra=["--exclusive"])
GPU = dict(cores=1, memory=2048, gpus=1, minutes=5, partition="gpu", account="lab")


class Mixed(SlurmCase):
    def setUp(self):
        super().setUp()
        self.script("sbatch", f"""
cd {self.home}
n=$(($(ls *.args 2>/dev/null | wc -l)+1))
printf '%s\\n' "$@" > "$n.args"
echo "$n PENDING" >> queue
echo "$n"
""")
        self.script("squeue", f"cat {self.home}/queue")
        env = patch.dict(os.environ, CUDA_VISIBLE_DEVICES=self.root.name)
        env.start()
        self.addCleanup(env.stop)

    def script(self, name, body):
        (self.home / name).write_text("#!/bin/sh\n" + body)

    def chain(self):
        for name, parent, resources in [
            ("mesh", None, {"memory": 3000}), ("solve", "mesh", {"gpus": 1}),
            ("post", "solve", {"memory": 3000}),
        ]:
            cmd = ("cat {src:path} > {out}" if parent else "echo mesh > {out}")
            self.study.template(name, ["sh", "-c", cmd + "; echo $CUDA_VISIBLE_DEVICES >> {out}"],
                                outputs=["out"], resources=resources)
            self.study.use(name, name="do-" + name, inputs={"src": parent} if parent else {}, outputs={"out": name})

    def start(self, n, *, pause=False):
        args = (self.home / f"{n}.args").read_text().splitlines()
        command = ["sh", args[-1]]
        if pause:
            command = [sys.executable, "-c", """
import sys
from praxic.workflow import engine
publish = engine._publish
def hold(path, value, **kw):
    if path.parent.name == 'entries':
        print('leaving', flush=True)
        input()
    return publish(path, value, **kw)
engine._publish = hold
engine.main()
""", *shlex.split(Path(args[-1]).read_text().split("praxic.workflow ")[1])]
        p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             env={**os.environ, "PYTHONPATH": str(SOURCE), "SLURM_JOB_ID": str(n)})
        self.addCleanup(p.stdin.close)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait, 10)
        self.addCleanup(p.kill)
        return p

    def wait_for(self, condition):
        until = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), until)
            os.sched_yield()

    def end(self, pool):
        (self.home / "queue").write_text("")
        # Jobs that never reached a worker still need a terminal state.
        self.script("sacct", f"""
for f in {self.home}/*.args; do
    id=${{f##*/}}
    echo "${{id%.args}}|job|COMPLETED"
done""")
        return self.study.collect(pool)[pool]

    def test_reverse_start_and_close_keep_both_descendants(self):
        self.chain()
        pool = self.study.submit("post", workers=[CPU, GPU], idle_seconds=60)["pool"]
        gpu = self.start(2)
        root = self.study.home / "batches" / pool
        self.wait_for(lambda: any((root / "workers").glob("[!.]*")))
        self.study.close_pool(pool)
        cpu = self.start(1)
        for job in (cpu, gpu):
            self.assertEqual(job.wait(10), 0)
        report = self.end(pool)
        self.assertEqual(report["ran"], ["do-mesh", "do-solve", "do-post"])
        self.assertEqual(self.study.read("post"), f"mesh\n-1\n{self.root.name}\n-1\n".encode())
        self.assertIn("--exclusive", (self.home / "1.args").read_text())
        for flag in ("--account=lab", "--partition=gpu", "--time=5", "--gpus-per-node=1"):
            self.assertIn(flag, (self.home / "2.args").read_text())

    def test_never_started_and_partial_refusal(self):
        self.commands("echo ok > {o}", 1, gpus=1)
        self.script("sbatch", """
case "$*" in *--partition=gpu*) echo 'sbatch: error: No such partition' >&2; exit 1;; esac
echo 1
""")
        with self.assertRaisesRegex(Error, "Already submitted"):
            self.study.submit(workers=[CPU, GPU])
        root, = engine.batches(self.study.home)
        (self.home / "queue").write_text("1 PENDING\n")
        with self.assertRaisesRegex(Error, "still working"):
            self.study.submit()
        self.script("sacct", "echo '1|cpu|COMPLETED'")
        (self.home / "queue").write_text("")
        report = self.study.collect(root.name)[root.name]
        self.assertIn("refused", report["waiting"]["w0"])
        self.assertEqual(report["unfinished"], ["w0"])
        self.assertEqual(self.study.collect(root.name)[root.name], report)

    def test_add_wins_then_departure_wins(self):
        self.commands("echo {n:value} > {o}", 2, memory=3000)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1})
        self.study.use("gpu", name="solve")
        pool = self.study.submit("solve.out", workers=[CPU, GPU])["pool"]
        cpu = self.start(1, pause=True)
        self.assertTrue(select.select([cpu.stdout], [], [], 10)[0])
        self.assertEqual(cpu.stdout.readline(), b"leaving\n")
        added = self.study.add(pool, "o0")["batch"]
        cpu.stdin.write(b"go\ngo\n")
        cpu.stdin.flush()
        self.assertEqual(cpu.wait(10), 0)
        with self.assertRaisesRegex(Error, "memory"):
            self.study.add(pool, "o1")
        self.assertIn("solve", self.study.status()["pools"][pool]["waiting"])
        self.assertEqual(self.start(2).wait(10), 0)
        self.assertEqual(self.end(pool)["additions"][added]["ran"], ["w0"])

    def test_gpu_loss_while_claimed(self):
        self.commands(f"if mkdir {self.home}/first; then sleep 120; fi; echo yes > {{o}}", 1, gpus=1)
        pool = self.study.submit(workers=[CPU, dict(GPU, jobs=2)])["pool"]
        first = self.start(2)
        self.wait_for(lambda: (self.home / "first").exists())
        first.kill()
        first.wait(10)
        self.assertEqual(self.start(3).wait(10), 0)
        self.assertEqual(self.end(pool)["ran"], ["w0"])

    def test_needs_one_fit(self):
        self.commands("touch {o}", 1, cores=2, nodes=2, gpus=1, memory=3000)
        with self.assertRaises(Error) as error:
            self.study.submit(workers=[CPU, GPU])
        for shortage in ("2 cores", "2 nodes", "1 gpus", "3000 MiB"):
            self.assertIn(shortage, str(error.exception))
        self.assertFalse((self.home / "1.args").exists())

    def test_expired_supplier_releases_downstream_worker(self):
        self.chain()
        pool = self.study.submit("post", workers=[CPU, GPU])["pool"]
        cpu = self.start(1)
        root = self.study.home / "batches" / pool
        self.wait_for(lambda: (root / "results" / "0").exists())
        (self.home / "queue").write_text("1 RUNNING\n")
        self.script("sacct", "echo '2|gpu|TIMEOUT'")
        report = self.study.collect(pool)[pool]
        self.assertIn("TIMEOUT", report["waiting"]["do-solve"])
        self.assertEqual(cpu.wait(5), 0)
        (self.home / "queue").write_text("")
        self.script("sacct", "")  # The collector already saw the GPU job time out.
        final = self.study.collect(pool)[pool]
        self.assertFalse(final["running"])
        self.assertEqual(final["unfinished"], ["do-solve", "do-post"])
        self.assertIn("TIMEOUT", final["waiting"]["do-post"])
        mesh = self.study.run_of("mesh")["id"]
        retry = self.study.submit("post", workers=[CPU, GPU])
        self.assertEqual(retry["operations"], ["do-solve", "do-post"])
        cpu, gpu = self.start(3), self.start(4)
        for job in (cpu, gpu):
            self.assertEqual(job.wait(10), 0)
        self.assertEqual(self.end(retry["pool"])["ran"], ["do-solve", "do-post"])
        self.assertEqual(self.study.run_of("mesh")["id"], mesh)
        self.assertEqual(self.study.read("post"), f"mesh\n-1\n{self.root.name}\n-1\n".encode())

    def test_uncertain_gpu_reply_recovers_slot_before_add(self):
        self.commands("echo {n:value} > {o}", 2, gpus=1)
        self.script("sbatch", f"""
case "$*" in *--partition=gpu*)
    for arg do case "$arg" in --job-name=*) echo "${{arg#*=}}" > {self.home}/name;; esac; done
    echo lost; exit 1;;
esac
echo 1
""")
        (self.home / "queue").write_text("1 PENDING\n")
        with self.assertRaisesRegex(Error, "uncertain"):
            self.study.submit("o0", workers=[CPU, GPU])
        root, = engine.batches(self.study.home)
        with self.assertRaisesRegex(Error, "unknown.*unconfirmed"):
            self.study.add(root.name, "o1")
        self.assertIn("unconfirmed", self.study.collect(root.name)[root.name]["waiting"]["w0"])
        name = (self.home / "name").read_text()
        (self.home / "queue").write_text(f"1 PENDING\n2 PENDING {name}")
        self.assertEqual(self.study.add(root.name, "o1")["state"], "added")
        self.assertEqual(self.study.collect(root.name)[root.name]["workers"][1]["job"], "2")
        self.assertEqual(self.end(root.name)["unfinished"], ["w0"])

    def test_cpu_reuses_unstarted_gpu_work(self):
        self.commands("echo unchanged > {o}", 1)
        s = self.study
        s.template("gpu", "cp {x:path} {o}", outputs=["o"], resources={"gpus": 1})
        s.use("gpu", inputs={"x": "o0"}, name="bench")
        self.assertTrue(s.run()["current"])
        s.value("w0.n", 2)
        pool = s.submit(workers=[CPU, GPU])["pool"]
        self.assertEqual(self.start(1).wait(10), 0)
        self.assertEqual(self.end(pool)["reused"], ["bench.o"])

    def test_cli_profiles_and_queued_only_add(self):
        self.commands("touch {o}", 2, nodes=2, ranks=2, gpus=1)
        profiles = [CPU, dict(GPU, cores=2, nodes=2, memory=4097, extra=["--exclusive"])]
        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "praxic", "--json", *args], cwd=self.root, timeout=10,
                env={**os.environ, "PYTHONPATH": str(SOURCE)}))
        pool = cli("submit", "o0", "--worker", json.dumps(profiles[0]),
                   "--worker", json.dumps(profiles[1]))["pool"]
        for flag in ("--exclusive", "--nodes=2", "--cpus-per-task=2", "--mem-per-cpu=2049M"):
            self.assertIn(flag, (self.home / "2.args").read_text())
        self.assertEqual(self.start(1).wait(10), 0)
        added = cli("add", pool, "o1")["batch"]
        status = cli("status")["pools"][pool]
        self.assertEqual(status["workers"][0]["state"], "departed")
        self.assertIn("w1", status["waiting"])
        poll = self.study.collect(pool)[pool]
        self.assertIn("PENDING", poll["additions"][added]["waiting"]["w1"])
        self.assertEqual(self.start(2).wait(10), 0)
        self.assertEqual(self.end(pool)["additions"][added]["ran"], ["w1"])

    def test_only_gpu_exits_after_claim(self):
        self.commands(f"touch {self.home}/started; exec sleep 120 # {{o}}", 2, gpus=1)
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        gpu = self.start(2)
        self.wait_for(lambda: (self.home / "started").exists())
        gpu.terminate()
        self.assertEqual(gpu.wait(10), 0)
        # A finishing job cannot take an addition.
        (self.home / "queue").write_text("1 PENDING\n2 COMPLETING\n")
        with self.assertRaisesRegex(Error, "gpus"):
            self.study.add(pool, "o1")
        self.assertIn("interrupted", self.end(pool)["waiting"]["w0"])

    def test_departure_beats_staged_add_then_gpu_add_succeeds(self):
        self.commands("echo {n:value} > {o}", 2, gpus=1)
        self.study.template("cpu", "touch {out}", outputs=["out"], resources={"memory": 3000})
        self.study.use("cpu", name="prepare")
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        cpu = self.start(1, pause=True)
        self.assertTrue(select.select([cpu.stdout], [], [], 10)[0])
        self.assertEqual(cpu.stdout.readline(), b"leaving\n")
        admit = self.study.batches.admit

        def leave_first(*args, **kwargs):
            cpu.stdin.write(b"go\n")
            cpu.stdin.flush()
            self.assertEqual(cpu.wait(10), 0)
            return admit(*args, **kwargs)

        with patch.object(self.study.batches, "admit", leave_first):
            with self.assertRaisesRegex(Error, "left.*Retry"):
                self.study.add(pool, "prepare.out")
        added = self.study.add(pool, "o1")["batch"]
        self.assertEqual(self.start(2).wait(10), 0)
        self.assertEqual(list(self.end(pool)["additions"]), [added])

    def test_undersized_job_reports_join_error(self):
        self.commands("touch {o}", 1, gpus=1)
        pool = self.study.submit(workers=[CPU, GPU])["pool"]
        with patch.dict(os.environ, CUDA_VISIBLE_DEVICES="-1"):
            self.assertNotEqual(self.start(2).wait(10), 0)
        self.assertIn("Expected 1 GPUs", self.end(pool)["waiting"]["w0"])

    def test_idle_cpu_does_not_close_pending_gpu_for_everyone(self):
        self.commands("echo {n:value} > {o}", 1, memory=3000)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1})
        self.study.use("gpu", name="solve")
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        self.assertEqual(self.start(1).wait(10), 0)
        added = self.study.add(pool, "solve.out")["batch"]
        self.assertEqual(self.start(2).wait(10), 0)
        self.assertTrue(self.study.status()["pools"][pool]["closed"])
        self.assertEqual(self.end(pool)["additions"][added]["ran"], ["solve"])

    def test_invisible_departure_cannot_hide_a_later_addition(self):
        self.commands("echo {n:value} > {o}", 2, gpus=1)
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        self.assertEqual(self.start(1).wait(10), 0)
        added = self.study.add(pool, "o1")["batch"]
        with patch.object(engine, "read_slot", return_value=None):
            with self.assertRaisesRegex(Error, "entry"):
                self.end(pool)
        self.assertEqual(self.end(pool)["additions"][added]["unfinished"], ["w1"])

    def test_requeued_worker_supersedes_old_heartbeat(self):
        self.commands("touch {o}", 2)
        pool = self.study.submit("o0")["pool"]
        folder = self.study.home / "batches" / pool / "workers"
        # Only earlier submissions allowed requeue.
        capacity = folder.parent / "capacity.json"
        sizes = json.loads(capacity.read_text())
        for key in ("requeue", "exclusive_start"):
            sizes[0].pop(key)
        engine.save(capacity, sizes)
        for name in ("live", "old"):
            engine.save(folder / name, dict(engine._identity(), id=name, slot=0, left=name == "old"))
        original = Path.iterdir
        with patch.object(Path, "iterdir", lambda p: iter([p/"live", p/"old"]) if p == folder else original(p)):
            self.assertEqual(self.study.status()["pools"][pool]["workers"][0]["state"], "working")
            self.assertEqual(self.study.add(pool, "o1")["state"], "added")

    def test_peer_can_use_a_final_exit_without_polling_for_a_replacement(self):
        self.chain()
        pool = self.study.submit("post", workers=[CPU, GPU])["pool"]
        root = self.study.home / "batches" / pool
        engine.save(root / "workers/old", dict(engine._identity(), id="old", slot=1, left=True))
        cpu = engine.Worker(root, slot=0, cores=1, memory=4096)
        with patch("praxic.workflow.slurm._call", side_effect=AssertionError):
            self.assertEqual(len(cpu._suppliers()), 1)

    def test_unknown_supplier_without_collector_waits_for_terminal_evidence(self):
        self.chain()
        pool = self.study.submit("post", workers=[CPU, GPU])["pool"]
        root = self.study.home / "batches" / pool
        (self.home / "queue").write_text("1 RUNNING\n")
        with patch.object(engine, "LEASE", 0):
            cpu = engine.Worker(root, slot=0, cores=1, memory=4096)
            self.assertEqual(len(cpu._suppliers()), 2)
            self.script("sacct", "echo '2|gpu|TIMEOUT'")
            self.assertEqual(len(cpu._suppliers()), 1)
            engine.save(root / "jobs.json", ["1"])
            self.assertEqual(len(cpu._suppliers()), 2)
            self.script("squeue", "exit 1")
            self.assertEqual(len(cpu._suppliers()), 2)

    def test_success_wins_over_absence_probe(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        path = batch / "results/0"
        publish = engine._publish

        injected = False

        def probe(target, value, **kw):
            nonlocal injected
            if target == path and value["status"] == "ran" and not injected:
                injected = True
                path.mkdir()
                try:
                    return publish(target, value, **kw)
                finally:
                    if path.is_dir():
                        path.rmdir()
            return publish(target, value, **kw)

        with patch.object(engine, "_publish", probe):
            engine.work(batch)
        self.assertEqual(engine.results(batch)["w0"]["status"], "ran")

    def test_hold_last_core_for_gpu(self):
        self.commands("touch {o}", 2)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1, "cores": 2})
        self.study.use("gpu", name="solve")
        pool = self.study.submit(workers=[CPU, dict(GPU, cores=2)])["pool"]
        worker = engine.Worker(self.study.home / "batches" / pool, slot=1, cores=2, gpus=1, memory=2048)
        with (patch.object(worker, "_claim", return_value=False) as claim,
              patch.object(worker, "_present", return_value={0, 1})):
            worker._dispatch(None, {}, worker.cpus[:1], worker.gpus, 2048)
            claim.assert_not_called()

    def test_gpu_retires_while_cpu_holds_last_command(self):
        self.commands(f"touch {self.home}/started; exec sleep 120 # {{o}}", 1)
        self.study.submit(workers=[CPU, GPU])
        self.start(1)
        self.wait_for(lambda: (self.home / "started").exists())
        self.assertEqual(self.start(2).wait(3), 0)

    def test_preview_and_pending_operations_in_a_mixed_pool(self):
        self.chain()
        s = self.study
        with patch("praxic.workflow.slurm._call", side_effect=AssertionError):
            preview = s.submit("post", workers=[CPU, GPU], dry_run=True)
        self.assertFalse(s.batches.active())
        pool = s.submit("post", workers=[CPU, GPU], idle_seconds=60)["pool"]
        self.assertEqual(len(preview["requests"]), 2)
        for i, request in enumerate(preview["requests"], 1):
            sent = (self.home / f"{i}.args").read_text().splitlines()
            self.assertEqual(["sbatch", *sent], [a.replace("<POOL>", pool) for a in request["sbatch"]])
            script = Path(sent[-1]).read_text().splitlines()[-1]
            self.assertEqual(shlex.split(script)[1:], [a.replace("<POOL>", pool) for a in request["worker"]])
        self.assertEqual(s.show("solve")["pending"], {"batch": pool, "operation": "do-solve", "state": "queued"})
        self.assertIn("do-solve", s.status()["pools"][pool]["waiting"])
        # Neither departures nor closing admission prove that the queued jobs have ended.
        batch = s.home / "batches" / pool
        engine.close_slot(batch, 1, {"departed": 0})
        engine.close_slot(batch, 2)
        report = s.collect(pool)[pool]
        self.assertTrue(report["closed"])
        self.assertTrue(report["running"])
        with self.assertRaisesRegex(Error, "still has active"):
            s.collect(pool, confirm_ended=True)
        self.assertTrue(batch.exists())

    def test_pending_summary(self):
        from praxic import text
        self.commands("echo {n:value} > {o}", 200, gpus=1)
        pool = self.study.submit(workers=[CPU, GPU])["pool"]
        for result in (list(text.status(self.study.status())), list(text.collect(self.study.collect(pool)))):
            self.assertLess(len(result), 14)
            self.assertIn("waiting for kind 2 to start", " ".join(result).lower())
            self.assertNotIn("submit again", " ".join(result))

    def test_gpu_partition_matters_for_named_measurements_and_not_cpu_readers(self):
        self.commands("echo {n:value} > {o}", 2, gpus=1)
        s = self.study
        with patch.dict(os.environ, SLURM_JOB_PARTITION="original"):
            self.assertTrue(s.run()["succeeded"])
        self.upper("o0", "summary")
        self.upper("o1", "summary2")
        self.upper("summary2", "report")
        sent = s.submit("summary", partition="cpu")
        self.assertNotIn("warnings", sent)
        self.assertNotIn("warnings", s.add(sent["pool"], "report"))
        warning, = s.add(sent["pool"], "w1")["warnings"]
        self.assertIn("original", warning)
        self.assertIn("o1", warning)
        self.assertNotIn("o0", warning)
        self.assertNotIn("warnings", s.submit("o1", workers=[CPU, dict(GPU, partition="original")]))
        warning, = s.submit("o1", workers=[CPU, GPU])["warnings"]
        self.assertIn("original", warning)

    def test_partition_set(self):
        self.commands("touch {o}", 1, gpus=1)
        with patch.dict(os.environ, SLURM_JOB_PARTITION="gpu"):
            self.study.run()
        for kinds in ([GPU, dict(GPU, partition="other")], [dict(GPU, partition="other,gpu")],
                      [dict(gpus=1), dict(GPU, partition="other")]):
            self.assertFalse(self.study.submit(workers=kinds).get("warnings"))

    def test_old_pool_without_names(self):
        self.commands("touch {o}", 1)
        batch = self.batch()
        (batch / "names.json").unlink()
        engine.save(batch / "manifest.json", {"format": 3})
        with self.assertRaisesRegex(Error, "version that submitted"):
            self.study.collect()

    def test_short_worker_options(self):
        from praxic import cli
        self.assertEqual(cli._worker("cores=4,gpus=1,partition=gpu"), dict(cores=4, gpus=1, partition="gpu"))
        with self.assertRaisesRegex(Error, "commas.*JSON"):
            cli._worker("cores=4,partition=a,b")
        with self.assertRaisesRegex(Error, "cores=4"):
            cli._worker("{cores:4}")
        for spec, why in [({"cpu": 1}, "cores"), ({"memory": "4G"}, "MiB")]:
            with self.assertRaisesRegex(Error, why):
                self.study.submit(workers=[spec])

    def test_silent_remote_supplier_can_return(self):
        self.chain()
        pool = self.study.submit("post", workers=[CPU, GPU])["pool"]
        root = self.study.home / "batches" / pool
        cpu = engine.Worker(root, slot=0, cores=1, memory=4096)
        beat = root / "workers/remote"
        engine.save(beat, dict(id="remote", slot=1, host="remote", beat=1))
        (self.home / "queue").write_text("1 RUNNING\n2 RUNNING\n")
        with patch.object(engine.time, "monotonic", return_value=1000) as clock:
            self.assertEqual(len(cpu._suppliers()), 2)
            (self.home / "queue").write_text("1 RUNNING\n2 PENDING\n")
            clock.return_value += 4 * engine.LEASE
            self.assertEqual(len(cpu._suppliers()), 2)
            clock.return_value += 601
            (self.home / "queue").write_text("1 RUNNING\n2 RUNNING\n")
            self.assertEqual(len(cpu._suppliers()), 2)
            engine.save(beat, dict(id="remote", slot=1, host="remote", beat=2))
            self.assertEqual(len(cpu._suppliers()), 2)

    def test_no_gpu_hold_for_local_device_contention(self):
        self.commands("touch {o}", 1)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1, "cores": 2})
        self.study.use("gpu", name="solve")
        worker = engine.Worker(self.batch(), cores=2)
        with patch.object(worker, "_claim", return_value=False) as claim:
            worker._dispatch(None, {}, worker.cpus[:1], worker.gpus, 2048)
            claim.assert_called_once_with("w0")

    def test_remote_restart_keeps_downstream_capacity_in_either_order(self):
        self.chain()
        pool = self.study.submit("post", workers=[CPU, GPU])["pool"]
        root = self.study.home / "batches" / pool
        cpu = engine.Worker(root, slot=0, cores=1, memory=4096)
        folder = root / "workers"
        for name in ("live", "dead"):
            engine.save(folder / name, dict(id=name, host=name, slot=1, beat=1))
        (self.home / "queue").write_text("1 RUNNING\n2 RUNNING\n")
        original = Path.iterdir
        with (patch.object(Path, "iterdir", lambda p: iter([p/"live", p/"dead"]) if p == folder else original(p)),
              patch.object(engine.time, "monotonic", return_value=1000) as clock):
            cpu._suppliers()
            clock.return_value += 4 * engine.LEASE
            engine.save(folder / "live", dict(id="live", host="live", slot=1, beat=2))
            self.assertIn(1, cpu._present())
            self.assertEqual(len(cpu._suppliers()), 2)

    def test_takeover_with_orphaned_probe(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        engine.save(batch / "claims/0.0", {"id": "old"})
        engine.save(batch / "workers/old", dict(engine._identity(), id="old", left=True))
        (batch / "results/0").mkdir()
        engine.work(batch)
        self.assertEqual(engine.results(batch)["w0"]["status"], "ran")

    def test_claimed_solve_does_not_hold_spare_cores(self):
        self.commands("touch {o}", 1)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1, "cores": 2})
        self.study.use("gpu", name="solve")
        pool = self.study.submit(workers=[dict(GPU, cores=2, partition="other"), dict(GPU, cores=2)])["pool"]
        root = self.study.home / "batches" / pool
        worker = engine.Worker(root, slot=1, cores=2, gpus=1, memory=2048)
        engine.save(root / "workers/peer", dict(engine._identity(), id="peer", slot=0, beat=1))
        engine.save(root / "claims" / f"{worker.index['solve']}.0", {"id": "peer"})
        with patch.object(worker, "_claim", return_value=False) as claim:
            worker._dispatch(None, {}, worker.cpus[:1], worker.gpus, 2048)
            claim.assert_called_once_with("w0")

    def test_positive_idle_keeps_incompatible_worker(self):
        self.commands("touch {o}", 1, memory=3000)
        pool = self.study.submit(workers=[CPU, GPU], idle_seconds=1)["pool"]
        worker = engine.Worker(self.study.home / "batches" / pool, slot=1, cores=1, memory=2048, gpus=1)
        worker._dispatch(None, {}, worker.cpus, worker.gpus, 2048)
        self.assertTrue(worker._needed())

    def test_gpu_departure_explained(self):
        self.commands("touch {o}", 1, memory=3000)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1})
        self.study.use("gpu", name="solve")
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        self.assertEqual(self.start(2).wait(5), 0)
        with self.assertRaisesRegex(Error, "GPU job 2 has left"):
            self.study.add(pool, "solve.out")

    def test_interrupted_job_cannot_take_additions_while_still_in_queue(self):
        self.commands("touch {o}", 2, gpus=1)
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        beat = self.study.home / "batches" / pool / "workers/old"
        engine.save(beat, dict(id="old", host="remote", slot=1, beat=1, left=True, reason="interrupted"))
        for state in ("REQUEUE_HOLD", "RUNNING"):
            (self.home / "queue").write_text(f"1 RUNNING\n2 {state}\n")
            report = self.study.collect(pool)[pool]
            self.assertTrue(report["running"])
            self.assertIn("interrupted", report["waiting"]["w0"])
            with self.assertRaisesRegex(Error, "GPU job 2 has left"):
                self.study.add(pool, "o1")

    def test_lost_logs_are_summarized(self):
        from praxic import text
        self.commands("echo {n:value} > {o}", 173)
        pool = self.study.submit()["pool"]
        report = self.end(pool)
        self.assertEqual(len(report["logs"]), 173)
        self.assertLess(len(list(text.collect({pool: report}))), 24)

    def test_drain_memory_or_whole_worker_for_gpu(self):
        self.commands("touch {o}", 1)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1, "memory": 1024})
        self.study.use("gpu", name="solve")
        pool = self.study.submit(workers=[dict(GPU, nodes=2), CPU])["pool"]
        root = self.study.home / "batches" / pool
        for nodes, free in ((1, 512), (2, 2048)):
            worker = engine.Worker(root, slot=0, cores=1, gpus=1, nodes=2, memory=2048)
            worker.reservations["solve"]["nodes"] = nodes
            with (patch.object(worker, "_claim", return_value=False) as claim,
                  patch.object(worker, "_present", return_value={0, 1})):
                worker._dispatch(None, {"busy": True}, worker.cpus, worker.gpus, free)
                claim.assert_not_called()

    def test_only_hold_cpu_work_a_live_other_kind_can_take(self):
        self.commands("touch {o}", 1, memory=1024)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1, "cores": 2})
        self.study.use("gpu", name="solve")
        gpu = dict(GPU, cores=2)
        for kinds, active in (([gpu], {0}), ([gpu, CPU], {0}), ([gpu, dict(CPU, memory=512)], {0, 1})):
            with self.subTest(kinds=kinds, active=active):
                pool = self.study.submit(workers=kinds)["pool"]
                worker = engine.Worker(self.study.home / "batches" / pool, slot=0, cores=2, gpus=1, memory=2048)
                with (patch.object(worker, "_claim", return_value=False) as claim,
                      patch.object(worker, "_present", return_value=active)):
                    worker._dispatch(None, {}, worker.cpus[:1], worker.gpus, 2048)
                self.end(pool)
                claim.assert_called_once_with("w0")

    def test_reuse_before_holding(self):
        self.commands("touch {o}", 1, gpus=1, cores=2)
        pool = self.study.submit(workers=[CPU, dict(GPU, cores=2)])["pool"]
        worker = engine.Worker(self.study.home / "batches" / pool, slot=1, cores=2, gpus=1, memory=2048)
        match = {"status": "reused"}
        with patch.object(worker, "_match", return_value=match), patch.object(worker, "_finish", return_value=match):
            worker._dispatch(None, {}, worker.cpus[:1], worker.gpus, 2048)
        self.assertIn("w0", worker.results)

    def test_final_exits_and_stale_accounting_are_not_restarts(self):
        self.commands("echo {n:value} > {o}", 2)
        pool = self.study.submit("o0")["pool"]
        beat = self.study.home / "batches" / pool / "workers/old"
        self.script("sacct", "echo '1|job|RUNNING'")
        for reason in ("finished", "walltime", "interrupted"):
            with self.subTest(reason=reason):
                engine.save(beat, dict(id="old", host="remote", slot=0, left=True, reason=reason))
                (self.home / "queue").write_text("" if reason == "interrupted" else "1 RUNNING\n")
                row = self.study.collect(pool)[pool]["workers"][0]
                self.assertEqual(row["lifetime"], "alive")
                self.assertEqual(row["state"], "sacct RUNNING" if reason == "interrupted" else reason)
                with self.assertRaisesRegex(Error, "No live"):
                    self.study.add(pool, "o1")

    def test_summarize_lost_addition(self):
        from praxic import text
        self.commands("echo {n:value} > {o}", 174)
        pool = self.study.submit("o0")["pool"]
        self.study.add(pool, *(f"o{i}" for i in range(1, 174)))
        report = self.end(pool)
        self.assertLess(len(list(text.collect({pool: report}))), 35)

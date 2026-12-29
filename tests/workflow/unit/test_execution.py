"""Execution probes using private batches and real commands."""

import os
import shutil
import signal
from unittest import mock

from praxic.workflow import engine
from tests.workflow.helpers import EngineCase, SlurmCase


class Audit(EngineCase):
    def test_success_keeps_full_log_and_status(self):
        self.commands("echo hello; echo goodbye >&2; echo ok > {o}", 1)
        report = self.study.run()
        facts = self.study.show("o0")["run"]
        self.assertEqual((self.root / report["archive"] / facts["log_file"]).read_bytes(),
                         b"hello\ngoodbye\n")
        self.assertEqual(facts["returncode"], 0)

    def test_failures_have_usage_and_preserve_full_logs(self):
        self.commands("head -c 5000 /dev/zero; echo last >&2; exit 7", 1)
        report = self.study.run()
        facts = report["executions"]["w0"]
        self.assertEqual(facts["returncode"], 7)
        self.assertEqual(facts["host"], os.uname().nodename)
        self.assertGreater(facts["seconds"], 0)
        self.assertGreater(facts["max_process_rss_mib"], 0)
        self.assertEqual((self.root / report["archive"] / facts["log_file"]).stat().st_size, 5005)
        self.assertTrue(report["failed"]["w0"]["log"].endswith("last\n"))

    def test_timeout_keeps_usage(self):
        self.commands("exec sleep 30", 1, seconds=1)
        facts = self.study.run()["executions"]["w0"]
        self.assertEqual(facts["returncode"], -signal.SIGKILL)
        self.assertGreater(facts["max_process_rss_mib"], 0)

    def test_reuse_needs_no_gpu(self):
        self.commands("echo unchanged > {o}", 1)
        s = self.study
        s.template("gpu", "cp {x:path} {o}", outputs=["o"], resources={"gpus": 1})
        s.use("gpu", inputs={"x": "o0"}, name="bench")
        with mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES="0"):
            self.assertTrue(s.run()["current"])
        s.value("w0.n", 2)
        with mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES="-1"):
            self.assertEqual(s.run()["reused"], ["bench.o"])

    def test_ready_queue_cost_when_all_cores_are_reserved(self):
        self.commands("echo {n:value} > {o}", 50)
        worker = engine.Worker(self.batch(), cores=1)
        with mock.patch.object(worker, "_unfit", wraps=worker._unfit) as check:
            worker.work()
        self.assertEqual(len(worker.results), 50)
        self.assertLessEqual(check.call_count, 100)

    def test_delayed_worker_does_not_repeat_a_published_success(self):
        starts = self.root / "starts"
        self.commands(f"echo start >> {starts}; true > {{o}}", 1)
        batch = self.batch()
        delayed = engine.Worker(batch)
        # Another process finishes between our results scan and claim.
        with mock.patch.object(delayed, "_refresh", side_effect=[None, None]):
            self.assertEqual(self.worker(batch).wait(10), 0)
            delayed.work()
        self.assertEqual(starts.read_text(), "start\n")


class Placement(SlurmCase):
    def test_smaller_multi_node_step_fits_larger_allocation(self):
        self.commands("echo ok > {o}", 1, nodes=2, ranks=2)
        report = self.finish(self.study.submit(nodes=3)["batch"])
        self.assertFalse(report["failed"])
        self.assertIn("--ntasks=4", (self.home / "srun.args").read_text().splitlines())

    @mock.patch.dict(os.environ, PATH=os.defpath)
    def test_local_ranks_use_mpi_without_slurm(self):
        if not shutil.which("mpiexec"):
            self.skipTest("local MPI unavailable")
        self.commands("echo $$ >> {o}", 1, ranks=2)
        report = self.study.run(cores=2)
        self.assertFalse(report["failed"])
        self.assertEqual(len(set(self.study.read("o0").splitlines())), 2)

"""The current promises in praxic/workflow/promises.md. Each class names the promise(s) it checks."""

import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from praxic import Error, Text
from praxic.workflow import engine
from tests.helpers import StudyCase
from tests.workflow.helpers import SOURCE, EngineCase, SlurmCase


class PortableOperations(SlurmCase):
    """supported-environments and portable-operations. Slurm itself is a stand-in here."""

    def test_one_description_runs_here_and_on_slurm(self):
        self.commands("echo {n:value} > {o}", 2)
        self.assertEqual(self.study.run("o0")["ran"], ["w0"])
        self.assertEqual(self.finish(self.study.submit("o1")["batch"])["ran"], ["w1"])
        self.assertEqual([self.study.read(f"o{n}") for n in range(2)], [b"0\n", b"1\n"])


class DependencyOrder(EngineCase):
    """dependency-order"""

    def test_operations_wait_for_upstream_outputs_in_the_same_batch(self):
        s = self.study
        s.template("start", ["sh", "-c", "echo a > {o}"], outputs=["o"])
        s.template("append", ["sh", "-c", "cat {x:path} > {o}; echo {tag:value} >> {o}"], outputs=["o"])
        s.use("start", outputs={"o": "a"}, name="step1")
        s.use("append", inputs={"x": "a", "tag": Text("b")}, outputs={"o": "b"}, name="step2")
        s.use("append", inputs={"x": "b", "tag": Text("c")}, outputs={"o": "c"}, name="step3")
        report = s.run(cores=3)
        self.assertEqual(report["failed"], {})
        self.assertEqual(set(report["ran"]), {"step1", "step2", "step3"})
        self.assertEqual(s.read("c"), b"a\nb\nc\n")


class WorkerPool(EngineCase):
    """worker-pool"""

    def test_multiple_workers_share_a_batch_without_repeating(self):
        marks = self.root / "marks"
        marks.mkdir()
        self.commands(f"mktemp -p {marks} >/dev/null; sleep 0.02; true > {{o}}", 60)
        batch = self.batch()
        workers = [self.worker(batch, "--cores", "2") for _ in range(3)]
        self.assertEqual([w.wait(60) for w in workers], [0, 0, 0])
        self.assertEqual(len(list(marks.iterdir())), 60)
        hosts = {json.loads(p.read_text())["id"] for p in (batch / "claims").iterdir()}
        self.assertGreater(len(hosts), 1)
        self.assertEqual(len(self.study.collect()[batch.name]["ran"]), 60)
        self.assertTrue(self.study.check()["current"])


class ParallelWithinResources(EngineCase):
    """parallel-within-resources"""

    def test_runs_in_parallel_within_the_cores(self):
        self.commands("date +%s%N > {o}; sleep 0.4; date +%s%N >> {o}", 4)
        self.study.run(cores=2)
        spans = [tuple(map(int, self.study.read(f"o{n}").split())) for n in range(4)]
        overlap = max(sum(a <= t < b for a, b in spans) for t, _ in spans)
        self.assertEqual(overlap, 2)

    def test_memory_limits_how_many_run(self):
        self.commands("date +%s%N > {o}; sleep 0.2; date +%s%N >> {o}", 3, memory=600)
        self.study.run(cores=3, memory=1000)
        spans = sorted(tuple(map(int, self.study.read(f"o{n}").split())) for n in range(3))
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))

    def test_one_gpu_serves_one_operation_at_a_time(self):
        self.commands("date +%s%N > {o}; sleep 0.2; date +%s%N >> {o}", 2, gpus=1)
        with mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES="0"):
            self.study.run(cores=2)
        first, second = sorted(tuple(map(int, self.study.read(f"o{n}").split())) for n in range(2))
        self.assertLessEqual(first[1], second[0])

    def test_time_limit_stops_an_operation(self):
        self.commands("sleep 30; true > {o}", 1, seconds=1)
        self.assertIn("limit of 1 seconds", self.study.run()["failed"]["w0"]["error"])


class MidBatchReuse(StudyCase):
    """mid-batch-reuse"""

    def test_runtime_input_match_reuses_cached_result_unless_fresh(self):
        s = self.study
        s.template("half", ["sh", "-c", "echo $(({n:value} / 2)) > {o}"], outputs=["o"])
        s.use("half", inputs={"n": 4}, outputs={"o": "half"}, name="halve")
        self.upper("half", "plot")
        s.run()
        s.value("halve.n", 5)  # still gives 2, which only shows during the run
        report = s.run()
        self.assertEqual((report["ran"], report["reused"]), (["halve"], ["plot"]))
        self.assertEqual(s.run("plot", fresh=True)["ran"], ["make-plot"])


class RunLogs(StudyCase):
    """run-logs"""

    def test_successful_run_records_execution_details(self):
        s = self.study
        s.template("work", ["sh", "-c", "echo ok > {o}"], outputs=["o"])
        s.use("work", outputs={"o": "out"}, name="w")
        s.run()
        run = s.show("out")["run"]
        for key in ("host", "cores", "seconds", "max_process_rss_mib"):
            self.assertIn(key, run)


class ResultsStatusAndCancel(SlurmCase):
    """results-and-status and cancel-and-preserve"""

    def test_status_collect_and_cancel_preserve_finished_results(self):
        self.commands("test {n:value} = 0 || sleep 30; echo done > {o}", 2)
        batch = self.study.submit(cores=1)["batch"]
        self.assertIn(batch, self.study.status()["running"])
        limit = time.monotonic() + 20
        while not (report := self.study.collect()[batch])["ran"]:
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.02)
        self.assertTrue(report["running"])
        self.assertEqual(self.study.read("o0"), b"done\n")
        self.study.cancel(batch)
        self.assertEqual(self.finish(batch)["unfinished"], ["w1"])
        self.assertEqual(self.study.read("o0"), b"done\n")

    def test_results_survive_an_interrupted_launcher(self):
        self.commands("test {n:value} = 0 || sleep 30; true > {o}", 2)
        code = f"import praxic; praxic.open_study({str(self.root)!r}).run()"
        launcher = subprocess.Popen([sys.executable, "-c", code],
                                    env={**os.environ, "PYTHONPATH": str(SOURCE)})
        results = self.study.home / "batches"
        while not list(results.glob("*/results/0")):
            time.sleep(0.02)
        launcher.kill()
        launcher.wait()
        self.study.template("work", ["sh", "-c", "test {n:value} = 0 || sleep 30; true > {o}"],
                            outputs=["o"])
        report = self.study.collect()
        self.assertEqual(next(iter(report.values()))["ran"], ["w0"])
        self.assertEqual(self.study.read("o0"), b"")
        self.assertEqual(engine.batches(self.study.home), [])
        subprocess.run(["pkill", "-f", "test 1 = 0 .. sleep 30; true > o"])


class WorkerFailover(EngineCase):
    """worker-failover"""

    def test_another_worker_takes_over_from_a_killed_one(self):
        flag = self.root / "flag"
        self.study.template("work", ["sh", "-c",
                            f"test -e {flag} || (touch {flag}; sleep 5); true > {{o}}"],
                            outputs=["o"])
        self.study.use("work", outputs={"o": "o"}, name="w")
        batch = self.batch()
        first = self.worker(batch)
        while not flag.exists():
            time.sleep(0.02)
        first.kill()
        first.wait()
        start = time.monotonic()
        self.assertEqual(self.worker(batch).wait(30), 0)
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(self.study.collect()[batch.name]["ran"], ["w"])


class QueuedOnce(SlurmCase):
    """queued-once"""

    def test_a_lost_reply_keeps_the_operation_reserved(self):
        self.commands("true > {o}", 1)
        sbatch = self.home / "sbatch"
        sbatch.write_text(f"#!/bin/sh\necho call >> {self.home}/calls\nexit 1\n")
        for name in ("squeue", "sacct"):
            (self.home / name).write_text("#!/bin/sh\n")
            (self.home / name).chmod(0o755)
        for _ in range(2):
            with self.assertRaisesRegex(Error, "uncertain"):
                self.study.submit()
        self.assertEqual((self.home / "calls").read_text(), "call\n")


class ConcurrentBatches(SlurmCase):
    """concurrent-batches"""

    def test_independent_batches_run_and_collect_without_interfering(self):
        self.commands("echo {n:value} > {o}", 2)
        first = self.study.submit("o0")["batch"]
        second = self.study.submit("o1")["batch"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.finish(first)["ran"], ["w0"])
        self.assertEqual(self.finish(second)["ran"], ["w1"])
        self.assertEqual(self.study.read("o0"), b"0\n")
        self.assertEqual(self.study.read("o1"), b"1\n")


class ContainedAndReportedFailure(StudyCase):
    """contained-failure and no-silent-failure"""

    def test_failure_blocks_only_what_needs_it_and_persists_report(self):
        self.solver(threads=(4,))
        s = self.study
        s.template("bad", ["sh", "-c", "echo oh no; cat {x:path} > {y}; exit 3"], outputs=["y"])
        s.use("bad", inputs={"x": "solution4"}, outputs={"y": "broken"}, name="bad")
        self.upper("broken", "after")
        self.upper("solution4", "fine")
        report = s.run()
        self.assertEqual(report["failed"], {"bad": {"error": "Exit status 3", "log": "oh no\n"}})
        self.assertEqual(report["blocked"], ["make-after"])
        batch = report["archive"].rpartition("/")[2]
        self.assertEqual(s.collect(batch)[batch]["failed"], report["failed"])
        self.assertEqual(self.state("fine"), "current")
        self.assertEqual(self.state("broken"), "not run")


if __name__ == "__main__":
    unittest.main()

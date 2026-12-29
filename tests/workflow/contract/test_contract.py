"""The promises in praxic/workflow/CONTRACT.md. Each class is named after one."""

import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from praxic import Error
from praxic.workflow import engine
from tests.helpers import StudyCase
from tests.workflow.helpers import SOURCE, EngineCase, SlurmCase


class OnlyDeclaredInputs(StudyCase):
    """only-declared-inputs"""

    def test_a_forgotten_input_or_output_fails(self):
        s = self.study
        self.write("helper.py", "x = 1")
        self.write("main.py", "import helper, sys; open(sys.argv[1], 'w').write(str(helper.x))")
        s.file("helper.py")
        s.file("main.py")
        s.template("t", "python3 {main:path} {o}", outputs=["o"])
        s.use("t", inputs={"main": "main.py"}, outputs={"o": "out"}, name="t1")
        self.assertIn("No module named 'helper'", s.run()["failed"]["t1"]["log"])
        s.template("t2", "python3 {main:path} {o}", outputs=["o"], inputs={"helper": "helper.py"})
        s.use("t2", inputs={"main": "main.py", "helper": "helper.py"}, outputs={"o": "out2"})
        self.assertEqual(s.run("out2")["failed"], {})
        s.template("t3", "true {o}", outputs=["o"])
        s.use("t3", outputs={"o": "out3"}, name="t3")
        self.assertEqual(s.run("out3")["failed"]["t3"]["error"], "Missing output 'o'. Expected file 'out-o'")

    def test_only_named_environment_variables_arrive(self):
        s = self.study
        s.template("t", ["sh", "-c", 'echo "$NAMED|$OTHER" > {o}'], outputs=["o"], env={"NAMED": "yes"})
        s.use("t", outputs={"o": "out"})
        with mock.patch.dict(os.environ, OTHER="hidden"):
            s.run()
        self.assertEqual(s.read("out"), b"yes|\n")


class SameOperationsEverywhere(SlurmCase):
    """same-operations-everywhere. Slurm itself is a stand-in here."""

    def test_one_description_runs_here_and_on_slurm(self):
        self.commands("echo {n:value} > {o}", 2)
        self.assertEqual(self.study.run("o0")["ran"], ["w0"])
        self.assertEqual(self.finish(self.study.submit("o1")["batch"])["ran"], ["w1"])
        self.assertEqual([self.study.read(f"o{n}") for n in range(2)], [b"0\n", b"1\n"])


class PullExecution(EngineCase):
    """pull-execution"""

    def test_two_workers_share_a_batch_without_repeating(self):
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


class Reuse(StudyCase):
    """reuse"""

    def test_an_operation_with_the_same_inputs_runs_once_unless_fresh(self):
        s = self.study
        s.template("half", ["sh", "-c", "echo $(({n:value} / 2)) > {o}"], outputs=["o"])
        s.use("half", inputs={"n": 4}, outputs={"o": "half"}, name="halve")
        self.upper("half", "plot")
        s.run()
        s.value("halve.n", 5)  # still gives 2, which only shows during the run
        report = s.run()
        self.assertEqual((report["ran"], report["reused"]), (["halve"], ["plot"]))
        self.assertEqual(s.run("plot", fresh=True)["ran"], ["make-plot"])


class StopAndContinue(EngineCase):
    """stop-and-continue"""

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
        self.assertEqual(self.study.plan()["run"], ["w1"])
        self.assertEqual(engine.batches(self.study.home), [])
        subprocess.run(["pkill", "-f", "test 1 = 0 .. sleep 30; true > o"])


class CollectAndCancel(SlurmCase):
    """results-as-they-finish and stop-and-continue"""

    def test_finished_results_arrive_early_and_survive_a_cancellation(self):
        self.commands("test {n:value} = 0 || sleep 30; echo done > {o}", 2)
        batch = self.study.submit(cores=1)["batch"]
        limit = time.monotonic() + 20
        while not (report := self.study.collect()[batch])["ran"]:
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.02)
        self.assertTrue(report["running"])
        self.assertEqual(self.study.read("o0"), b"done\n")
        self.study.cancel(batch)
        self.assertEqual(self.finish(batch)["unfinished"], ["w1"])
        self.assertEqual(self.study.plan()["run"], ["w1"])


class ParallelWithinResources(EngineCase):
    """parallel-when-possible and resources-respected"""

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


class ContainedFailure(StudyCase):
    """contained-failure and no-silent-failure"""

    def test_failure_blocks_only_what_needs_it(self):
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

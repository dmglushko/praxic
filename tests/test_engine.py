import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from praxic import Error, engine, open_study
from tests.helpers import StudyCase

SOURCE = Path(engine.__file__).resolve().parent.parent


class EngineCase(StudyCase):
    def commands(self, script, count, **resources):
        """Independent operations that differ in ``n``."""
        self.study.template("work", ["sh", "-c", script], outputs=["o"], inputs={"n": None},
                            resources=resources)
        for n in range(count):
            self.study.use("work", inputs={"n": n}, outputs={"o": f"o{n}"}, name=f"w{n}")

    def batch(self):
        return self.study._batch(self.study.plan())

    def worker(self, batch, *options):
        return subprocess.Popen(
            [sys.executable, "-m", "praxic.engine", str(batch), *options],
            env={**os.environ, "PYTHONPATH": str(SOURCE)},
        )


class Workers(EngineCase):
    def test_runs_in_parallel_within_the_cores(self):
        self.commands("date +%s%N > {o}; sleep 0.4; date +%s%N >> {o}", 4)
        self.study.run(cores=2)
        spans = [tuple(map(int, self.study.read(f"o{n}").split())) for n in range(4)]
        overlap = max(sum(a <= t < b for a, b in spans) for t, _ in spans)
        self.assertEqual(overlap, 2)

    def test_commands_keep_to_their_cores(self):
        self.commands("taskset -pc $$ | sed 's/.*: //' > {o}; sleep 0.2", 2)
        self.study.run(cores=2)
        self.assertNotEqual(self.study.read("o0"), self.study.read("o1"))

    def test_memory_limits_how_many_run(self):
        self.commands("date +%s%N > {o}; sleep 0.2; date +%s%N >> {o}", 3, memory=600)
        self.study.run(cores=3, memory=1000)
        spans = sorted(tuple(map(int, self.study.read(f"o{n}").split())) for n in range(3))
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))

    def test_too_large_for_this_machine(self):
        self.commands("true > {o}", 1, memory=10**9)
        self.assertIn("Needs 1000000000 memory", self.study.run()["failed"]["w0"]["error"])

    def test_time_limit_ends_the_whole_process_group(self):
        self.commands("sleep 77.31 & sleep 77.31; true > {o}", 1, seconds=1)
        start = time.monotonic()
        self.assertIn("limit of 1 seconds", self.study.run()["failed"]["w0"]["error"])
        self.assertLess(time.monotonic() - start, 5)
        self.assertNotEqual(subprocess.run(["pgrep", "-f", "sleep 77.31"]).returncode, 0)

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

    def test_another_worker_takes_over_from_a_killed_one(self):
        self.commands("test -e {flag} || { touch {flag}; sleep 60; }; true > {o}", 0)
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

    def test_a_silent_worker_elsewhere_loses_its_claim_after_the_lease(self):
        self.commands("true > {o}", 1)
        batch = self.batch()
        other = {"id": "f" * 16, "host": "another-machine", "pid": 1}
        (batch / "claims" / "0.0").write_text(json.dumps(other))
        (batch / "workers" / other["id"]).write_text(json.dumps({**other, "beat": 3}))
        with mock.patch.object(engine, "LEASE", 1.5):
            start = time.monotonic()
            engine.work(batch)
            self.assertGreater(time.monotonic() - start, 1.4)
        self.assertEqual(engine.results(batch)["w0"]["status"], "ran")

    def test_a_command_that_kills_its_workers_ends_as_a_failure(self):
        self.commands("true > {o}", 1)
        batch = self.batch()
        for i in range(engine.ATTEMPTS):
            dead = {"id": str(i), "host": os.uname().nodename, "pid": 2**22 + 1}
            (batch / "claims" / f"0.{i}").write_text(json.dumps(dead))
            (batch / "workers" / str(i)).write_text(json.dumps(dead))
        engine.work(batch)
        self.assertIn("disappeared", engine.results(batch)["w0"]["error"])

    def test_a_stopped_worker_hands_back_its_command(self):
        self.commands("sleep 30; true > {o}", 1)
        batch = self.batch()
        worker = self.worker(batch)
        while not list((batch / "claims").iterdir()):
            time.sleep(0.02)
        time.sleep(0.2)
        worker.send_signal(signal.SIGTERM)
        self.assertEqual(worker.wait(10), 0)
        self.assertEqual(list((batch / "claims").iterdir()), [])
        self.assertEqual(engine.results(batch), {})

    def test_results_survive_an_interrupted_launcher(self):
        self.commands("test {n} = 0 || sleep 30; true > {o}", 2)
        code = f"import praxic; praxic.open_study({str(self.root)!r}).run()"
        launcher = subprocess.Popen([sys.executable, "-c", code],
                                    env={**os.environ, "PYTHONPATH": str(SOURCE)})
        results = self.study.home / "batches"
        while not list(results.glob("*/results/0")):
            time.sleep(0.02)
        launcher.kill()
        launcher.wait()
        self.study.template("work", ["sh", "-c", "test {n} = 0 || sleep 30; true > {o}"],
                            outputs=["o"], inputs={"n": None})
        report = self.study.collect()
        self.assertEqual(next(iter(report.values()))["ran"], ["w0"])
        self.assertEqual([op["name"] for op in self.study.plan()["run"]], ["w1"])
        self.assertEqual(engine.batches(self.study.home), [])
        subprocess.run(["pkill", "-f", "test 1 = 0 .. sleep 30; true > o"])

    def test_no_second_run_while_a_batch_works_on_it(self):
        self.commands("sleep 1; true > {o}", 1)
        other = open_study(self.root)
        self.addCleanup(other.close)
        thread = threading.Thread(target=lambda: engine.work(batch))
        batch = self.batch()
        thread.start()
        while not list((batch / "claims").iterdir()):
            time.sleep(0.01)
        with self.assertRaisesRegex(Error, "still working on w0"):
            other.run()
        thread.join()
        self.assertEqual(self.study.run()["ran"], [])

    def test_an_edit_during_the_run_leaves_the_result_out_of_date(self):
        self.write("x.txt", "old")
        s = self.study
        s.file("x.txt")
        s.template("slow", ["sh", "-c", "cat {x} > {o}"], outputs=["o"])
        s.use("slow", inputs={"x": "x.txt"}, outputs={"o": "out"})
        batch = self.batch()
        self.write("x.txt", "new")
        engine.work(batch)
        s.collect()
        self.assertEqual(s.read("out"), b"old")
        self.assertEqual(self.state("out"), "out of date")

    def test_a_late_result_does_not_replace_a_better_one(self):
        self.write("x.txt", "old")
        s = self.study
        s.file("x.txt")
        s.template("slow", ["sh", "-c", "cat {x} > {o}"], outputs=["o"])
        s.use("slow", inputs={"x": "x.txt"}, outputs={"o": "out"})
        late = self.batch()
        engine.work(late)
        hidden = self.root / "hidden"
        late.rename(hidden)
        self.write("x.txt", "new")
        s.run()
        hidden.rename(late)
        s.collect()
        self.assertEqual(s.read("out"), b"new")
        self.assertEqual(self.state("out"), "current")


SBATCH = """#!{python}
import pathlib, subprocess, sys
home = pathlib.Path({home!r})
number = len(list(home.glob("*.pid"))) + 1
(home / f"{{number}}.args").write_text("\\n".join(sys.argv[1:]))
job = subprocess.Popen(["sh", sys.argv[-1]], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, start_new_session=True)
(home / f"{{number}}.pid").write_text(str(job.pid))
print(f"{{number}};cluster")
"""
SQUEUE = """#!/bin/sh
cd {home}
for f in *.pid; do
  state=$(ps -o stat= -p $(cat $f)) && case $state in Z*) ;; *) echo "${{f%.pid}} RUNNING";; esac
done
true
"""
SCANCEL = """#!/bin/sh
cd {home}
for j in "$@"; do kill $(cat $j.pid); done
"""
SRUN = """#!/bin/sh
while [ "${1#--}" != "$1" ]; do shift; done
"$@"
"""


class Slurm(EngineCase):
    def setUp(self):
        super().setUp()
        self.home = self.root / "slurm"
        self.home.mkdir()
        for name, text in (("sbatch", SBATCH), ("squeue", SQUEUE), ("scancel", SCANCEL)):
            path = self.home / name
            path.write_text(text.format(home=str(self.home), python=sys.executable))
            path.chmod(0o755)
        (self.home / "srun").write_text(SRUN)
        (self.home / "srun").chmod(0o755)
        path = mock.patch.dict(os.environ, PATH=f"{self.home}:{os.environ['PATH']}")
        path.start()
        self.addCleanup(path.stop)

    def finish(self, batch):
        for _ in range(400):
            report = self.study.collect()[batch]
            if not report["running"]:
                return report
            time.sleep(0.05)
        self.fail("The jobs did not end")

    def test_submit_and_collect(self):
        self.commands("sleep 0.1; true > {o}", 6, cores=2, memory=100)
        sent = self.study.submit(jobs=2, minutes=5, partition="compute", extra=["--exclusive"])
        self.assertEqual(sent["jobs"], ["1", "2"])
        arguments = (self.home / "1.args").read_text().splitlines()
        for wanted in ("--cpus-per-task=2", "--mem=100M", "--partition=compute", "--time=5",
                       "--exclusive"):
            self.assertIn(wanted, arguments)
        self.finish(sent["batch"])
        self.assertTrue(self.study.check()["current"])
        self.assertEqual(self.study.collect(), {})

    def test_cancel_and_submit_again(self):
        self.commands("sleep 30; true > {o}", 1)
        sent = self.study.submit()
        self.study.cancel(sent["batch"])
        report = self.finish(sent["batch"])
        self.assertEqual(report["unfinished"], ["w0"])
        self.assertEqual([op["name"] for op in self.study.plan()["run"]], ["w0"])

    def test_several_nodes(self):
        self.commands("echo $SLURM_JOB_ID > {o}", 1, nodes=2)
        with mock.patch.dict(os.environ, SLURM_JOB_ID="99"):
            sent = self.study.submit()
        self.assertIn("--nodes=2", (self.home / "1.args").read_text())
        self.assertEqual(self.finish(sent["batch"])["failed"], {})
        self.assertEqual(self.study.read("o0"), b"99\n")

    def test_a_job_smaller_than_an_operation(self):
        self.commands("true > {o}", 1, cores=4)
        with self.assertRaisesRegex(Error, "needs 4 cores"):
            self.study.submit(cores=2)
        self.assertEqual(engine.batches(self.study.home), [])

    def test_a_refused_job_leaves_nothing_behind(self):
        self.commands("true > {o}", 1)
        (self.home / "sbatch").write_text("#!/bin/sh\necho no such partition >&2; exit 1\n")
        with self.assertRaisesRegex(Error, "no such partition"):
            self.study.submit()
        self.assertEqual(engine.batches(self.study.home), [])


if __name__ == "__main__":
    unittest.main()

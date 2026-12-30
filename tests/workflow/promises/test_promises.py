"""The current promises in praxic/workflow/promises.md. Each class names the promise(s) it checks."""

import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from praxic import Error, Text
from praxic.workflow import engine
from tests.workflow.helpers import CPU, GPU, SOURCE, EngineCase, MixedCase, SlurmCase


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
    """parallel-work, inside one worker"""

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
        with mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES=self.root.name):
            self.study.run(cores=2)
        first, second = sorted(tuple(map(int, self.study.read(f"o{n}").split())) for n in range(2))
        self.assertLessEqual(first[1], second[0])

    def test_time_limit_stops_an_operation(self):
        self.commands("sleep 30; true > {o}", 1, seconds=1)
        self.assertIn("limit of 1 seconds", self.study.run()["failed"]["w0"]["error"])


class RunLogs(EngineCase):
    """inspect-runs"""

    def test_successful_run_records_execution_details(self):
        s = self.study
        s.template("work", ["sh", "-c", "echo ok > {o}"], outputs=["o"])
        s.use("work", outputs={"o": "out"}, name="w")
        s.run()
        run = s.show("out")["run"]
        for key in ("host", "cores", "seconds", "max_process_rss_mib"):
            self.assertIn(key, run)

    def test_failures_have_usage_and_preserve_full_logs(self):
        self.commands("head -c 5000 /dev/zero; echo last >&2; exit 7", 1)
        report = self.study.run()
        facts = report["executions"]["w0"]
        self.assertEqual(facts["returncode"], 7)
        self.assertEqual(facts["host"], os.uname().nodename)
        self.assertGreater(facts["seconds"], 0)
        self.assertGreater(facts["max_process_rss_mib"], 0)
        self.assertNotIn("log_file", facts)
        self.assertEqual((self.root / report["archive"] / report["logs"]["w0"][0]).stat().st_size, 5005)
        self.assertTrue(report["failed"]["w0"]["log"].endswith("last\n"))


class ResultsStatusAndCancel(SlurmCase):
    """inspect-runs and finished-work-survives"""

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
        self.assertEqual(self.study.batches.active(), [])
        subprocess.run(["pkill", "-f", "test 1 = 0 .. sleep 30; true > o"])

    def test_local_progress_and_cancel_from_another_process(self):
        started = self.root / "pid"
        self.commands(f"case {{n:value}} in 1) exit 7;; 2) echo $$ > {started}; exec sleep 60;; esac; "
                      "echo ok > {o}", 4)
        self.study.clone("w2", name="also")
        launcher = self.start("run", "--cores", "1")
        self.wait_for(lambda: started.exists() and started.read_text())
        batch, = self.study.status()["running"]
        try:
            # The next command can start during the signal grace period.
            self.wait_for(lambda: self.study.status()["operations"][batch]["w1"] == "failed")
            progress = self.study.status()["operations"][batch]
            self.assertEqual(progress, {"w0": "finished", "w1": "failed", "w2": "running",
                                        "also": "running", "w3": "queued"})
            self.assertEqual(self.study.collect(batch)[batch]["operations"], progress)
            self.assertEqual(self.study.read("o0"), b"ok\n")
        finally:
            self.study.cancel(batch)
            stdout, stderr = launcher.communicate(timeout=10)
        self.assertEqual(launcher.returncode, 1, stderr)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(started.read_text()), 0)
        final = self.study.collect(batch)[batch]
        self.assertEqual(final["operations"]["also"], "unfinished")
        self.assertIn("cancel", final["stopped"])
        self.assertEqual(json.loads(stdout)["stopped"], final["stopped"])
        self.assertEqual(self.study.read("o0"), b"ok\n")


    def test_preview_shows_the_jobs_that_submit_then_requests(self):
        self.commands("echo {n:value} > {o}", 2, cores=2, memory=500)
        options = dict(jobs=2, minutes=5, partition="cpu", account="lab")
        preview = self.study.submit(dry_run=True, **options)
        self.assertEqual(self.study.status()["running"], [])
        self.assertFalse((self.home / "1.args").exists())
        pool = self.study.submit(**options)["pool"]
        for i, request in enumerate(preview["requests"], 1):
            self.assertEqual([a.replace("<POOL>", pool) for a in request["sbatch"]],
                             ["sbatch", *(self.home / f"{i}.args").read_text().splitlines()])
        self.assertTrue(self.finish(pool)["succeeded"])

    def test_status_distinguishes_failed_blocked_and_untouched_work(self):
        self.commands("exit 3; echo {n:value} > {o}", 2)
        self.upper("o0", "after")
        self.finish(self.study.submit("after")["pool"])
        self.assertEqual({n: self.study.show(n)["state"] for n in ("o0", "after", "o1")},
                         {"o0": "failed", "after": "blocked", "o1": "not run"})


class WorkerFailover(EngineCase):
    """finished-work-survives"""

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

    def test_a_silent_worker_that_was_alive_adds_no_second_result(self):
        """The first worker runs under another host name, so nobody here can see its process."""
        starts, gate = self.root / "starts", self.root / "gate"
        self.commands(f"echo x >> {starts}; if [ $(wc -l < {starts}) = 1 ]; then "
                      f"while [ ! -e {gate} ]; do sleep 0.01; done; echo late > {{o}}; "
                      "else echo second > {o}; fi", 1)
        batch = self.batch()
        code = ("import platform, runpy; platform.node = lambda: 'elsewhere'; "
                "runpy.run_module('praxic.workflow', run_name='__main__')")
        first = subprocess.Popen([sys.executable, "-c", code, str(batch)],
                                 env={**os.environ, "PYTHONPATH": str(SOURCE)})
        self.addCleanup(first.wait, 10)
        self.addCleanup(first.kill)
        self.wait_for(starts.exists)
        with mock.patch.object(engine, "LEASE", 0.2):
            engine.work(batch)
        self.assertIsNone(first.poll())
        gate.touch()
        self.assertEqual(first.wait(10), 0)
        self.assertEqual(starts.read_text(), "x\nx\n")
        self.assertEqual(self.study.collect(batch.name)[batch.name]["ran"], ["w0"])
        self.assertEqual(self.study.read("o0"), b"second\n")

    def test_preemptions_do_not_exhaust_attempt_limit(self):
        starts = self.root / "starts"
        self.commands(f"echo start >> {starts}; test -e {self.root}/finish || exec sleep 30; true > {{o}}", 1)
        batch = self.batch()
        for attempt in range(engine.ATTEMPTS):
            worker = self.worker(batch)
            try:
                limit = time.monotonic() + 10
                while not starts.exists() or len(starts.read_text().split()) <= attempt:
                    self.assertLess(time.monotonic(), limit)
                worker.send_signal(signal.SIGUSR1)
                self.assertEqual(worker.wait(10), 0)
            finally:
                worker.kill()
                worker.wait(10)
        (self.root / "finish").touch()
        engine.work(batch, walltime=5)
        self.assertEqual(engine.results(batch)["w0"]["status"], "ran")

    def test_trapped_signal(self):
        for trap in ("exit 1", "exit 0", "echo ok > {o}; exit 0"):
            with self.subTest(trap=trap):
                self._trap(trap)

    def _trap(self, trap):
        """The command reacts to a signal for the whole job before its worker gets it."""
        marker = self.root / "pid"
        marker.unlink(missing_ok=True)
        self.commands(f"trap '{trap}' TERM; echo $$ > {marker}; while :; do :; done", 1)
        batch = self.batch()
        worker = self.worker(batch, "--cores", "1")
        self.addCleanup(worker.wait, 5)
        self.addCleanup(worker.kill)
        self.wait_for(lambda: marker.exists() and marker.read_text())
        pid = int(marker.read_text())
        runner = json.loads((batch / "claims/0.0").read_text())["runner"]["pid"]
        os.kill(runner, signal.SIGSTOP)
        try:
            # Until every thread has stopped, one of them can still reap the command.
            tasks = Path(f"/proc/{runner}/task")
            self.wait_for(lambda: all((t / "stat").read_text().rsplit(")", 1)[1].split()[0] == "T"
                                      for t in tasks.iterdir()))
            os.kill(pid, signal.SIGTERM)
            self.wait_for(lambda: engine._process(pid)[0] == b"Z")
            worker.terminate()
        finally:
            os.kill(runner, signal.SIGCONT)
        worker.wait(5)
        report = self.study.collect(batch.name)[batch.name]
        self.assertFalse(report["failed"])
        self.assertEqual(report["ran"], ["w0"] if "echo" in trap else [])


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

    def test_submitters_run_and_collect_while_a_reply_is_outstanding(self):
        self.commands("echo {n:value} > {o}", 4)
        self.study.clone("w0", name="also")
        gate = self.root / "gate"
        os.mkfifo(gate)
        self.script("sbatch", f"""
if mkdir {self.home}/first 2>/dev/null; then
    read answer < {gate}
    echo 11
else
    echo second >> {self.home}/calls
    echo 12
fi""")
        self.script("squeue", "echo 11 PENDING; echo 12 PENDING")
        first = self.start("submit", "o0", "also.o")
        self.wait_for((self.home / "first").exists)
        try:
            another = self.start("submit", "o1")
            local = self.start("run", "o2")
            overlaps = [self.start("submit", "o0", "o3"), self.start("run", "also.o"),
                        self.start("submit", "o0", "also.o"), self.start("run", "o0", "also.o")]
            collectors = [self.start("collect") for _ in range(2)]
            stdout, stderr = another.communicate(timeout=10)
            self.assertEqual(another.returncode, 0, stderr)
            second = json.loads(stdout)["batch"]
            self.assertEqual(self.study.collect(second)[second]["jobs"], {"12": "PENDING"})
            stdout, stderr = local.communicate(timeout=10)
            self.assertEqual(local.returncode, 0, stderr)
            for proc in overlaps:
                _, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 2, stderr)
            for proc in collectors:
                stdout, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 1, stderr)
                self.assertTrue(any(r.get("submitting") for r in json.loads(stdout).values()))
            self.assertEqual((self.home / "calls").read_text(), "second\n")
        finally:
            gate.write_text("answer\n")
            first.communicate(timeout=10)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(self.study.read("o2"), b"2\n")


    def test_repeated_starts_of_one_job_run_its_work_once(self):
        self.commands(f"echo {{n:value}} >> {self.home}/starts; touch {{o}}", 2)
        self.script("sbatch", "echo 11")
        pool = self.study.submit()["pool"]
        script = self.study.home / "batches" / pool / "job.sh"
        jobs = [subprocess.Popen(["sh", script], cwd=self.root, stderr=subprocess.DEVNULL) for _ in range(4)]
        self.assertEqual(sorted(job.wait(10) for job in jobs), [0, 1, 1, 1])
        self.assertCountEqual((self.home / "starts").read_text().split(), ["0", "1"])
        self.assertTrue(self.study.collect(pool)[pool]["succeeded"])


class ProvenEnd(SlurmCase):
    """queued-once, when the end of earlier work is unknown"""

    def silent(self):
        """The scheduler accepted a job and then forgot it. No worker was ever seen."""
        self.commands("echo {n:value} > {o}", 2)
        self.script("sbatch", "echo 11")
        self.script("squeue", "")
        return self.study.submit("o0")["pool"]

    def test_unknown_work_stays_reserved_while_other_work_continues(self):
        pool = self.silent()
        report = self.study.collect(pool)[pool]
        self.assertTrue(report["running"])
        self.assertIn(f"praxic collect {pool} --confirm-ended", str(report["warnings"]))
        s = self.study
        for act in (lambda: s.run("o0"), lambda: s.submit("o0"), lambda: s.add(pool, "o1")):
            with self.assertRaisesRegex(Error, f"unknown.*11.*collect {pool} --confirm-ended"):
                act()
        self.assertEqual(self.study.run("o1")["ran"], ["w1"])
        self.study.value("another", 1)

    def test_a_job_that_died_without_a_word_ends_the_pool(self):
        pool = self.silent()
        self.script("sacct", "echo '11|job|NODE_FAIL'")
        self.assertFalse(self.study.collect(pool)[pool]["running"])
        self.assertEqual(self.study.run("o0")["ran"], ["w0"])

    def test_confirmation_releases_the_pool_even_without_slurm(self):
        for problem in ("", "echo offline >&2; exit 1", "echo garbage", None):
            with self.subTest(problem=problem):
                self.commands("echo {n:value} > {o}", 1)
                self.script("sbatch", "echo 11")
                self.script("squeue", "")
                pool = self.study.submit("o0", fresh=True)["pool"]
                if problem is None:
                    (self.home / "squeue").unlink()
                    (self.home / "sacct").unlink()
                else:
                    self.script("squeue", problem)
                report = self.study.collect(pool, confirm_ended=True)[pool]
                self.assertFalse(report["running"])
                self.assertEqual("could not be checked" in str(report.get("warnings")), problem != "")
                self.assertEqual(self.study.run("o0", fresh=True)["ran"], ["w0"])

    def test_confirmation_does_not_override_a_job_that_is_seen_running(self):
        pool = self.silent()
        for queue, accounting in (("echo 11 RUNNING", ""), ("exit 1", "echo '11|job|RUNNING'"),
                                  ("echo Maintenance tonight; echo 11 RUNNING", ""),
                                  ("exit 1", f"echo '12|praxic-{pool}|RUNNING'")):
            self.script("squeue", queue)
            self.script("sacct", accounting)
            with self.subTest(queue=queue), self.assertRaisesRegex(Error, pool):
                self.study.collect(pool, confirm_ended=True)
            self.assertIn(pool, self.study.status()["running"])

    def test_confirmation_does_not_override_a_worker_that_still_reports(self):
        pool = self.silent()
        self.script("squeue", "exit 1")
        beat = self.study.home / "batches" / pool / "workers/remote"
        engine.save(beat, dict(id="remote", host="elsewhere", slot=0, beat=1))
        with self.assertRaisesRegex(Error, pool):
            self.study.collect(pool, confirm_ended=True)
        os.utime(beat, (0, 0))  # it has been silent for longer than a lease
        self.assertFalse(self.study.collect(pool, confirm_ended=True)[pool]["running"])

    def test_a_pool_can_be_stopped_while_one_of_its_workers_is_unknown(self):
        self.commands("echo {n:value} > {o}", 1)
        self.script("sbatch", f"echo call >> {self.home}/calls; echo 1$(wc -l < {self.home}/calls)")
        self.script("scancel", f'echo "$@" >> {self.home}/cancelled')
        for queue, stopped in (("echo 11 RUNNING", "11"), ("exit 1", "11 12")):
            with self.subTest(queue=queue):
                (self.home / "calls").unlink(missing_ok=True)
                (self.home / "cancelled").unlink(missing_ok=True)
                self.script("squeue", queue)
                pool = self.study.submit("o0", jobs=2, idle_seconds=600)["pool"]
                self.assertEqual(self.study.close_pool(pool), {"closed": pool})
                self.assertIn("unknown", str(self.study.cancel(pool)["warnings"]))
                self.assertEqual((self.home / "cancelled").read_text().strip(), stopped)
                self.script("squeue", "")
                self.study.collect(pool, confirm_ended=True)


class ConcurrentBatches(SlurmCase):
    """parallel-work, requested separately"""

    def test_independent_batches_run_and_collect_without_interfering(self):
        self.commands("echo {n:value} > {o}", 2)
        first = self.study.submit("o0")["batch"]
        second = self.study.submit("o1")["batch"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.finish(first)["ran"], ["w0"])
        self.assertEqual(self.finish(second)["ran"], ["w1"])
        self.assertEqual(self.study.read("o0"), b"0\n")
        self.assertEqual(self.study.read("o1"), b"1\n")


class ContainedAndReportedFailure(EngineCase):
    """dependency-order after a failure, and no-silent-failure of the project"""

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
        self.assertEqual(s.show("broken")["state"], "failed")
        self.assertEqual(s.show("after")["state"], "blocked")

    def test_two_workers_join_both_inputs_and_isolate_a_failed_branch(self):
        self.commands("echo {n:value} > {o}; test {n:value} != 2", 3)
        s = self.study
        s.template("join", ["sh", "-c", "cat {a:path} {b:path} > {z}"], outputs=["z"])
        s.use("join", name="pair", inputs={"a": "o0", "b": "o1"})
        s.use("join", name="blocked", inputs={"a": "o1", "b": "o2"})
        self.upper("blocked.z", "descendant")
        batch = self.batch()
        workers = [self.worker(batch, "--cores", "1") for _ in range(2)]
        self.assertEqual([w.wait(10) for w in workers], [0, 0])
        report = s.collect(batch.name)[batch.name]
        self.assertEqual(s.read("pair.z"), b"0\n1\n")
        self.assertCountEqual(report["blocked"], ["blocked", "make-descendant"])
        self.assertEqual(list(report["failed"]), ["w2"])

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

    def test_interrupted_report_is_visible_from_status(self):
        self.commands("exit 7; echo ok > {o}", 1)
        batch = self.batch()
        engine.work(batch)
        self.study.batches.defer = True
        self.study.collect()
        self.assertIn(f"praxic collect {batch.name}", self.study.status()["next"])
        self.study.batches.acknowledge()
        self.assertNotIn(f"praxic collect {batch.name}", self.study.status()["next"])


class AddWhileRunning(SlurmCase):
    """worker-pool, with work added while it runs"""

    def stop(self, pool):
        if pool in self.study.status()["running"]:
            self.study.cancel(pool)
            self.finish(pool)

    def test_dependencies_and_correction_on_one_job(self):
        s = self.study
        self.commands("test {n:value} != 2 || exit 7; echo {n:value} > {o}", 3)
        self.upper("o1", "child")
        self.upper("o2", "blocked")
        pool = s.submit("o0", idle_seconds=30)["batch"]
        self.addCleanup(self.stop, pool)
        self.wait_for(lambda: s.collect(pool)[pool]["ran"])
        part = s.add(pool, "o1")["batch"]
        self.assertEqual(s.add(pool, "o1")["state"], "already queued")
        with self.assertRaisesRegex(Error, "collect"):
            s.add(pool, "child")
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][part]["ran"])
        old = s.run_of("o1")["id"]
        self.assertEqual(s.add(pool, "o1")["state"], "current")
        s.add(pool, "child")
        s.value("w1.n", 9)
        newer = s.add(pool, "o1")["batch"]
        fail = s.add(pool, "o2")["batch"]
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][fail]["failed"])
        s.value("w2.n", 8)
        retry = s.add(pool, "blocked")
        self.assertEqual(retry["operations"], ["w2", "make-blocked"])
        s.close_pool(pool)
        report = self.finish(pool)
        self.assertEqual(report["additions"][newer]["ran"], ["w1"])
        self.assertEqual(s.collect(pool)[pool], report)
        self.assertGreater(s.run_of("o1")["id"], old)
        self.assertEqual(s.read("o1"), b"9\n")
        self.assertEqual(s.read("child"), b"1\n")
        self.assertEqual(len(list(self.home.glob("*.args"))), 1)

    def test_correct_one_case_before_its_sibling_finishes(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 0; then touch {entered}; read x < {gate}; fi; "
                      "echo {n:value} > {o}", 2)
        s = self.study
        self.upper("o0", "child")
        pool = s.submit("o0", "o1", cores=2)["pool"]
        self.addCleanup(self.stop, pool)
        self.wait_for(entered.exists)
        self.wait_for(lambda: s.collect(pool)[pool]["ran"])
        with self.assertRaisesRegex(Error, "w0.*finish.*collect"):
            s.add(pool, "child")
        old = s.run_of("o1")["id"]
        s.value("w1.n", 9)
        added = s.add(pool, "o1")["batch"]
        self.wait_for(lambda: s.collect(pool)[pool]["additions"][added]["ran"])
        newer = s.run_of("o1")["id"]
        self.assertGreater(newer, old)
        s.value("w1.n", 1)
        s.collect(pool)
        self.assertEqual(s.run_of("o1")["id"], newer)
        gate.write_text("go\n")
        self.finish(pool)
        self.assertEqual(s.run_of("o1")["id"], newer)

    def test_local_cli_picks_up_work_while_another_command_is_running(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 0; then touch {entered}; read x < {gate}; fi; "
                      "echo {n:value} > {o}", 2)
        worker = self.start("run", "o0", "--cores", "2")
        self.wait_for(entered.exists)
        pool, = self.study.status()["running"]
        cli = self.start("add", pool, "o1")
        addition = json.loads(cli.communicate(timeout=10)[0])["batch"]
        self.wait_for(lambda: self.study.status()["operations"][addition]["w1"] == "finished")
        self.assertEqual(self.study.status()["operations"][pool]["w0"], "running")
        gate.write_text("go\n")
        report = json.loads(worker.communicate(timeout=10)[0])
        self.assertEqual(report["additions"][addition]["ran"], ["w1"])
        self.assertEqual(self.study.read("o1"), b"1\n")

    def test_collection_names_accepted_work_that_did_not_finish(self):
        self.commands("echo {n:value} > {o}", 2)
        self.script("sbatch", "echo 42")
        self.script("squeue", "echo 42 PENDING")
        pool = self.study.submit("o0")["pool"]
        added = self.study.add(pool, "o1")["batch"]
        self.script("squeue", "")  # the job is gone before it could run anything
        report = self.study.collect(pool)[pool]
        self.assertEqual(report["unfinished"], ["w0"])
        self.assertEqual(report["additions"][added]["unfinished"], ["w1"])

    def test_one_answer_covers_work_added_later(self):
        """no-silent-failure of the project"""
        self.commands("test {n:value} = 0 && touch {o}", 2)
        self.script("sbatch", "echo 42")
        self.script("squeue", "echo 42 PENDING")
        pool = self.study.submit("o0")["pool"]
        self.study.add(pool, "o1")
        engine.work(self.study.home / "batches" / pool)
        self.script("squeue", "")
        report = self.study.collect(pool)[pool]
        self.assertEqual((report["ran"], report["failed"]), (["w0"], {}))
        self.assertFalse(report["succeeded"])


class MixedWorkerSizes(MixedCase):
    """worker-pool, with workers of different sizes"""

    def test_cpu_and_gpu_jobs_share_one_workflow(self):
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
        self.assertEqual(self.study.read("post"), b"mesh\n-1\n7\n-1\n")
        self.assertIn("--exclusive", (self.home / "1.args").read_text())
        for flag in ("--account=lab", "--partition=gpu", "--time=5", "--gpus-per-node=1"):
            self.assertIn(flag, (self.home / "2.args").read_text())

    def test_work_that_fits_no_worker_is_refused_before_queueing(self):
        self.commands("touch {o}", 1, cores=2, nodes=2, gpus=1, memory=3000)
        with self.assertRaises(Error) as error:
            self.study.submit(workers=[CPU, GPU])
        for shortage in ("2 cores", "2 nodes", "1 gpus", "3000 MiB"):
            self.assertIn(shortage, str(error.exception))
        self.assertFalse((self.home / "1.args").exists())

    def test_another_gpu_job_takes_over_from_a_lost_one(self):
        self.commands(f"if mkdir {self.home}/first; then sleep 120; fi; echo yes > {{o}}", 1, gpus=1)
        pool = self.study.submit(workers=[CPU, dict(GPU, jobs=2)])["pool"]
        first = self.start(2)
        self.wait_for(lambda: (self.home / "first").exists())
        first.kill()
        first.wait(10)
        self.assertEqual(self.start(3).wait(10), 0)
        self.assertEqual(self.end(pool)["ran"], ["w0"])

    def test_pool_stays_open_for_a_gpu_job_still_in_the_queue(self):
        self.commands("echo {n:value} > {o}", 1, memory=3000)
        self.study.template("gpu", "touch {out}", outputs=["out"], resources={"gpus": 1})
        self.study.use("gpu", name="solve")
        pool = self.study.submit("o0", workers=[CPU, GPU])["pool"]
        self.assertEqual(self.start(1).wait(10), 0)
        added = self.study.add(pool, "solve.out")["batch"]
        self.assertEqual(self.start(2).wait(10), 0)
        self.assertTrue(self.study.status()["pools"][pool]["closed"])
        self.assertEqual(self.end(pool)["additions"][added]["ran"], ["solve"])

    def test_lost_gpu_worker_is_reported_and_retry_keeps_finished_work(self):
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
        final = self.end(pool)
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
        self.assertEqual(self.study.read("post"), b"mesh\n-1\n7\n-1\n")


if __name__ == "__main__":
    unittest.main()

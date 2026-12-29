"""Execution probes using private batches and real commands."""

import json
import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from unittest import mock

from praxic import Error
from praxic.workflow import engine
from tests.workflow.helpers import EngineCase, SlurmCase


class Audit(EngineCase):
    def test_success_keeps_full_log_and_status(self):
        self.commands("echo hello; echo goodbye >&2; echo ok > {o}", 1)
        report = self.study.run()
        self.assertNotIn("executions", report)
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
        self.assertNotIn("log_file", facts)
        self.assertEqual((self.root / report["archive"] / report["logs"]["w0"][0]).stat().st_size, 5005)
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

    def test_takeover_after_idle_deadline_stops_the_old_group(self):
        marker = self.root / "pid"
        self.commands(f'if test ! -f {marker}; then echo $$ > {marker}; exec sleep 60; fi; '
                      f'ps -o stat= -p $(cat {marker}) > {{o}} || true', 1)
        batch = self.batch()
        first = self.worker(batch)
        self.addCleanup(first.wait, 10)
        self.addCleanup(first.kill)
        limit = time.monotonic() + 10
        while not marker.exists() or not marker.read_text():
            self.assertLess(time.monotonic(), limit)
        pid = int(marker.read_text())
        def cleanup():
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(cleanup)
        spare = engine.Worker(batch)
        observed = threading.Event()
        abandoned = spare._abandoned
        def poll(name):
            observed.set()
            return abandoned(name)
        with mock.patch.object(spare, "_abandoned", poll):
            thread = threading.Thread(target=spare.work)
            thread.start()
            try:
                self.assertTrue(observed.wait(3))
                first.kill()
                first.wait(5)
                thread.join(10)
                self.assertFalse(thread.is_alive())
            finally:
                spare.halt()
                thread.join(5)
        self.study.collect()
        self.assertIn(self.study.read("o0")[:1], (b"", b"Z"))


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

    @mock.patch.dict(os.environ, PATH=os.defpath)
    def test_timeout_stops_local_mpi_ranks_in_their_own_process_groups(self):
        if not shutil.which("mpiexec"):
            self.skipTest("local MPI unavailable")
        pids = self.root / "pids"
        self.commands(f"echo $$ >> {pids}; exec sleep 30", 1, seconds=2, ranks=2)
        report = self.study.run(cores=2)
        self.assertIn("limit", report["failed"]["w0"]["error"])
        alive = []
        for pid in map(int, pids.read_text().split()):
            try:
                if engine._process(pid)[0] != b"Z":
                    alive.append(pid)
                    os.kill(pid, signal.SIGKILL)
            except (FileNotFoundError, ProcessLookupError):
                pass
        self.assertFalse(alive)


class Scheduling(EngineCase):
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

    def test_failed_output_storage_keeps_execution_and_log(self):
        self.commands("echo diagnostic; echo good > {o}", 1)
        batch = self.batch()
        worker = engine.Worker(batch)
        with mock.patch.object(worker.blobs, "put_file", side_effect=OSError("cannot store")):
            worker.work()
        result = engine.results(batch)["w0"]
        self.assertIn("cannot store", result["error"])
        self.assertEqual(result["facts"]["returncode"], 0)
        self.assertEqual(result["log"], "diagnostic\n")

    def test_frontier_checks_do_not_grow_quadratically_when_memory_is_full(self):
        self.commands("echo {n:value} > {o}", 50, memory=10)
        worker = engine.Worker(self.batch(), cores=2, memory=10)
        with mock.patch.object(worker, "_unfit", wraps=worker._unfit) as check:
            worker.work()
        self.assertEqual(len(worker.results), 50)
        self.assertLessEqual(check.call_count, 150)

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

    def test_local_workers_sharing_one_device_do_not_run_on_it_together(self):
        # A nonblocking file lock detects overlap without a physical GPU.
        script = self.root / "probe"
        self.commands(f"sh {script} > {{o}}", 2, gpus=1)
        batches = [self.study._batch(self.study._plan(f"o{i}")) for i in range(2)]
        script.write_text(
            f"exec 3>{self.root}/lock\n"
            "flock -n 3 || exit 9\n"
            "i=0; while [ $i -lt 100000 ]; do i=$((i + 1)); done\n"
            "echo $CUDA_VISIBLE_DEVICES\n"
        )
        with mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES=self.root.name):
            workers = [self.worker(batch, "--cores", "1") for batch in batches]
        for worker in workers:
            self.addCleanup(worker.wait, 10)
            self.addCleanup(worker.kill)
        self.assertEqual([w.wait(10) for w in workers], [0, 0])
        for batch in batches:
            self.assertEqual(self.study.collect(batch.name)[batch.name]["failed"], {})


class Recovery(EngineCase):
    def test_truncated_claim(self):
        self._damaged(True)

    def test_truncated_heartbeat(self):
        self._damaged(False)

    def _damaged(self, claim):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        (batch / "claims/0.0").write_text("" if claim else '{"id":"dead"}')
        (batch / "workers/dead").touch()
        with mock.patch.object(engine, "LEASE", 0.1):
            engine.work(batch, walltime=5)
        self.assertEqual(self.study.collect(batch.name)[batch.name]["ran"], ["w0"])

    def test_local_logical_cpu_ranks(self):
        ranks = len(os.sched_getaffinity(0))
        if not shutil.which("mpiexec") or not 1 < ranks <= 16:
            self.skipTest("requires MPI and a small machine")
        self.commands("echo $$ >> {o}", 1, ranks=ranks)
        self.assertFalse(self.study.run()["failed"])
        self.assertEqual(len(self.study.read("o0").splitlines()), ranks)

    def _running(self):
        marker = self.root / "started"
        self.commands(f"echo $$ $PWD > {marker}; exec sleep 20", 5)
        batch = self.batch()
        worker = self.worker(batch, "--cores", "1")
        self.addCleanup(worker.wait, 5)
        self.addCleanup(worker.kill)
        limit = time.monotonic() + 10
        while not marker.exists() or not marker.read_text():
            self.assertLess(time.monotonic(), limit)
        pid, folder = marker.read_text().split()
        def cleanup():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(cleanup)
        owner = json.loads((batch / "claims/0.0").read_text())
        return worker, batch, owner["runner"]["pid"], int(pid), Path(folder)

    def test_runner_kill(self):
        error = self.root / "stderr"
        original = subprocess.Popen
        with error.open("w") as stream, mock.patch(
            "subprocess.Popen", lambda *a, **kw: original(*a, stderr=stream, **kw)
        ):
            worker, batch, runner, pid, _ = self._running()
        os.kill(runner, signal.SIGKILL)
        worker.wait(5)
        self.assertIn("runner", error.read_text().lower())
        self.assertEqual(engine.results(batch), {})
        limit = time.monotonic() + 3
        while True:
            try:
                if engine._process(pid)[0] == b"Z":
                    break
            except FileNotFoundError:
                break
            self.assertLess(time.monotonic(), limit)

    def test_job_term(self):
        worker, batch, runner, _, _ = self._running()
        os.kill(runner, signal.SIGTERM)
        worker.terminate()
        worker.wait(5)
        self.assertEqual(engine.results(batch), {})

    def test_staged_inputs_removed(self):
        worker, _, runner, _, folder = self._running()
        worker.kill()
        worker.wait(5)
        limit = time.monotonic() + 5
        while folder.exists() and Path(f"/proc/{runner}").exists():
            if engine._process(runner)[0] == b"Z":
                break
            self.assertLess(time.monotonic(), limit)
        self.assertFalse(folder.exists())

    def test_command_receiving_job_signal_is_interrupted(self):
        worker, batch, runner, pid, _ = self._running()
        os.kill(runner, signal.SIGSTOP)
        try:
            worker.terminate()
            os.kill(pid, signal.SIGTERM)
        finally:
            os.kill(runner, signal.SIGCONT)
        worker.wait(5)
        self.assertEqual(engine.results(batch), {})

    def test_collection_waits_for_runner_after_worker_death(self):
        worker, batch, runner, _, _ = self._running()
        os.kill(runner, signal.SIGSTOP)
        try:
            worker.kill()
            worker.wait(5)
            self.assertEqual(self.study.status()["operations"][batch.name]["w0"], "running")
            self.assertTrue(self.study.collect(batch.name)[batch.name]["running"])
            for action in (lambda: self.study.collect(batch.name, confirm_ended=True), self.study.run):
                with self.assertRaises(Error) as problem:
                    action()
                self.assertIn(str(runner), str(problem.exception))
                self.assertIn(os.uname().nodename, str(problem.exception))
        finally:
            os.kill(runner, signal.SIGCONT)

    def test_empty_claim_in_status(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        engine.register_launcher(batch)
        (batch / "claims/0.0").touch()
        self.assertEqual(self.study.status()["operations"][batch.name]["w0"], "queued")

    def test_bad_failure_facts_are_contained(self):
        self.commands("exit 7", 1)
        batch = self.batch()
        engine.work(batch)
        path = batch / "results/0"
        result = json.loads(path.read_bytes())
        result["facts"]["seconds"] = "unknown"
        path.write_text(json.dumps(result))
        self.assertIn("Damaged", self.study.collect()[batch.name]["failed"]["w0"]["error"])

    def test_registration_preserves_declared_environment(self):
        self.study.template("probe", ["sh", "-c", 'echo "$ready" > {o}'],
                            outputs=["o"], env={"ready": "value"})
        self.study.use("probe", name="probe")
        self.study.run()
        self.assertEqual(self.study.read("probe.o"), b"value\n")


class FinalReview(EngineCase):
    def wait_for(self, condition):
        limit = time.monotonic() + 8
        while not condition():
            self.assertLess(time.monotonic(), limit)
            threading.Event().wait(0.005)

    def start_worker(self, batch):
        worker = self.worker(batch, "--cores", "1")
        self.addCleanup(worker.wait, 5)
        self.addCleanup(worker.kill)
        return worker

    def test_trapped_signal(self):
        for trap in ("exit 1", "exit 0", "echo ok > {o}; exit 0"):
            with self.subTest(trap=trap):
                marker = self.root / "pid"
                marker.unlink(missing_ok=True)
                self.commands(f"trap '{trap}' TERM; echo $$ > {marker}; while :; do :; done", 1)
                batch = self.batch()
                worker = self.start_worker(batch)
                self.wait_for(lambda: marker.exists() and marker.read_text())
                pid = int(marker.read_text())
                runner = json.loads((batch / "claims/0.0").read_text())["runner"]["pid"]
                os.kill(runner, signal.SIGSTOP)
                try:
                    # SIGSTOP can return before the runner thread that waits
                    # for this command has stopped. It could reap the zombie.
                    threads = Path(f"/proc/{runner}/task")
                    self.wait_for(lambda: all(engine._process(t.name)[0] == b"T"
                                              for t in threads.iterdir()))
                    os.kill(pid, signal.SIGTERM)
                    self.wait_for(lambda: engine._process(pid)[0] == b"Z")
                    worker.terminate()
                finally:
                    os.kill(runner, signal.SIGCONT)
                worker.wait(5)
                report = self.study.collect(batch.name)[batch.name]
                self.assertFalse(report["failed"])
                self.assertEqual(report["ran"], ["w0"] if "echo" in trap else [])

    def test_locked_work_directory(self):
        marker = self.root / "path"
        self.commands(f"pwd > {marker}; mkdir locked; touch locked/f; chmod 000 locked; echo ok > {{o}}", 1)
        self.study.run()
        folder = Path(marker.read_text().strip())
        self.assertFalse(folder.exists())

    def test_gpu_wait_does_not_claim_or_hold_a_core(self):
        gate, entered = self.root / "gate", self.root / "entered"
        os.mkfifo(gate)
        self.commands(f"if test {{n:value}} = 0; then touch {entered}; read x < {gate}; fi; echo ok > {{o}}", 2, gpus=1)
        s = self.study
        s.template("cpu", ["sh", "-c", "echo ok > {o}"], outputs=["o"])
        s.use("cpu", name="zzcpu")
        first = s._batch(s._plan("o0"))
        second = s._batch(s._plan("o1", "zzcpu.o"))
        with mock.patch.dict(os.environ, CUDA_VISIBLE_DEVICES=self.root.name):
            holder = self.start_worker(first)
            self.wait_for(entered.exists)
            other = self.start_worker(second)
            try:
                self.wait_for(lambda: "zzcpu" in engine.results(second) or bool(list((second / "logs").glob("0-*"))))
                self.assertEqual(s.status()["operations"][second.name]["w1"], "queued")
                self.wait_for(lambda: "zzcpu" in engine.results(second))
            finally:
                gate.write_text("go\n")
        self.assertEqual([w.wait(5) for w in (holder, other)], [0, 0])
        self.assertEqual(engine.results(second)["w1"]["status"], "ran")

    def test_runner_loss_stops_mpi_ranks(self):
        if not shutil.which("mpiexec"):
            self.skipTest("MPI unavailable")
        marker = self.root / "pids"
        self.commands(f"echo $$ >> {marker}; exec sleep 30", 1, ranks=2)
        batch = self.batch()
        worker = self.worker(batch, "--cores", "2")
        self.addCleanup(worker.wait, 5)
        self.addCleanup(worker.kill)
        self.wait_for(lambda: marker.exists() and len(marker.read_text().split()) == 2)
        runner = json.loads((batch / "claims/0.0").read_text())["runner"]["pid"]
        os.kill(runner, signal.SIGKILL)
        worker.wait(8)
        alive = []
        for pid in map(int, marker.read_text().split()):
            try:
                if engine._process(pid)[0] != b"Z":
                    alive.append(pid)
                    os.kill(pid, signal.SIGKILL)
            except (FileNotFoundError, ProcessLookupError):
                pass
        self.assertFalse(alive)

    def test_partial_gpu_reservation_is_released(self):
        from contextlib import ExitStack
        from praxic.workflow import runner

        first, second = self.root.name + "a", self.root.name + "b"
        with ExitStack() as holder:
            self.assertEqual(runner.reserve([second], 1, False, holder)[0], [second])
            with ExitStack() as waiting:
                self.assertLess(len(runner.reserve([first, second], 2, False, waiting)[0]), 2)
            with ExitStack() as other:
                self.assertEqual(runner.reserve([second, first], 1, False, other)[0], [first])


class CleanupAndSignals(EngineCase):
    def test_cleanup_without_chmod_nofollow(self):
        folder = self.root / "private"
        folder.mkdir()
        (folder / "file").touch()
        folder.chmod(0)
        chmod = os.chmod

        def older_glibc(path, mode, **kwargs):
            if not kwargs.get("follow_symlinks", True):
                raise NotImplementedError
            chmod(path, mode)

        with mock.patch.object(os, "chmod", older_glibc):
            engine.runner.cleanup(folder)
        self.assertFalse(folder.exists())

    def test_cleanup_never_changes_link_targets(self):
        target = self.root / "outside"
        target.write_text("original")
        target.chmod(0o644)
        self.commands(f"mkdir locked links; ln {target} locked/hard; ln -s {target} links/soft; "
                      "chmod 555 locked links; echo ok > {o}", 1)
        self.assertTrue(self.study.run()["current"])
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_cleanup_error_cannot_turn_interruption_into_failure(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        worker = engine.Worker(batch)
        remove = shutil.rmtree

        def denied(path, **kwargs):
            remove(path, ignore_errors=True)
            raise PermissionError("cleanup failed")

        def stop(*args):
            worker.halt()
            raise engine._Stopped

        with mock.patch.object(worker, "_execute", stop), \
                mock.patch.object(shutil, "rmtree", denied):
            worker.work()
        self.assertEqual(engine.results(batch), {})

    def test_stop_after_command_thread_returns_keeps_failure_unpublished(self):
        self.commands("exit 7", 1)
        batch = self.batch()
        worker = engine.Worker(batch)
        run = worker._run

        def late_stop(*args):
            result = run(*args)
            worker.halt()
            return result

        with mock.patch.object(worker, "_run", late_stop):
            worker.work()
        self.assertEqual(engine.results(batch), {})

    def test_launcher_exit_does_not_spare_child_ignoring_term(self):
        marker = self.root / "child"
        launcher = self.root / "mpiexec"
        launcher.write_text(f"""#!/bin/sh
trap 'sleep 30 & echo $! > {marker}.late; exit 0' TERM
sh -c 'trap "" TERM; echo $$ > {marker}; exec sleep 30' &
wait
""")
        launcher.chmod(0o755)
        self.commands("true > {o}", 1, ranks=2)
        with mock.patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"):
            batch = self.batch()
            worker = self.worker(batch, "--cores", "2")
        self.addCleanup(worker.wait, 5)
        self.addCleanup(worker.kill)
        limit = time.monotonic() + 10
        while not marker.exists() or not marker.read_text():
            self.assertLess(time.monotonic(), limit)
        pid = int(marker.read_text())
        runner = json.loads((batch / "claims/0.0").read_text())["runner"]["pid"]
        os.kill(runner, signal.SIGKILL)
        worker.wait(8)
        for child in (pid, int(marker.with_suffix(".late").read_text())):
            try:
                if engine._process(child)[0] != b"Z":
                    os.kill(child, signal.SIGKILL)
                    self.fail("launcher left its child running")
            except (FileNotFoundError, ProcessLookupError):
                pass

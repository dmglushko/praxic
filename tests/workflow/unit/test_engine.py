import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from contextlib import chdir
from pathlib import Path
from unittest import mock

from praxic import Error, open_study
from praxic.graph.records import VERSION
from praxic.workflow import engine, runner
from tests.helpers import downgrade, own, stranded
from tests.workflow.helpers import SOURCE, EngineCase, SlurmCase


class Workers(EngineCase):

    def test_completed_run_keeps_its_settings_after_the_template_changes(self):
        s = self.study
        command = ["sh", "-c", 'echo "$TOOLS" > {o}']
        s.template("t", command, outputs=["o"], env={"TOOLS": "/first"})
        s.use("t", name="build")
        s.run()
        s.template("t", command, outputs=["o"], env={"TOOLS": "/second"})
        self.assertEqual(s.show("build.o")["run"]["env"], {"TOOLS": "/first"})
        self.assertEqual(s.read("build.o"), b"/first\n")
        self.assertEqual(s.plan()["run"], ["build"])

    def test_local_gpus_must_be_offered_explicitly(self):
        self.commands("echo $CUDA_VISIBLE_DEVICES > {o}", 1, gpus=1)
        with mock.patch.dict(os.environ):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            self.assertIn("CUDA_VISIBLE_DEVICES=0 praxic run", self.study.run()["failed"]["w0"]["error"])
            os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
            self.assertIn("w0", self.study.run()["failed"])
            os.environ["CUDA_VISIBLE_DEVICES"] = self.root.name
            self.assertTrue(self.study.run()["current"])
            self.assertEqual(self.study.read("o0"), f"{self.root.name}\n".encode())

    def test_commands_keep_to_their_cores(self):
        gate = self.root / "gate"
        gate.mkdir()
        self.commands(
            f"taskset -pc $$ | sed 's/.*: //' > {{o}}; touch {gate}/{{n:value}}; "
            f"while [ ! -e {gate}/0 ] || [ ! -e {gate}/1 ]; do sleep 0.005; done",
            2,
            seconds=20,
        )
        self.study.run(cores=2)
        self.assertNotEqual(self.study.read("o0"), self.study.read("o1"))

    def test_too_large_for_this_machine(self):
        self.commands("true > {o}", 1, memory=10**9)
        self.assertIn("Needs 1000000000 memory", self.study.run()["failed"]["w0"]["error"])

    def test_time_limit_ends_the_whole_process_group(self):
        nap = f"77.{os.getpid() % 10000:04d}"
        self.commands(f"sleep {nap} & sleep {nap}; true > {{o}}", 1, seconds=1)
        start = time.monotonic()
        self.assertIn("limit of 1 seconds", self.study.run()["failed"]["w0"]["error"])
        self.assertLess(time.monotonic() - start, 5)
        self.assertNotEqual(subprocess.run(["pgrep", "-f", f"sleep {nap}"]).returncode, 0)

    def test_a_silent_worker_elsewhere_loses_its_claim_after_the_lease(self):
        self.commands("true > {o}", 1)
        batch = self.batch()
        other = {"id": "f" * 16, "host": "another-machine", "pid": 1}
        (batch / "claims" / "0.0").write_text(json.dumps(other))
        (batch / "workers" / other["id"]).write_text(json.dumps({**other, "beat": 3}))
        with mock.patch.object(engine, "LEASE", 0.15):
            start = time.monotonic()
            engine.work(batch)
            self.assertGreater(time.monotonic() - start, 0.14)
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
        started = self.root / "started"
        self.commands(f"touch {started}; sleep 30; true > {{o}}", 1)
        batch = self.batch()
        worker = self.worker(batch)
        while not started.exists():
            time.sleep(0.005)
        worker.send_signal(signal.SIGTERM)
        self.assertEqual(worker.wait(10), 0)
        # A graceful preemption releases the claim but still counts as a start.
        claim = json.loads((batch / "claims" / "0.0").read_text())
        self.assertTrue(json.loads((batch / "workers" / claim["id"]).read_text())["left"])
        self.assertEqual(engine.results(batch), {})

    def test_no_second_run_while_a_batch_works_on_it(self):
        gate = self.root / "gate"
        self.commands(f"while [ ! -e {gate} ]; do sleep 0.005; done; true > {{o}}", 1, seconds=20)
        other = open_study(self.root)
        self.addCleanup(other.close)
        batch = self.batch()
        thread = threading.Thread(target=lambda: engine.work(batch))
        thread.start()
        try:
            while not list((batch / "claims").iterdir()):
                time.sleep(0.005)
            with self.assertRaisesRegex(Error, "still working on w0"):
                other.run()
        finally:
            gate.touch()
            thread.join()
        self.assertEqual(self.study.run()["ran"], [])

    def test_collection_cannot_remove_a_local_batch_between_registration_and_start(self):
        self.commands("echo ok > {o}", 1)
        work = engine.work

        def before_start(batch, **options):
            with open_study(self.root) as other:
                self.assertTrue(other.collect()[batch.name]["running"])
                with self.assertRaisesRegex(Error, "still working on w0"):
                    other.submit()
            work(batch, **options)

        with mock.patch.object(engine, "work", before_start):
            self.assertTrue(self.study.run()["current"])

    def test_a_dead_unreaped_launcher_cannot_reserve_a_batch(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        with subprocess.Popen(["true"]) as child:
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            own(self.study, batch, {**engine._identity(), "pid": child.pid,
                                    "start_ticks": engine._process(child.pid)[1]})
            self.assertFalse(self.study.collect()[batch.name]["running"])
            self.assertEqual(self.study.run()["ran"], ["w0"])

    def test_a_recycled_pid_does_not_keep_a_batch_open(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        own(self.study, batch, {**engine._identity(), "start_ticks": engine._identity()["start_ticks"] - 1})
        self.assertFalse(self.study.collect()[batch.name]["running"])

    def test_an_edit_during_the_run_leaves_the_result_out_of_date(self):
        self.write("x.txt", "old")
        s = self.study
        s.file("x.txt")
        s.template("slow", ["sh", "-c", "cat {x:path} > {o}"], outputs=["o"])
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
        s.template("slow", ["sh", "-c", "cat {x:path} > {o}"], outputs=["o"])
        s.use("slow", inputs={"x": "x.txt"}, outputs={"o": "out"})
        late = self.batch()
        engine.work(late)
        s.collect(late.name, set_aside=True)
        self.write("x.txt", "new")
        s.run()
        (s.home / "set-aside" / late.name).rename(late)
        self.assertEqual(s.collect(late.name)[late.name]["ran"], ["slow:out"])
        self.assertEqual(s.read("out"), b"new")
        self.assertEqual(self.state("out"), "current")

    def test_program_digest_cache_notices_a_replaced_program(self):
        tool = self.root / "tool.sh"
        tool.write_text("#!/bin/sh\necho v1 > \"$1\"\n")
        tool.chmod(0o755)
        real_tool = os.path.realpath(tool)
        real_time = engine.time.time
        s = self.study
        s.template("run_tool", [str(tool), "{o}"], outputs=["o"])
        s.use("run_tool", name="r1", outputs={"o": "o1"})
        with mock.patch.object(engine.time, "time", lambda: real_time() + 60):
            s.run()
            self.assertIn(real_tool, engine._DIGESTS)
            first = s.show("o1")["run"]["program"]["digest"]
            tool.write_text("#!/bin/sh\necho version2 > \"$1\"\n")
            s.run("o1", fresh=True)
        second = s.show("o1")["run"]["program"]["digest"]
        self.assertNotEqual(first, second)
        self.assertEqual(s.read("o1"), b"version2\n")

    def test_stop_during_a_slow_finish_does_not_spin(self):
        self.commands("true > {o}", 1)
        batch = self.batch()
        worker = engine.Worker(batch, cores=1)
        entered = threading.Event()
        real_execute = worker._execute

        def slow_execute(*args):
            result = real_execute(*args)
            entered.set()
            time.sleep(0.25)
            return result

        worker._execute = slow_execute

        def stop_when_finishing():
            entered.wait(5)
            worker.halt()

        stopper = threading.Thread(target=stop_when_finishing)
        stopper.start()
        cpu_before = time.thread_time()
        worker.work()
        cpu_used = time.thread_time() - cpu_before
        stopper.join()
        self.assertLess(cpu_used, 0.1)
        self.assertEqual(engine.results(batch)["w0"]["status"], "ran")

    def test_wait_falls_back_without_pidfd_open(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        with mock.patch.object(runner.os, "pidfd_open", side_effect=OSError("unsupported")):
            process = subprocess.Popen(["true"], start_new_session=True)
            usage = runner._wait(process, time.monotonic() + 10, read_fd, False)
        self.assertEqual(process.returncode, 0)
        self.assertGreater(usage["peak"], 0)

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


class Slurm(SlurmCase):
    def test_batch_changes_cannot_escape_an_edit_rollback(self):
        self.commands("echo kept > {o}", 1)
        s = self.study
        batch = self.batch()
        engine.work(batch)
        for action in (s.collect, s.submit, s.run, s.clean, lambda: s.cancel(batch.name),
                       lambda: s.drop("o0")):
            with self.assertRaisesRegex(Error, "outside.*edit"):
                with s.edit():
                    action()
            self.assertTrue(batch.exists())
            self.assertFalse((batch / "cancel").exists())
        self.assertEqual(s.collect()[batch.name]["ran"], ["w0"])
        self.assertEqual(s.read("o0"), b"kept\n")

    def test_fresh_gpu_target_is_not_merged_into_a_reusable_dependency(self):
        self.commands("echo same > {o}", 1)
        s = self.study
        s.template("bench", "cp {x:path} {o}", outputs=["o"], resources={"gpus": 1})
        for name in ("first", "second"):
            s.use("bench", name=name, inputs={"x": "o0"})
        self.upper("first.o", "plot")
        self.finish(s.submit()["batch"])
        s.value("w0.n", 1)
        sent = s.submit("second.o", "plot", fresh=True)
        report = self.finish(sent["batch"])
        self.assertIn("second", report["ran"])
        self.assertNotIn("second.o", report["reused"])
        self.assertIn("first.o", report["reused"])

    def test_two_submitters_cannot_claim_the_same_operation(self):
        self.commands("date +%s%N > {o}", 1)
        tasks = self.study._tasks
        other = []

        def while_planning(plan):
            # The first client checked for live batches but has not published its own.
            other.append(subprocess.run(
                [sys.executable, "-c", "from praxic.workflow import batches; batches.LOCK_TIMEOUT = 0.05; "
                 "from praxic.cli import main; raise SystemExit(main())", "--root", str(self.root), "submit"],
                env={**os.environ, "PYTHONPATH": str(SOURCE)}, capture_output=True,
                text=True, timeout=10,
            ))
            return tasks(plan)

        with mock.patch.object(self.study, "_tasks", while_planning):
            sent = self.study.submit()
        self.finish(sent["batch"])
        self.assertEqual(len(list(self.home.glob("*.args"))), 1)
        self.assertEqual(other[0].returncode, 2)
        self.assertIn("another process", other[0].stderr)
        self.assertTrue(self.study.check()["current"])

    def test_a_hidden_pool_still_holds_its_operations(self):
        self.commands("date +%s%N > {o}", 1)
        first = self.batch()
        engine.work(first)
        hidden = self.root / "hidden"
        first.rename(hidden)
        with self.assertRaisesRegex(Error, first.name):
            self.batch()
        hidden.rename(first)
        self.assertEqual(self.study.collect()[first.name]["ran"], ["w0"])

    def test_submit_and_collect(self):
        self.commands("sleep 0.02; true > {o}", 6, cores=2, memory=100)
        sent = self.study.submit(jobs=2, minutes=5, partition="compute", extra=["--exclusive"])
        self.assertEqual(sent["jobs"], ["1", "2"])
        arguments = (self.home / "1.args").read_text().splitlines()
        for wanted in ("--cpus-per-task=2", "--mem-per-cpu=50M", "--partition=compute", "--time=5",
                       "--exclusive"):
            self.assertIn(wanted, arguments)
        report = self.finish(sent["batch"])
        self.assertTrue(self.study.check()["current"])
        self.assertEqual(self.study.collect(), {})
        self.assertEqual(report["job_ids"], ["1", "2"])
        self.assertEqual(len(report["ran"]), 6)
        self.assertEqual(self.study.collect(sent["batch"])[sent["batch"]], report)
        self.assertTrue((self.root / report["archive"] / "jobs.json").exists())

    def test_default_gpu_allocation(self):
        self.commands("echo $CUDA_VISIBLE_DEVICES > {o}", 1, gpus=1)
        sent = self.study.submit()
        args = (self.home / "1.args").read_text().splitlines()
        self.assertIn("--ntasks=1", args)
        self.assertIn("--gpus-per-node=1", args)
        self.assertIn("--mem-per-cpu=2048M", args)
        self.finish(sent["batch"])
        self.assertTrue(self.study.check()["current"])
        warning, = self.study.submit("o0", partition="gpu-b")["warnings"]
        self.assertIn("unknown", warning)
        self.assertIn("gpu-b", warning)

    def test_module_paths_reach_a_slurm_command_without_inheriting_other_variables(self):
        s = self.study
        s.template("t", ["sh", "-c", 'echo "$LD_LIBRARY_PATH|$CMAKE_PREFIX_PATH|$OTHER" > {o}'],
                   outputs=["o"], env={"LD_LIBRARY_PATH": "/lib1:/lib2", "CMAKE_PREFIX_PATH": "/opt"})
        s.use("t", name="build")
        with mock.patch.dict(os.environ, OTHER="hidden", CMAKE_PREFIX_PATH="/wrong"):
            self.finish(s.submit()["batch"])
        self.assertEqual(s.read("build.o"), b"/lib1:/lib2|/opt|\n")

    def test_worker_launch_pins_the_interpreter_and_ignores_a_checkout_in_the_working_directory(self):
        s = self.study
        s.template("t", ["sh", "-c", 'echo "$TOOLS" > {o}'], outputs=["o"], env={"TOOLS": "/declared"})
        s.use("t", name="build")
        self.write("praxic/__init__.py", 'raise RuntimeError("wrong Praxic")')
        executable = Path(sys.executable)
        current = self.root / "current"
        current.symlink_to(executable.parent)
        (self.home / "sbatch").write_text("#!/bin/sh\necho 41\n")
        (self.home / "squeue").write_text("#!/bin/sh\nexit 0\n")
        db = s.records.db
        downgrade(s, 10)
        with mock.patch.object(sys, "executable", str(current / executable.name)):
            batch = s.submit()["batch"]
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], VERSION)
        current.unlink()
        with chdir(self.root):
            subprocess.run(["sh", s.home / "batches" / batch / "job.sh"], check=True, timeout=15)
        self.assertEqual(s.collect()[batch]["ran"], ["build"])
        self.assertEqual(s.read("build.o"), b"/declared\n")
        self.assertEqual(s.show("build.o")["run"]["env"], {"TOOLS": "/declared"})

    def test_a_batch_of_another_format_is_refused_and_kept(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        path = batch / "manifest.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "format": engine.BATCH_FORMAT + 1}))
        for action in (self.study.collect, self.study.run, self.study.submit, lambda: engine.work(batch)):
            with self.assertRaisesRegex(Error, f"{batch.name}.*version that submitted it"):
                action()
        self.assertTrue(batch.exists())

    def test_partition_changes_warn_about_current_gpu_results_and_allow_a_fresh_run(self):
        self.commands("echo ok > {o}", 1, gpus=1)
        s = self.study
        with mock.patch.dict(os.environ, SLURM_JOB_PARTITION="gpu-a", SLURM_JOB_ID="41"):
            self.finish(s.submit("o0", partition="gpu-a")["batch"])
        self.assertEqual(s.show("o0")["run"]["partition"], "gpu-a")
        self.assertEqual(s.show("o0")["run"]["job_id"], "41")
        self.assertNotIn("warnings", s.submit("o0", partition="gpu-a"))
        different = s.submit("o0", partition="gpu-b")
        self.assertEqual(different["jobs"], [])
        warning, = different["warnings"]
        for word in ("o0", "gpu-a", "gpu-b", "--fresh"):
            self.assertIn(word, warning)
        with mock.patch.dict(os.environ, SLURM_JOB_PARTITION="gpu-b"):
            fresh = s.submit("o0", partition="gpu-b", fresh=True)
        self.assertNotIn("warnings", fresh)
        self.assertEqual(self.finish(fresh["batch"])["ran"], ["w0"])
        self.assertEqual(s.show("o0")["run"]["partition"], "gpu-b")

    def test_gpu_reuse_discovered_by_worker_warns_on_collection(self):
        self.commands("echo unchanged > {o}", 1)
        s = self.study
        s.template("bench", "cp {x:path} {y}", outputs=["y"], resources={"gpus": 1})
        s.use("bench", inputs={"x": "o0"}, outputs={"y": "time"})
        with mock.patch.dict(os.environ, SLURM_JOB_PARTITION="gpu-a"):
            self.finish(s.submit("time", partition="gpu-a")["batch"])
        s.value("w0.n", 1)
        sent = s.submit("time", partition="gpu-b")
        self.assertNotIn("warnings", sent)
        finished = self.finish(sent["batch"])
        self.assertEqual(finished["reused"], ["time"])
        self.assertIn("gpu-a", finished["warnings"][0])

    def test_automatic_collection_keeps_warnings_and_extra_cannot_hide_a_partition(self):
        self.commands("echo same > {o}", 1)
        s = self.study
        s.template("bench", "cp {x:path} {y}", outputs=["y"], resources={"gpus": 1})
        s.use("bench", inputs={"x": "o0"}, outputs={"y": "timing"})
        with mock.patch.dict(os.environ, SLURM_JOB_PARTITION="gpu-a"):
            self.finish(s.submit("timing", partition="gpu-a")["batch"])
        for flag in ("--partition=gpu-b", "-pgpu-b"):
            with self.assertRaisesRegex(Error, "Use --partition"):
                s.submit("timing", extra=[flag])
        for i, action in enumerate((s.run, s.submit), 1):
            s.value("w0.n", i)
            batch = stranded(s, partition="gpu-b")
            engine.work(batch, gpus=1)
            warning, = action()["warnings"]
            self.assertIn(batch.name, warning)
            self.assertIn("gpu-a", warning)

    def test_round_up_slurm_memory_but_keep_the_worker_budget(self):
        self.commands("true > {o}", 1, memory=100)
        sent = self.study.submit(cores=2, memory=101)
        args = (self.home / "1.args").read_text().splitlines()
        self.assertEqual([a for a in args if a.startswith("--mem")], ["--mem-per-cpu=51M"])
        script = self.study.home / "batches" / sent["batch"] / "job.sh"
        self.assertIn("--memory 101", script.read_text())
        self.finish(sent["batch"])
        self.assertTrue(self.study.check()["current"])

    def test_worker_and_slurm_both_count_cores_per_rank(self):
        self.commands("echo $OMP_NUM_THREADS > {o}", 1, cores=1, ranks=2, memory=101)
        refused = self.study.run(cores=1)
        self.assertIn("Needs 2 cores", refused["failed"]["w0"]["error"])
        sent = self.study.submit()
        args = (self.home / "1.args").read_text().splitlines()
        self.assertIn("--cpus-per-task=2", args)
        self.assertIn("--mem-per-cpu=51M", args)
        self.finish(sent["batch"])
        step = (self.home / "srun.args").read_text().splitlines()
        self.assertEqual(step[:4], ["--nodes=1", "--ntasks=2", "--ntasks-per-node=2", "--cpus-per-task=1"])
        self.assertEqual(len(self.study.show("o0")["run"]["cpus"]), 2)
        self.assertNotIn("max_process_rss_mib", self.study.show("o0")["run"])
        self.assertEqual(self.study.read("o0"), b"1\n")

    def test_site_specific_memory_and_task_options(self):
        self.commands("true > {o}", 1)
        extra = ["--ntasks=1", "--mem-per-cpu=4096M"]
        with self.assertRaisesRegex(Error, "Remove the extra Slurm memory"):
            self.study.submit(memory=1024, extra=extra)
        sent = self.study.submit(extra=extra)
        args = (self.home / "1.args").read_text().splitlines()
        self.assertEqual([a for a in args if a.startswith(("--ntasks=", "--mem"))], extra)
        self.finish(sent["batch"])
        self.assertTrue(self.study.check()["current"])

    def test_cancel_and_submit_again(self):
        self.commands("sleep 30; true > {o}", 1)
        sent = self.study.submit()
        self.study.cancel(sent["batch"])
        # Cancellation may precede the very first worker heartbeat.
        self.script("sacct", f"echo '1|praxic-{sent['batch']}|CANCELLED'")
        report = self.finish(sent["batch"])
        self.assertEqual(report["unfinished"], ["w0"])
        self.assertEqual(self.study.plan()["run"], ["w0"])

    def test_several_nodes(self):
        self.commands("echo $SLURM_JOB_ID > {o}", 1, nodes=2)
        with mock.patch.dict(os.environ, SLURM_JOB_ID="99"):
            sent = self.study.submit()
        self.assertIn("--nodes=2", (self.home / "1.args").read_text())
        self.assertIn("--ntasks=2", (self.home / "1.args").read_text())
        self.assertEqual(self.finish(sent["batch"])["failed"], {})
        self.assertEqual(self.study.read("o0"), b"99\n")

    def test_a_job_smaller_than_an_operation(self):
        self.commands("true > {o}", 1, cores=4)
        with self.assertRaisesRegex(Error, "needs 4 cores"):
            self.study.submit(cores=2)
        self.assertEqual(self.study.batches.active(), [])

    def test_a_refused_job_leaves_no_reservation(self):
        # A mistyped partition should not require manual recovery.
        self.commands("true > {o}", 1)
        for reply in (
            "sbatch: error: No such partition",
            "sbatch: error: Batch job submission failed: Invalid partition name specified",
            "sbatch: error: invalid partition specified: missing\n"
            "sbatch: error: Batch job submission failed: Invalid partition name specified",
            "sbatch: unrecognized option '--brief'",
            "sbatch: error: Batch job submission failed: Invalid account or account/partition combination specified",
            "sbatch: error: Batch job submission failed: Memory required by task is not available",
            "sbatch: error: Batch job submission failed: Job size specification needs to be provided",
            "sbatch: error: This job submission doesn't specify the number of tasks. Specify '--ntasks=<ntasks>'.\n"
            "sbatch: error: This job submission doesn't specify the amount of memory per-cpu (or per-gpu). "
            "Specify '--mem-per-cpu=<mem>'.\n"
            "sbatch: error: Batch job submission failed: Job size specification needs to be provided",
        ):
            for warning in ("", "sbatch: warning: site default selected\n", "site notice\nsbatch: info: defaults\n"):
                with self.subTest(reply=reply, warning=warning):
                    (self.home / "sbatch").write_text(f'#!/bin/sh\necho "{warning}{reply}" >&2; exit 1\n')
                    with self.assertRaises(Error) as issue:
                        self.study.submit(cores=3, memory=19000)
                    self.assertIn(reply, str(issue.exception))
                    if "memory" in reply.lower():
                        self.assertIn("19000 MiB / 3 CPUs", str(issue.exception))
                        self.assertIn("6334 MiB per CPU", str(issue.exception))
                        self.assertIn("praxic show", str(issue.exception))
                        self.assertIn("Revising a memory request", str(issue.exception))
                    else:
                        self.assertNotIn("MiB per CPU", str(issue.exception))
                    self.assertEqual(self.study.batches.active(), [])


class WorkingDirectoryIsolation(EngineCase):
    """Current default behavior: each operation runs in an isolated directory."""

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


if __name__ == "__main__":
    unittest.main()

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
from praxic.workers import engine
from tests.workers.helpers import SOURCE, EngineCase, SlurmCase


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
            os.environ["CUDA_VISIBLE_DEVICES"] = "2"
            self.assertTrue(self.study.run()["current"])
            self.assertEqual(self.study.read("o0"), b"2\n")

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
        self.assertEqual(list((batch / "claims").iterdir()), [])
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
        code = "import sys; from praxic.workers import engine; engine.register_launcher(sys.argv[1])"
        with subprocess.Popen([sys.executable, "-c", code, batch]) as child:
            exited = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
            self.assertEqual(exited.si_status, 0)
            self.assertTrue((batch / "workers" / "launcher").is_file())
            self.assertFalse(self.study.collect()[batch.name]["running"])
            self.assertEqual(self.study.run()["ran"], ["w0"])

    def test_a_recycled_pid_does_not_keep_a_batch_open(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        path = engine.register_launcher(batch)
        owner = json.loads(path.read_text())
        owner["start_ticks"] -= 1
        path.write_text(json.dumps(owner))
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
        hidden = self.root / "hidden"
        late.rename(hidden)
        self.write("x.txt", "new")
        s.run()
        hidden.rename(late)
        s.collect()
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
        self.commands("echo ok > {o}", 1)
        with mock.patch.object(engine.os, "pidfd_open", side_effect=OSError("unsupported")):
            report = self.study.run()
        self.assertEqual(report["failed"], {})
        self.assertEqual(self.study.read("o0"), b"ok\n")
        self.assertGreater(self.study.show("o0")["run"]["max_process_rss_mib"], 0)

    def test_show_labels_old_rss_measurements_without_rewriting_the_run(self):
        self.commands("echo ok > {o}", 1)
        batch = self.batch()
        engine.work(batch)
        path = batch / "results" / "0"
        result = json.loads(path.read_text())
        facts = result["facts"]
        facts.pop("max_process_rss_mib")
        facts["peak_memory"] = 832.0
        path.write_text(json.dumps(result))
        self.study.collect()
        shown = self.study.show("o0")["run"]
        self.assertEqual(shown["max_process_rss_mib"], 832.0)
        self.assertNotIn("peak_memory", shown)
        self.assertEqual(self.study.run_of("o0")["facts"]["peak_memory"], 832.0)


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
                [sys.executable, "-m", "praxic", "--root", str(self.root), "submit"],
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

    def test_collect_refuses_duplicate_batches_before_binding_either_result(self):
        self.commands("date +%s%N > {o}", 1)
        first = self.batch()
        engine.work(first)
        hidden = self.root / "hidden"
        first.rename(hidden)
        second = self.batch()
        engine.work(second)
        hidden.rename(first)
        with self.assertRaisesRegex(Error, "w0") as problem:
            self.study.collect()
        self.assertIn(first.name, str(problem.exception))
        self.assertIn(second.name, str(problem.exception))
        self.assertFalse(self.study.check()["current"])
        self.assertCountEqual(engine.batches(self.study.home), [first, second])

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
        db.execute("PRAGMA user_version=9")
        with mock.patch.object(sys, "executable", str(current / executable.name)):
            batch = s.submit()["batch"]
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
        current.unlink()
        with chdir(self.root):
            subprocess.run(["sh", s.home / "batches" / batch / "job.sh"], check=True, timeout=15)
        self.assertEqual(s.collect()[batch]["ran"], ["build"])
        self.assertEqual(s.read("build.o"), b"/declared\n")
        self.assertEqual(s.show("build.o")["run"]["env"], {"TOOLS": "/declared"})

    def test_mismatched_execution_settings_reject_a_result_and_its_dependents(self):
        s = self.study
        s.template("t", ["sh", "-c", 'echo "$TOOLS" > {o}'], outputs=["o"], env={"TOOLS": "/declared"})
        s.use("t", name="build")
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        s.use("copy", name="use", inputs={"x": "build.o"})
        for key in ("env", "worker_format"):
            batch = self.batch()
            engine.work(batch)
            path = batch / "results" / "0"
            raw = json.loads(path.read_text())
            raw["facts"][key] = {"TOOLS": "/wrong"} if key == "env" else 1
            path.write_text(json.dumps(raw))
            report = s.collect()[batch.name]
            self.assertIn("environment", report["failed"]["build"]["error"])
            self.assertEqual(report["blocked"], ["use"])
            self.assertEqual(s.plan()["run"], ["build", "use"])

    def test_queued_old_batch_can_finish_and_warns_about_missing_environment_information(self):
        s = self.study
        s.template("t", ["sh", "-c", 'echo "$TOOLS" > {o}'], outputs=["o"], env={"TOOLS": "/old"})
        s.use("t", name="build")
        batch = self.batch()
        path = batch / "manifest.json"
        manifest = json.loads(path.read_text())
        self.assertNotIn("tasks", manifest)  # pre-format workers cannot read this
        manifest["tasks"] = manifest.pop("commands")
        del manifest["format"]
        path.write_text(json.dumps(manifest))
        engine.work(batch)
        path = batch / "results" / "0"
        raw = json.loads(path.read_text())
        for key in ("env", "worker_format"):
            del raw["facts"][key]
        path.write_text(json.dumps(raw))
        report = s.collect()[batch.name]
        self.assertIn("older worker", report["warnings"][0])
        self.assertEqual(report["ran"], ["build"])
        self.assertEqual(s.read("build.o"), b"/old\n")
        self.assertTrue(s.check()["current"])

        # A previous collector saved no warning. Leave its report unchanged.
        saved = self.root / report["archive"] / "report.json"
        saved.write_text(json.dumps({k: v for k, v in report.items() if k != "warnings"}))
        original = saved.read_bytes()
        for result in (s.collect(batch.name)[batch.name], s.check(), s.verify(), s.trace("build.o"),
                       s.show("build.o"), s.run("build.o"), s.submit("build.o")):
            warning, = result["warnings"]
            for word in ("build.o", "TOOLS", "--fresh"):
                self.assertIn(word, warning)
        self.assertEqual(saved.read_bytes(), original)
        s.clone("build", "other")
        self.assertIn("other.o", s.plan("other.o")["warnings"][0])
        self.assertIn("other.o", s.submit("other.o")["warnings"][0])
        self.assertNotIn("warnings", s.run("build.o", fresh=True))
        self.assertNotIn("warnings", s.check("build.o"))
        self.assertIn("warnings", s.collect(batch.name)[batch.name])
        self.assertIn("warnings", s.check("other.o"))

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
            batch = s._batch(s._plan(), partition="gpu-b")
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
        self.assertEqual(engine.batches(self.study.home), [])

    def test_a_refused_job_leaves_nothing_behind(self):
        # These five controller replies refuse the request before accepting a
        # job. A mistyped partition should not require manual recovery. Other
        # errors, including site memory messages, keep the reservation.
        self.commands("true > {o}", 1)
        for reply in (
            "sbatch: error: No such partition",
            "sbatch: error: Batch job submission failed: Invalid partition name specified",
            "sbatch: error: invalid partition specified: missing\n"
            "sbatch: error: Batch job submission failed: Invalid partition name specified",
            "sbatch: unrecognized option '--brief'",
            "sbatch: error: Batch job submission failed: Invalid account or account/partition combination specified",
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
                    self.assertIn("19000 MiB / 3 CPUs", str(issue.exception))
                    self.assertIn("6334 MiB per CPU", str(issue.exception))
                    self.assertIn("praxic show", str(issue.exception))
                    self.assertIn("Revising a memory request", str(issue.exception))
                    self.assertEqual(engine.batches(self.study.home), [])


if __name__ == "__main__":
    unittest.main()

"""The promises in docs/promises.md, as a researcher meets them. Each class is named after one."""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import praxic
from praxic import Error, Text, view
from praxic.graph import changes
from praxic.workflow import engine
from tests.helpers import StudyCase
from tests.machines import Elsewhere, on
from tests.workflow.helpers import SlurmCase

ROD = Path(__file__).resolve().parents[2] / "examples" / "rod"
HAVE_LEAN = "PRAXIC_LEAN" in os.environ or bool(shutil.which("lean"))


def _load_rod():
    spec = importlib.util.spec_from_file_location("praxic_example_rod_study", ROD / "study.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CompleteRecord(StudyCase):
    """complete-record"""

    def test_a_plot_before_its_solution_exists_and_after_it_is_deleted(self):
        self.solver(threads=(8,))
        self.upper()
        self.assertEqual(self.state("plot"), "not run")
        before = self.roots("plot")
        self.study.run()
        self.study.drop("solution8")
        self.assertEqual(self.roots("plot"), before)
        self.assertIn("solution8", self.study.trace("plot")["steps"])
        self.assertEqual(self.state("plot"), "current")
        dropped = self.study.show("solution8")
        self.assertEqual((dropped["state"], dropped["from"], dropped["bytes_available"]),
                         ("current", "solve8", False))

    def test_equal_measurements_stay_two(self):
        s = self.study
        s.value("sample", 1)
        s.template("measure", "cp {sample:path} {value}", outputs=["value"], inputs={"repeat": None})
        for n in (1, 2):
            s.use("measure", name=f"m{n}", inputs={"sample": "sample", "repeat": n},
                  outputs={"value": f"value{n}"})
        self.assertCountEqual(s.run()["ran"], ["m1", "m2"])
        self.assertEqual(s.read("value1"), s.read("value2"))
        s.withdraw("value1", "The sensor was loose")
        self.assertEqual((self.state("value1"), self.state("value2")), ("withdrawn", "current"))


class TraceBothWays(StudyCase):
    """trace-both-ways"""

    def test_one_measurement_was_wrong(self):
        s = self.study
        for n in range(1, 5):
            s.file(self.write(f"m{n}", str(n)))
        s.template("sum", ["sh", "-c", "cat {runs/:path}/* > {o}"], outputs=["o"])
        for name, used in (("early", (1, 2)), ("late", (3, 4))):
            s.use("sum", name=f"sum-{name}", outputs={"o": name},
                  inputs={"runs/": {f"r{n}": f"m{n}" for n in used}})
            self.upper(name, f"plot-{name}")
        s.run()
        s.judge("rising", "The value rises", evidence=["plot-early"], who="Ada", reasoning="I looked")
        found = s.affects("m2")
        self.assertCountEqual(found["may_change"] + found["loses_support"], ["early", "plot-early", "rising"])
        self.assertLessEqual({"m1", "m2"}, self.roots("rising"))
        self.assertFalse({"m3", "m4"} & self.roots("rising"))
        s.withdraw("m2", "The sensor was loose")
        self.assertEqual(self.state("rising"), "unsupported")
        self.assertEqual(self.state("plot-late"), "current")

    def test_a_claim_stands_in_for_an_input_in_both_directions(self):
        self.solver()
        self.upper()
        self.threads_claim()
        self.assertIn("no-threads", self.roots("plot"))
        self.assertNotIn("solve8.threads", self.roots("plot"))
        self.assertIn("plot", self.study.affects("no-threads")["loses_support"])
        self.assertNotIn("plot", self.study.affects("solve8.threads")["may_change"])


class CurrentMeansCurrent(StudyCase):
    """current-means-current, alongside random histories in test_histories.py"""

    def test_visible_file_name_env_and_counted_resources_invalidate_results(self):
        s = self.study
        self.write("a.txt", "hello")
        self.write("b.txt", "hello")
        s.file("src", "a.txt")
        s.template("hidden", ["sh", "-c", "ls {x:path} > {o}"], outputs=["o"])
        s.template("named", ["sh", "-c", "printf %s {x:path:own} > {o}"], outputs=["o"])
        s.use("hidden", inputs={"x": "src"}, outputs={"o": "hid"}, name="use-hidden")
        s.use("named", inputs={"x": "src"}, outputs={"o": "own"}, name="use-named")
        s.run()
        self.assertEqual(s.read("own"), b"a.txt")

        # Same bytes under another file name: hidden name stays current, visible name does not.
        s.file("src", "b.txt")
        self.assertEqual(self.state("hid"), "current")
        self.assertEqual(self.state("own"), "out of date")
        s.run("own")
        self.assertEqual(s.read("own"), b"b.txt")

        # Captured environment and counted resources affect freshness; uncounted limits do not.
        s.template("envop", ["sh", "-c", 'printf "%s:%s" "$MODE" "{n:value}" > {o}'],
                   outputs=["o"], env={"MODE": "fast"}, resources={"cores": 1, "memory": 256, "seconds": 30})
        s.use("envop", inputs={"n": 1}, outputs={"o": "env_out"}, name="run-env")
        s.run("env_out")
        self.assertEqual(s.read("env_out"), b"fast:1")

        s.template("envop", ["sh", "-c", 'printf "%s:%s" "$MODE" "{n:value}" > {o}'],
                   outputs=["o"], env={"MODE": "fast"}, resources={"cores": 1, "memory": 512, "seconds": 60})
        self.assertEqual(self.state("env_out"), "current")

        s.template("envop", ["sh", "-c", 'printf "%s:%s" "$MODE" "{n:value}" > {o}'],
                   outputs=["o"], env={"MODE": "slow"}, resources={"cores": 1, "memory": 512, "seconds": 60})
        self.assertEqual(self.state("env_out"), "out of date")
        s.run("env_out")
        self.assertEqual(s.read("env_out"), b"slow:1")

        s.template("envop", ["sh", "-c", 'printf "%s:%s" "$MODE" "{n:value}" > {o}'],
                   outputs=["o"], env={"MODE": "slow"}, resources={"cores": 2, "memory": 512, "seconds": 60})
        self.assertEqual(self.state("env_out"), "out of date")

    def test_changed_judgment_evidence_invalidates_what_relies_on_it(self):
        self.solver()
        self.study.run("solution4")
        self.study.judge("no-threads", "Threads do not matter",
                         evidence=["solution4"], who="Ada", reasoning="Checked")
        self.study.ignore("threads", template="solve", outputs=["solution"],
                          because="no-threads", given={"code": "solver.py"})
        self.study.run("solution8")
        self.assertEqual(self.state("solution8"), "current")
        self.write("matrix.txt", "B")
        self.assertEqual(self.state("no-threads"), "waiting")
        self.assertNotEqual(self.state("solution8"), "current")
        self.study.run("solution4")
        self.assertEqual(self.state("no-threads"), "needs review")
        self.assertNotEqual(self.state("solution8"), "current")


class OpenAssumptions(StudyCase):
    """open-assumptions"""

    def test_threads_matter_after_all(self):
        self.solver()
        self.upper()
        self.threads_claim()
        self.study.run("solution4")
        self.study.run("plot")
        self.assertEqual(self.study.read("plot"), b"A BY 4")
        self.assertIn("no-threads", self.roots("plot"))
        lost = self.study.withdraw("no-threads", "Two runs differ")
        self.assertIn("plot", lost["loses_support"])
        self.assertNotEqual(self.state("plot"), "current")
        self.study.run()
        self.assertEqual(self.study.read("plot"), b"A BY 8")
        self.assertNotIn("no-threads", self.roots("plot"))

    def test_assumption_only_excuses_its_outputs_program_command_and_not_own_evidence(self):
        self.solver()
        self.study.run("solution4")
        self.study.judge("no-threads", "Threads do not matter",
                         evidence=["solution4"], who="Ada", reasoning="Checked 4 threads")
        self.study.ignore("threads", template="solve", outputs=["solution"],
                          because="no-threads", given={"code": "solver.py"})

        # Excuses threads for solution8, never for its own evidence (solution4) or another output (timing8).
        report = self.study.run("solution8")
        self.assertEqual(report["reused"], ["solution8"])
        self.assertEqual(self.study.read("solution8"), b"A by 4")
        self.assertIn("solve4.threads", self.roots("solution4"))
        self.assertNotIn("no-threads", self.roots("solution4"))
        self.assertEqual(self.study.run("timing8")["ran"], ["solve8"])
        self.assertEqual(self.study.read("timing8"), b"8")

        # Editing the program or command stops the assumption from excusing threads.
        self.write("solver.py", (self.root / "solver.py").read_text() + "# v2\n")
        self.assertNotEqual(self.state("solution8"), "current")
        self.assertIn("solve8.threads", self.roots("solution8"))

        self.study.run("solution4")
        self.study.confirm("no-threads", who="Ada")
        self.assertEqual(self.study.run("solution8")["reused"], ["solution8"])
        self.study.template(
            "solve", "python3 -B {code:path} {matrix:path} {threads:value} {solution} {timing}",
            outputs=["solution", "timing"],
        )
        self.assertNotEqual(self.state("solution8"), "current")
        self.assertIn("solve8.threads", self.roots("solution8"))


class NoRepeatedWork(StudyCase):
    """no-repeated-work"""

    def test_only_the_plot_changes(self):
        self.solver()
        self.upper()
        self.study.run()
        self.assertEqual(self.study.run()["ran"], [])
        self.study.template("upper", ["sh", "-c", "tr a-z A-Z < {x:path} | rev > {y}"], outputs=["y"])
        self.assertEqual(self.study.run()["ran"], ["make-plot"])

    def test_an_input_that_turns_out_the_same_during_a_run_is_not_computed_with_again(self):
        s = self.study
        s.template("half", ["sh", "-c", "echo $(({n:value} / 2)) > {o}"], outputs=["o"])
        s.use("half", inputs={"n": 4}, outputs={"o": "half"}, name="halve")
        self.upper("half", "plot")
        s.run()
        s.value("halve.n", 5)  # still gives 2, which only shows during the run
        report = s.run()
        self.assertEqual((report["ran"], report["reused"]), (["halve"], ["plot"]))
        self.assertEqual(s.run("plot", fresh=True)["ran"], ["make-plot"])

    def test_equal_work_under_another_name_is_reused(self):
        s = self.study
        s.template("double", ["sh", "-c", "echo $(({n:value} * 2)) > {o}"], outputs=["o"])
        s.use("double", inputs={"n": 6}, outputs={"o": "first"}, name="op1")
        s.use("double", inputs={"n": 6}, outputs={"o": "second"}, name="op2")
        self.assertEqual(s.run("first")["ran"], ["op1"])
        report = s.run("second")
        self.assertEqual((report["ran"], report["reused"]), ([], ["second"]))
        self.assertEqual(s.read("second"), b"12\n")


class RunAnywhere(SlurmCase):
    """run-anywhere and supported-environments. Slurm itself is a stand-in here."""

    def test_the_same_study_here_and_on_slurm(self):
        s = self.study
        s.template(
            "step", ["sh", "-c", "cat {src:path} > {out}; echo {tag:value} >> {out}"],
            outputs=["out"], resources={"cores": 2, "memory": 512, "seconds": 60},
        )
        s.value("seed", "start\n")
        s.use("step", name="local-1", inputs={"src": "seed", "tag": Text("here")}, outputs={"out": "mid"})
        s.use("step", name="slurm-2", inputs={"src": "mid", "tag": Text("cluster")}, outputs={"out": "remote"})
        s.use("step", name="local-3", inputs={"src": "remote", "tag": Text("back")}, outputs={"out": "final"})
        s.use("step", name="same-as-slurm", inputs={"src": "mid", "tag": Text("cluster")}, outputs={"out": "copy"})

        self.assertEqual(s.run("mid", cores=2, memory=1024)["ran"], ["local-1"])
        sent = s.submit("remote")
        self.assertEqual(sent["operations"], ["slurm-2"])
        args = (self.home / "1.args").read_text().splitlines()
        self.assertIn("--cpus-per-task=2", args)
        self.assertIn("--mem-per-cpu=256M", args)
        self.assertEqual(self.finish(sent["batch"])["failed"], {})

        # Local execution consumes the Slurm result and reuses identical work done on Slurm.
        report = s.run("final", "copy", cores=2, memory=1024)
        self.assertEqual((report["ran"], report["reused"]), (["local-3"], ["copy"]))
        self.assertTrue(s.check()["current"])
        self.assertEqual(s.read("final"), b"start\nhere\ncluster\nback\n")
        self.assertEqual(set(s.trace("final")["steps"]), {"mid", "remote", "final"})

    def test_multi_node_step_runs_on_slurm(self):
        s = self.study
        s.template(
            "mpi", ["sh", "-c", "echo multi > {o}"],
            outputs=["o"], resources={"nodes": 2, "ranks": 2, "cores": 1, "memory": 512},
        )
        s.use("mpi", name="distributed", outputs={"o": "out"})
        sent = s.submit("out")
        sbatch_args = (self.home / "1.args").read_text().splitlines()
        self.assertIn("--nodes=2", sbatch_args)
        report = self.finish(sent["batch"])
        self.assertTrue(report["succeeded"])
        srun_args = (self.home / "srun.args").read_text().splitlines()
        self.assertIn("--nodes=2", srun_args)
        self.assertIn("--ntasks=4", srun_args)
        self.assertIn("--ntasks-per-node=2", srun_args)
        self.assertEqual(s.read("out"), b"multi\n")


class NoSilentFailure(SlurmCase):
    """no-silent-failure"""

    def test_a_failure_is_reported_with_what_it_blocked_and_stays_readable(self):
        self.commands("echo {n:value} > {o}; echo oh no >&2; test {n:value} = 0", 2)
        self.upper("o1", "plot")
        batch = self.study.submit()["batch"]
        report = self.finish(batch)
        self.assertEqual(report["ran"], ["w0"])
        self.assertEqual(list(report["failed"]), ["w1"])
        self.assertIn("Exit status 1", report["failed"]["w1"]["error"])
        self.assertIn("oh no", report["failed"]["w1"]["log"])
        self.assertEqual(report["blocked"], ["make-plot"])
        self.assertFalse(report["succeeded"])
        self.assertEqual(self.study.collect(batch)[batch]["failed"], report["failed"])
        self.assertEqual((self.state("o1"), self.state("plot")), ("failed", "blocked"))

    def test_one_answer_covers_work_added_later_and_unfinished_work(self):
        self.commands("if test {n:value} = 1; then echo bad >&2; exit 2; fi; echo {n:value} > {o}", 3)
        s = self.study

        # Initial batch succeeds, added work fails -> pool did not succeed, even on archive read.
        pool = s.submit("o0", idle_seconds=30)["pool"]
        self.wait_for(lambda: s.collect(pool)[pool]["ran"])
        added = s.add(pool, "o1")["batch"]
        s.close_pool(pool)
        report = self.finish(pool)
        self.assertEqual((report["ran"], report["failed"]), (["w0"], {}))
        self.assertIn("bad", report["additions"][added]["failed"]["w1"]["log"])
        self.assertFalse(report["succeeded"])
        self.assertFalse(s.collect(pool)[pool]["succeeded"])

        # Initial and added work both succeed -> succeeded is True.
        ok_pool = s.submit("o0", fresh=True, idle_seconds=30)["pool"]
        self.wait_for(lambda: s.collect(ok_pool)[ok_pool]["ran"])
        s.add(ok_pool, "o2")
        s.close_pool(ok_pool)
        ok_report = self.finish(ok_pool)
        self.assertTrue(ok_report["succeeded"])
        self.assertTrue(s.collect(ok_pool)[ok_pool]["succeeded"])

        # Cancelled work reports what did not run and succeeded is False.
        self.study.template("slow", ["sh", "-c", "sleep 30; echo ok > {o}"], outputs=["o"])
        self.study.use("slow", outputs={"o": "late"}, name="slow0")
        cancelled = s.submit("late")["pool"]
        self.wait_for(lambda: s.status()["operations"].get(cancelled, {}).get("slow0") == "running")
        s.cancel(cancelled)
        stop_report = self.finish(cancelled)
        self.assertEqual(stop_report["unfinished"], ["slow0"])
        self.assertFalse(stop_report["succeeded"])


class DoubtsAreShown(SlurmCase):
    """doubts-are-shown"""

    def test_a_reused_gpu_result_from_another_partition(self):
        self.commands("echo {n:value} > {o}", 2, gpus=1)
        s = self.study
        with mock.patch.dict(os.environ, SLURM_JOB_PARTITION="gpu-a"):
            self.finish(s.submit("o0", partition="gpu-a")["batch"])
        self.finish(s.submit("o1")["batch"])  # on the default partition, which nobody recorded
        for name, where in (("o0", "gpu-a"), ("o1", "unknown")):
            warning, = s.submit(name, partition="gpu-b")["warnings"]
            self.assertIn(name, warning)
            self.assertIn(where, warning)
        self.assertNotIn("warnings", s.submit("o0", partition="gpu-a"))
        self.upper("o0", "plot")  # only its input was measured elsewhere
        self.assertNotIn("warnings", s.submit("plot", partition="gpu-b"))

    def test_progress_seen_from_another_host(self):
        self.commands("echo ok > {o}", 1)
        launcher = self.start("run", "w0", "--idle-seconds", "55")
        s = self.study
        self.wait_for(lambda: any(ops.get("w0") == "finished" for ops in s.status()["operations"].values()))
        pool, = s.status()["pools"]
        self.assertNotIn("may lag", str(s.status().get("warnings")))
        other_host = f"{engine.platform.node()}-other"
        with mock.patch.object(engine.platform, "node", return_value=other_host):
            self.assertRegex(str(s.status()["warnings"]), f"{pool} may lag")
        s.close_pool(pool)
        _, stderr = launcher.communicate(timeout=10)
        self.assertEqual(launcher.returncode, 0, stderr)

    def test_a_job_whose_end_is_unknown(self):
        self.commands("echo {n:value} > {o}", 2)
        self.script("sbatch", "echo 11")
        self.script("squeue", "")
        s = self.study
        pool = s.submit("o0")["pool"]
        self.assertRegex(str(s.collect(pool)[pool]["warnings"]), f"unknown.*{pool}")
        self.assertNotIn("warnings", s.run("o1"))
        self.script("squeue", "exit 1")
        report = s.collect(pool, confirm_ended=True)[pool]
        self.assertIn("could not be checked", str(report["warnings"]))


class BuildOnUnfinishedWork(SlurmCase):
    """build-on-unfinished-work"""

    def setUp(self):
        super().setUp()
        self.gate, self.entered = self.root / "gate", self.root / "entered"
        self.study.value("size", 1)
        self.mesh("echo mesh {n:value} > {o}")
        self.study.use("mesh", name="make-mesh", inputs={"n": "size"}, outputs={"o": "mesh"})
        self.upper("mesh", "solution")
        self.upper("solution", "plot")

    def mesh(self, script):
        """A program that waits for the gate before it does anything."""
        hold = f"touch {self.entered}; while [ ! -e {self.gate} ]; do sleep 0.01; done; "
        self.study.template("mesh", ["sh", "-c", hold + script], outputs=["o"], resources={"seconds": 20})

    def stop(self, pool):
        if pool in self.study.status()["running"]:
            self.study.cancel(pool)
            self.finish(pool)

    def submit(self, *names, **options):
        report = self.study.submit(*names, **options)
        self.addCleanup(self.stop, report["pool"])
        return report

    def test_the_next_steps_start_in_other_submissions_while_the_mesh_is_computed(self):
        s = self.study
        mesh = self.submit("mesh")
        self.wait_for(self.entered.exists)
        solution = self.submit("solution")
        plot = self.start("run", "plot")  # a third pool, on this machine
        self.assertEqual(solution["awaits"], {"make-mesh": mesh["batch"]})
        self.wait_for(lambda: "make-plot" in s.check("plot").get("pending", {}))
        self.assertIn("Waiting for make-mesh", s.show("solution")["pending"]["waiting"])
        self.assertEqual({n: s.show(n)["state"] for n in ("mesh", "solution", "plot")},
                         dict.fromkeys(("mesh", "solution", "plot"), "not run"))
        self.gate.touch()
        stdout, stderr = plot.communicate(timeout=20)
        self.assertEqual(plot.returncode, 0, stderr)
        self.assertEqual(s.read("plot"), b"MESH 1\n")
        for pool in (mesh["pool"], solution["pool"]):
            self.assertTrue(self.finish(pool)["succeeded"])
        self.assertTrue(s.check()["current"])
        self.assertEqual(s.run()["ran"], [])

    def test_a_local_run_is_the_parent_of_a_submission(self):
        run = self.start("run", "mesh")
        self.wait_for(self.entered.exists)
        pool = self.submit("solution")["pool"]
        self.gate.touch()
        self.assertEqual(run.wait(20), 0)
        self.assertEqual(self.finish(pool)["ran"], ["make-solution"])
        self.assertTrue(self.study.check("solution")["current"])

    def test_the_mesh_fails(self):
        s = self.study
        self.mesh(": {n:value}; exit 3")
        first = self.submit("mesh")["pool"]
        second = self.submit("solution", "plot")["pool"]
        self.gate.touch()
        report = self.finish(second)
        self.assertFalse(report["succeeded"])
        self.assertEqual(report["blocked"], ["make-solution", "make-plot"])
        self.assertIn(f"make-mesh failed in batch {first}. Exit status 3", report["awaits"]["make-mesh"]["error"])
        self.assertIn("Exit status 3", self.finish(first)["failed"]["make-mesh"]["error"])
        self.assertEqual({n: s.show(n)["state"] for n in ("mesh", "solution", "plot")},
                         {"mesh": "failed", "solution": "blocked", "plot": "blocked"})
        self.mesh("echo better {n:value} > {o}")
        self.assertEqual(s.run("plot")["ran"], ["make-mesh", "make-solution", "make-plot"])

    def test_the_mesh_is_cancelled(self):
        s = self.study
        first = self.submit("mesh")["pool"]
        self.wait_for(self.entered.exists)
        second = self.submit("solution")["pool"]
        self.assertIn("make-mesh", str(s.cancel(first)["warnings"]))
        report = self.finish(second)
        self.assertEqual(report["blocked"], ["make-solution"])
        self.assertIn(f"Batch {first} was cancelled before make-mesh finished", report["awaits"]["make-mesh"]["error"])
        self.assertEqual(self.finish(first)["unfinished"], ["make-mesh"])
        self.assertFalse(s.check("solution")["current"])

    def test_a_corrected_mesh_reaches_work_that_still_waits(self):
        s = self.study
        self.mesh(": {n:value}; exit 3")
        first = self.submit("mesh")["pool"]
        # The job of the solution stays in the queue until the test starts it.
        for name in ("sbatch", "squeue"):
            (self.home / name).rename(self.home / f"{name}.real")
        self.script("sbatch", f"for script in \"$@\"; do :; done; cp $script {self.home}/held; echo 99")
        self.script("squeue", f"{self.home}/squeue.real; [ -e {self.home}/begun ] || echo 99 PENDING")
        waiting = s.submit("solution")["pool"]
        (self.home / "sbatch.real").rename(self.home / "sbatch")
        self.gate.touch()
        self.assertIn("make-mesh", self.finish(first)["failed"])
        self.assertIn("make-mesh failed", s.status()["pools"][waiting]["waiting"]["make-solution"])

        self.mesh("echo better {n:value} > {o}")
        again = self.submit("solution")
        self.assertEqual((again["operations"], again["elsewhere"]), (["make-mesh"], {"make-solution": waiting}))
        self.assertTrue(self.finish(again["pool"])["succeeded"])
        (self.home / "begun").touch()
        subprocess.run(["sh", self.home / "held"], check=True, timeout=20)
        self.assertEqual(self.finish(waiting)["ran"], ["make-solution"])
        self.assertEqual(s.read("solution"), b"BETTER 1\n")
        self.assertTrue(s.check("solution")["current"])

    def test_the_mesh_is_declared_again_while_the_solution_waits(self):
        s = self.study
        first = self.submit("mesh")["pool"]
        self.wait_for(self.entered.exists)
        pool = self.submit("solution")["pool"]
        s.value("size", 2)
        self.gate.touch()
        self.assertEqual(self.finish(pool)["ran"], ["make-solution"])
        self.finish(first)
        self.assertFalse(s.check("solution")["current"])
        self.assertIn("mesh", str(s.check("solution")["problems"]["solution"]["reasons"]))
        self.assertEqual(s.run("solution")["ran"], ["make-mesh", "make-solution"])
        self.assertEqual(s.read("solution"), b"MESH 2\n")

    def test_the_run_of_the_mesh_loses_its_worker(self):
        run = self.start("run", "mesh")
        self.wait_for(self.entered.exists)
        pool = self.submit("solution")["pool"]
        run.kill()
        run.wait(10)
        report = self.finish(pool)
        self.assertEqual(report["blocked"], ["make-solution"])
        self.assertIn("ended before make-mesh finished", report["awaits"]["make-mesh"]["error"])
        self.gate.touch()
        with self.assertRaisesRegex(Error, "ended early"):
            self.study.run("solution")
        self.assertEqual(self.study.run("solution")["ran"], ["make-mesh", "make-solution"])


class TaggedData(StudyCase):
    """tagged-data"""

    def attempts(self):
        """Four solutions of one mesh. The third fails, and a plot shows the second."""
        s = self.study
        self.write("mesh.txt", "coarse")
        s.file("mesh", "mesh.txt")
        s.template("solve", ["sh", "-c", "cat {mesh:path} > {o}; printf {n:value} >> {o}; test {n:value} != 3"], outputs=["o"])
        for n in range(1, 5):
            s.use("solve", name=f"solve{n}", inputs={"mesh": "mesh", "n": n}, outputs={"o": f"sol{n}"})
        self.upper("sol2", "plot")
        s.run()

    def names(self, select=None, **options):
        return [row["name"] for row in self.study.listing(select=select, **options)["data"]]

    def test_tagging_changes_no_result_freshness_or_reuse(self):
        self.attempts()
        s = self.study
        before = s.check(), s.trace("plot"), s.plan(), s.show("sol2")
        s.tag("final", "plot", "solve2", about="In the paper")
        self.assertEqual((s.check(), s.trace("plot"), s.plan()), before[:3])
        shown = s.show("sol2")
        self.assertEqual(shown.pop("tags"), ["final"])
        self.assertEqual(shown, before[3])
        self.assertEqual(s.run("plot")["ran"], [])
        s.clone("solve2", "again")
        self.assertEqual(s.run("again")["reused"], ["again.o"])
        self.assertNotIn("tags", s.show("again.o"))

    def test_one_condition_means_the_same_in_queries_views_and_actions(self):
        self.attempts()
        s = self.study
        s.claim("fine-mesh", "The mesh is fine enough")
        s.tag("final", "sol1", "plot", "fine-mesh", "mesh")
        s.tag("pilot", "sol4")
        self.write("mesh.txt", "fine")
        stale = "(final or pilot) and not (current or assumed)"
        found = ["sol1", "sol4", "plot"]
        self.assertEqual(self.names(stale), found)
        self.assertEqual(list(s.check(select=stale)["problems"]), found)
        self.assertEqual([r["out.o"] for r in s.table("solve", select=stale)["rows"]], ["coarse1", "coarse4"])
        self.assertEqual([n["id"] for n in view.model(s, select=stale)["nodes"] if n["type"] == "data"], found)
        self.assertEqual([r["data"] for r in s.trace(select=stale)["results"]], found)
        self.assertEqual(s.plan(select=stale)["run"], ["solve1", "solve2", "solve4", "make-plot"])
        self.assertEqual(s.save("old", select=stale)["not_current"], found)
        self.assertCountEqual(s.run(select=stale)["ran"], ["solve1", "solve2", "solve4", "make-plot"])
        self.assertEqual(self.names(stale), [])
        # A condition that matches nothing is not the same as no condition.
        self.write("mesh.txt", "finer")
        self.assertEqual(s.run(select="pilot and failed")["ran"], [])
        self.assertEqual(s.drop(select="pilot and current")["dropped"], [])
        self.assertEqual(s.drop(select="pilot")["dropped"], ["sol4"])

    def test_hidden_data_leaves_views_but_never_silently(self):
        self.attempts()
        s = self.study
        verdict = s.check()
        s.tag("dead-end", "solve1", "solve3", hide=True)
        self.assertEqual(self.names("name:sol?"), ["sol2", "sol4"])
        note = {"left_out": 2, "tags": {"dead-end": 2}, "states": {"current": 1, "failed": 1}}
        views = (s.listing(select="name:sol?"), s.table("solve"), s.check(), s.status()["check"], s.save("out", check=True),
                 view.model(s, select="name:sol?"), s.plan())
        for report, left_out in zip(views, (2, 2, 4, 4, 1, 2, 2)):
            self.assertEqual(report["hidden"]["left_out"], left_out)
        self.assertEqual(s.listing(select="name:sol?")["hidden"], note)
        # Hiding a failure does not make the study look any healthier.
        self.assertEqual((s.check()["current"], s.check()["counts"]), (False, verdict["counts"]))
        self.assertEqual(s.check(include_hidden=True), verdict)
        for asked in ({"select": "name:sol? and dead-end"}, {"select": "hidden and name:sol?"}):
            self.assertEqual(self.names(**asked), ["sol1", "sol3"])
            self.assertNotIn("hidden", s.listing(**asked))
        self.assertEqual(self.names("name:sol?", include_hidden=True), ["sol1", "sol2", "sol3", "sol4"])

    def test_hiding_cannot_conceal_a_problem_that_something_visible_rests_on(self):
        self.attempts()
        s = self.study
        s.tag("old", "sol1", "sol2", hide=True)
        self.assertNotIn("sol2", self.names())
        self.write("mesh.txt", "fine")
        check = s.check()
        self.assertIn("sol2", check["problems"])
        self.assertNotIn("sol1", check["problems"])
        self.assertEqual(check["hidden"]["included"], {"sol2": {"tags": ["old"], "state": "out of date"}})
        self.assertIn("sol2", self.names("out-of-date"))

    def test_an_action_says_which_hidden_data_it_skipped_or_touched(self):
        self.attempts()
        s = self.study
        s.tag("old", "sol1", "sol2", hide=True)
        self.write("mesh.txt", "fine")
        report = s.run()  # the plot needs sol2, nothing needs sol1
        self.assertNotIn("solve1", report["ran"])
        self.assertIn("solve2", report["ran"])
        self.assertEqual(report["hidden"]["included"], {"sol2": {"tags": ["old"], "state": "current"}})
        self.assertEqual(report["hidden"]["states"], {"out of date": 1})
        self.assertFalse(report["current"])
        self.write("mesh.txt", "finer")
        # A view shows it because of the plot. That is no permission to delete it.
        for delete in (s.drop, s.remove):
            for condition in ("name:sol2 and out-of-date", "name:sol2 and not (old and current)"):
                report = delete(select=condition)
                self.assertEqual((report["selected"], list(report["hidden"]["needed"])), (0, ["sol2"]))
        with self.assertRaisesRegex(Error, r"sol2 \(old\).*Nothing was"):
            s.remove("mesh", cascade=True)
        self.assertEqual(s.read("sol2"), b"fine2")
        self.assertEqual(list(s.drop(select="name:sol2 and old")["hidden"]["included"]), ["sol2"])


class ProofsShowTheirBasis(StudyCase):
    """proofs-show-their-basis"""

    @unittest.skipUnless(HAVE_LEAN, "needs Lean, see praxic/guide.md")
    def test_proof_discovers_results_lemmas_and_axioms_without_listing_them(self):
        s = self.study
        s.template("calc", ["sh", "-c", "printf %s {n:value} > {o}"], outputs=["o"])
        s.use("calc", inputs={"n": 1}, outputs={"o": "used_res"}, name="make-used")
        s.use("calc", inputs={"n": 99}, outputs={"o": "unused_res"}, name="make-unused")
        s.run()
        s.lean_export("proof", {"used_res": "used_res", "unused_res": "unused_res"})
        self.write("proof/Main.lean", (
            "import Praxic\nopen Praxic\n"
            "axiom extra_assumption : 0 < used_res\n"
            "axiom unused_assumption : 0 < unused_res\n"
            "theorem helper : used_res < 10 := by have := used_res_eq; grind\n"
            "theorem main_thm : 0 < used_res ∧ used_res < 10 := ⟨extra_assumption, helper⟩\n"
        ))
        report = s.lean_check("proof")
        self.assertEqual(set(report["proved"]["helper"]["uses"]), {"used_res"})
        self.assertEqual(set(report["proved"]["main_thm"]["uses"]), {"extra_assumption", "helper"})
        roots = self.roots("main_thm")
        self.assertIn("make-used.n", roots)
        self.assertIn("extra_assumption", roots)
        self.assertNotIn("make-unused.n", roots)
        self.assertNotIn("unused_assumption", roots)

        s.value("make-unused.n", 100)
        s.run("unused_res")
        self.assertEqual(self.state("main_thm"), "current")
        s.value("make-used.n", 2)
        self.assertNotEqual(self.state("main_thm"), "current")

    @unittest.skipUnless(HAVE_LEAN, "needs Lean, see praxic/guide.md")
    def test_the_rod_proof(self):
        rod = _load_rod()
        with rod.prepare(self.root) as s:
            report = rod.compute(s)
            self.assertIn("solution-160-t8", report["reused"])
            self.assertTrue(report["current"])
            self.assertEqual(rod.compute(s)["ran"], [])
            rod.conclude(s)
            roots = {a["name"] for a in s.trace("safe")["assumptions"]}
            self.assertLessEqual({"model-holds", "limit", "mesh-error.reasoning"}, roots)
            self.assertEqual(s.show("safe")["state"], "current")


class PartsStandAlone(StudyCase):
    """parts-stand-alone"""

    def setUp(self):
        super().setUp()
        self.solver(threads=(4, 8, 16))
        self.write("unrelated.txt", "nothing to do with it")
        self.study.file("unrelated.txt")
        self.upper()
        self.study.run("solution4")
        self.study.judge("no-threads", "Threads do not matter", evidence=["solution4"], who="Ada",
                         reasoning="I compared runs")
        self.study.ignore("threads", template="solve", outputs=["solution"], because="no-threads",
                          given={"code": "solver.py"})
        self.study.run()
        self.study.judge("shouted", "The plot is upper case", evidence=["plot"], who="Ada", reasoning="I looked")

    def take(self, *names, to="part"):
        """Take a part out, and put the original where nothing can find it."""
        away = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        report = self.study.extract(away / to, list(names))
        part = praxic.open_study(report["folder"])
        self.addCleanup(part.close)
        return part, report

    def test_a_reviewer_checks_one_conclusion_without_the_original_study(self):
        s, names = self.study, ("shouted", "plot", "solution8", "timing8", "no-threads", "solution4")
        s.withdraw("solver.py", "Not reviewed")
        s.restore("solver.py")
        answers = {n: (s.trace(n), s.show(n)["state"], s.show(n).get("run", {}).get("argv")) for n in names}
        log = (self.root / s.show("solution4")["run"]["log"]).read_bytes()
        part, report = self.take("shouted")
        s.close()
        self.root.rename(gone := self.root.with_name(self.root.name + "-gone"))
        self.addCleanup(gone.rename, self.root)

        self.assertEqual((report["not_current"], report["missing_sources"], report["deleted"], report["missing_logs"]),
                         ({}, {}, [], []))
        self.assertTrue(part.verify()["data_complete"])
        self.assertTrue(part.check()["current"])
        self.assertEqual({n: (part.trace(n), part.show(n)["state"], part.show(n).get("run", {}).get("argv"))
                          for n in names}, answers)
        self.assertEqual((part.root / part.show("solution4")["run"]["log"]).read_bytes(), log)
        self.assertFalse({"unrelated.txt", "solution16"} & set(part.names()))
        self.assertFalse((part.root / "unrelated.txt").exists())
        self.assertRegex(str(part.verify()["installed_programs"]), "python3")

        # It can go on from there. Only what changes runs again.
        self.assertEqual(part.run()["ran"], [])
        self.assertCountEqual(part.run("solution8", fresh=True)["ran"], ["solve8"])
        (part.root / "matrix.txt").write_text("B")
        self.assertIn("matrix", str(part.check()["problems"]))
        part.run("solution4")
        part.confirm("no-threads", who="Bob")
        part.run("plot")
        self.assertEqual(part.read("plot"), b"B BY 4")

    def test_a_part_says_what_is_missing(self):
        s = self.study
        s.drop("solution4", "solution8", "solution16")
        shutil.rmtree(self.root / ".praxic" / "history")
        (self.root / "matrix.txt").unlink()
        part, report = self.take("plot")
        for found in (report, part.verify()):
            self.assertFalse(found["data_complete"])
            self.assertTrue(found["deleted"])
            self.assertEqual(found["missing_sources"], {"matrix": "matrix.txt"})
            self.assertIn("plot", found["missing_logs"])
        self.assertEqual(report["not_current"], {"plot": self.state("plot")})
        self.assertEqual(part.check()["problems"].keys(), {n for n in s.check()["problems"] if n in part.names()})

    def test_a_newer_version_of_a_part_reaches_a_study_that_has_the_older_one(self):
        self.study.value("solve8.threads", 9)  # the plot stays current only because of the claim
        first, _ = self.take("shouted", to="first")
        mine = praxic.open_study(self.enterContext(tempfile.TemporaryDirectory()), create=True)
        self.addCleanup(mine.close)
        mine.import_study(first.root, "review")
        self.assertTrue(mine.check("review/shouted")["current"])
        mine.judge("fine", "I agree", evidence=["review/shouted"], who="Bob", reasoning="I checked it")
        self.study.withdraw("no-threads", "Two runs differ")
        second, _ = self.take("shouted", to="second")
        mine.import_study(second.root, "review")
        self.assertEqual(mine.show("review/no-threads")["state"], "withdrawn")
        self.assertNotIn(mine.show("fine")["state"], ("current", "assumed"))
        self.assertEqual(mine.show("review/plot")["state"], self.state("plot"))


class ImportAgain(StudyCase):
    """import-again"""

    def test_combine_edits_then_take_their_version(self):
        mine = self.study
        mine.value("resolution", 100)
        with praxic.open_study(self.enterContext(tempfile.TemporaryDirectory()), create=True) as theirs:
            theirs.value("resolution", 10)
            theirs.value("tolerance", 0.1)
            mine.import_study(theirs.root, "base")
            mine.value("base/resolution", 20)
            mine.value("base/trial", 1)
            theirs.value("tolerance", 0.05)
            report = mine.import_study(theirs.root, "base")
            self.assertIn("base/resolution", report["kept_from_here"])
            self.assertEqual(mine.read("base/resolution"), b"20")
            self.assertEqual(mine.read("base/tolerance"), b"0.05")
            self.assertEqual(mine.read("resolution"), b"100")

            theirs.value("resolution", 30)
            theirs.value("tolerance", 0.01)
            with self.assertRaisesRegex(Error, "base/resolution.*changed there and also here"):
                mine.import_study(theirs.root, "base")
            self.assertEqual(mine.read("base/tolerance"), b"0.05")
            self.assertEqual(mine.read("base/resolution"), b"20")
            self.assertEqual(mine.read("resolution"), b"100")

            report = mine.import_study(theirs.root, "base", discard_changes=True)
            self.assertIn("base/trial", report["removed"])
            self.assertEqual(set(mine.names()), {"resolution", *("base/" + n for n in theirs.names())})
            for name in theirs.names():
                self.assertEqual(mine.read("base/" + name), theirs.read(name))
            self.assertEqual(mine.read("resolution"), b"100")


class SafeTogether(StudyCase):
    """safe-together

    The machines are simulated, see tests/machines.py. They have no file locks in common.
    """

    def setUp(self):
        super().setUp()
        patience = mock.patch.object(changes, "COURTESY", 0.1)
        patience.start()
        self.addCleanup(patience.stop)

    def open(self):
        study = praxic.open_study(self.root)
        self.addCleanup(study.close)
        return study

    def test_everything_that_several_machines_save_at_once_is_there(self):
        """And whoever looks meanwhile only sees whole changes."""
        self.study.value("left", 0)
        self.study.value("right", 0)
        writers = [Elsewhere(self, f"m{n}", """
pause()
for i in range(25):
    study.value(f"{me}-{i}", i)
""") for n in range(4)]
        pairs = Elsewhere(self, "pairs", """
pause()
done = 0
while done < 25:
    try:
        with study.edit():
            both = study.read("left")
            assert both == study.read("right")
            study.value("left", int(both) + 1)
            study.value("right", int(both) + 1)
        done += 1
    except praxic.Error as exc:
        assert "Nothing of this change was saved" in str(exc), exc
""")
        reader = Elsewhere(self, "reader", """
pause()
seen = -1
while seen < 25:
    with study.looking():
        left, right = int(study.read("left")), int(study.read("right"))
    assert left == right and left >= seen, (left, right, seen)
    seen = left
""")
        everyone = [*writers, pairs, reader]
        for one in everyone:
            self.assertEqual(one.says(), "ready")
        for one in everyone:
            one.go_on()
        for one in everyone:
            code, _, err = one.end()
            self.assertEqual(code, 0, err)
        for study in (self.study, self.open()):
            self.assertLessEqual({f"m{n}-{i}" for n in range(4) for i in range(25)}, set(study.names()))
            self.assertEqual((study.read("left"), study.read("right")), (b"25", b"25"))

    def test_a_change_that_was_overtaken_is_refused_as_a_whole(self):
        s = self.study
        s.value("x", 1)
        with on("other"):
            other = self.open()
        with self.assertRaisesRegex(Error, "Another machine changed this study.*Nothing"), s.edit():
            s.value("x", int(s.read("x")) + 1)
            s.value("mine", 1)
            with on("other"):
                other.value("x", 10)
        for study in (s, self.open()):
            self.assertEqual(study.read("x"), b"10")
            self.assertNotIn("mine", study.names())
        s.value("mine", 1)
        self.assertIn("mine", self.open().names())

    def test_a_machine_that_slept_in_the_middle_of_a_change_cannot_undo_later_ones(self):
        """The others go on, and even delete the files that it was about to use."""
        self.study.value("x", 0)
        sleeper = Elsewhere(self, "sleeper", """
link = os.link
def slow(source, target, **options):
    if str(target).rpartition("/")[2].isdigit():
        os.link = link
        pause()
    link(source, target, **options)
with study.edit():
    study.value("x", "from the sleeper")
    os.link = slow
""")
        self.assertEqual(sleeper.says(), "ready")
        sleeper.suspend()
        for n in range(1, 101):
            self.study.value("x", n)
        sleeper.wake()
        sleeper.go_on()
        code, _, err = sleeper.end()
        self.assertNotEqual(code, 0)
        self.assertIn("Another machine changed this study", err)
        self.assertEqual((self.study.read("x"), self.open().read("x")), (b"100", b"100"))
        self.study.value("x", 101)
        self.assertEqual(self.open().read("x"), b"101")

    def test_a_lost_machine_does_not_lock_the_study_forever(self):
        s = self.study
        self.upper(s.value("small", "a"), "big")
        lost = Elsewhere(self, "lost", """
with study.batches.lock():
    pause()
    study.value("late", 1)
""")
        self.assertEqual(lost.says(), "ready")
        s.value("other", 1)  # Only pools and stored copies wait.
        with self.assertRaisesRegex(Error, "on lost is updating batches.*Nothing was changed.*take-over") as refused:
            s.run()
        claim = str(refused.exception).split()[-1]
        lost.suspend()  # Nobody can tell this from a lost machine.
        s.take_over(claim)
        self.assertEqual(s.run()["ran"], ["make-big"])
        lost.wake()
        lost.go_on()
        code, _, err = lost.end()
        self.assertNotEqual(code, 0)
        self.assertIn("Someone confirmed that this process had stopped", err)
        self.assertEqual((s.read("big"), s.check()["current"]), (b"A", True))

    def test_two_machines_never_run_the_same_work_at_once(self):
        self.study.template("count", ["sh", "-c", f"echo run >> {self.root}/log; "
                                      f"while [ ! -e {self.root}/go ]; do sleep 0.05; done; echo 1 > {{o}}"],
                            outputs=["o"])
        self.study.use("count", name="once", outputs={"o": "result"})
        both = [Elsewhere(self, name, """
pause()
try:
    study.run("result")
except praxic.Error as exc:
    print(exc)
""", host="same-name") for name in ("one", "two")]
        for one in both:
            self.assertEqual(one.says(), "ready")
        for one in both:
            one.go_on()
        while all(one.process.poll() is None for one in both):
            time.sleep(0.01)
        self.write("go", "")
        ends = [one.end() for one in both]
        self.assertEqual([code for code, _, _ in ends], [0, 0], ends)
        self.assertEqual((self.root / "log").read_text(), "run\n")
        refused = [out for _, out, _ in ends if out.strip()]
        self.assertEqual(len(refused), 1, ends)
        self.assertRegex(refused[0], "local pool .* on same-name, which has the same name|updating batches")
        self.assertEqual(self.study.read("result"), b"1\n")


if __name__ == "__main__":
    unittest.main()

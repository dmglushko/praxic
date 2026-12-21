"""Saved native experiments use the same project graph as local file plans."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import bindings, lineage
from praxic_evidence import client as px
from praxic_evidence.graph import View
from praxic_evidence.pool import slurm
from praxic_evidence.pool.experiments import verify
from praxic_evidence.science import Science
from praxic_evidence.store import Error, Store, digest
from tests.cli import run_cli
from tests.fake_slurm import install

BRANCH = """
from praxic_evidence.pool import Task

def expand(task, outputs):
    assert outputs["data"] == b'{"value":7}'
    yield Task("child", {
        "name": "read",
        "argv": [RUNTIME, "-I", "-B", "child.py"],
        "code": ["child.py"],
        "inputs": {"prior": {"step": task.id, "output": "data"}},
        "outputs": ["reading.json"],
    })
"""
CPU = px.WorkerClass("cpu", 1, 128)


class NativeExperiments(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.home / "source"
        self.source.mkdir()
        self.root = self.home / "project"
        self.project = px.open(self.root, study="trial")
        self.branch = self.source / "expand.py"
        self.branch.write_text(BRANCH.replace("RUNTIME", repr(sys.executable)))
        (self.source / "child.py").write_text(
            "from pathlib import Path\nPath('reading.json').write_bytes(Path('prior').read_bytes())\n"
        )
        self.data = self.source / "input"
        self.data.write_bytes(b'{"value":7}')
        self.file = self.project.capture(self.data, scope="test")
        self.seed = px.Task(
            "input",
            {
                "name": "load",
                "argv": ["/bin/cp", "source", "data"],
                "inputs": {"source": self.file},
                "outputs": ["data"],
            },
            expand=True,
        )

    def save(self, **changes):
        settings = {
            "scope": "test",
            "tasks": [self.seed],
            "cwd": self.source,
            "expand": self.branch,
            "sources": ["child.py"],
            "runtimes": [sys.executable],
            "classes": [CPU],
            "allocation_limit": 1,
            "max_tasks": 2,
            "policy": px.Policy(reuse={"*": {"mode": "content"}}),
        }
        return self.project.pool_plan("Read the instrument", **{**settings, **changes})

    def test_large_decision_is_saved_and_rechecked(self):
        with self.branch.open("a") as source:
            source.write("#" + "x" * (1 << 20))
        plan = self.save()
        self.assertEqual(
            self.project.get(plan.id).preview().pool.expand, digest(self.branch.read_bytes())
        )
        self.assertEqual(
            plan.run("large").file("child", "reading.json").read_bytes(), self.data.read_bytes()
        )

    def test_expansion_without_staging_the_parent_still_depends_on_it(self):
        self.branch.write_text(
            "from praxic_evidence.pool import Task\n"
            "def expand(task, outputs):\n"
            "    if outputs['data']:\n"
            f"        yield Task('extra', {{'name':'extra','argv':[{sys.executable!r},'-V']}})\n"
        )
        run = self.save().run("decide")
        with patch("subprocess.Popen", side_effect=AssertionError):
            preview = self.project.preview_change(
                px.Retraction(self.file, reason="bad units"), snapshot=self.project.snapshot()
            )
        (effect,) = preview.stage_effects
        self.assertEqual(effect.run, run.id)
        self.assertEqual(effect.stages.extra.effect, "downstream")
        self.assertEqual(effect.stages.extra.path, [self.file.id, "input", "extra"])
        self.assertEqual(effect.stages.extra.inputs, [])

    def test_scoped_plan_freezes_dynamic_sources_and_reopens_without_queue(self):
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")):
            plan = self.save()
            self.assertEqual(self.save().id, plan.id)
            self.assertFalse((self.root / "pools").exists())
            decision = digest(self.branch.read_bytes())
            self.branch.write_text("raise AssertionError()")
            self.assertNotEqual(plan.id, self.save().id)
            shutil.rmtree(self.source)
            project = px.open(self.root)
            saved = project.get(plan.id)
            self.assertIsInstance(saved, px.Plan)
            hits = project.find("native", kind="experiment_plan").matches
            self.assertIn(plan.id, {r.id for r in hits})
            info = saved.preview()
            self.assertEqual(info.limits.max_tasks, 2)
            self.assertTrue(info.launchable)
            self.assertEqual(info.pool.expand, decision)
            self.assertEqual(info.stages[0].inputs[0].id, self.file.id)
            self.assertEqual(info.stages[0].resources.cores, 1)
            self.assertEqual(saved.history(), [])
            self.assertEqual(saved.configure().id, plan.id)
            self.assertEqual(
                saved.configure(allocation_limit=2).preview().limits.allocation_limit, 2
            )
            self.assertIn(plan.id, project.impact(decision, by_digest=True).records)
            queue = saved.prepare_pool("cold")
            self.assertEqual(saved.history()[0].runs, [])
            self.assertEqual(queue.submission, saved.open_pool("cold").submission)
            self.assertEqual(queue.manifest["study"], "trial")
            self.assertEqual(
                queue.manifest["tasks"][0]["step"]["inputs"]["source"], self.file.artifact.id
            )
        cold = saved.run("cold")
        self.assertEqual(cold.id, saved.run("cold").id)
        self.assertTrue(cold.report().nodes.child.fresh)
        self.assertEqual(cold.report().experiment, plan.id)
        warm = saved.run("warm")
        self.assertTrue(warm.report().nodes.child.cached)
        self.assertEqual(warm.report().nodes.child.origin, "input")
        shutil.rmtree(self.root / "pools")
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")):
            output = warm.file("child", "reading.json")
            self.assertEqual(output.scope, "test")
            self.assertEqual(output.read_bytes(), b'{"value":7}')
            self.assertEqual(output.provenance().workflow.plan, plan.id)
            graph = Science(self.root)
            experiment = graph.open_experiment(plan.id)
            reading = experiment.result(
                warm.id, node="child", output="reading.json", metric="value"
            )
            self.assertEqual(graph[reading]["value"], 7)
            self.assertIn(plan.id, graph.trace(reading)["records"])
            self.assertEqual(len(experiment.history()), 2)
            change = px.Retraction(self.file, reason="Invalid calibration")
            preview = project.preview_change(change, snapshot=project.snapshot())
            effects = {e.run: e for e in preview.stage_effects}
            self.assertTrue(effects[None].uncertainty)
            for run in (cold, warm):
                child = effects[run.id].stages.child
                self.assertEqual(child.origin, "input")
                self.assertEqual(child.effect, "downstream")
                self.assertEqual(child.path, [self.file.id, "input", "child"])
                self.assertEqual(child.cached, run == warm)
            project.retract(self.file, reason="Invalid calibration")
            self.assertFalse(saved.preview().launchable)
            self.assertFalse(project.status(output).usable)
            self.assertFalse(project.status(reading).usable)
            with self.assertRaises(px.Error):
                saved.run("again")
            self.assertEqual(warm.report().nodes.child.status, "succeeded")

    def test_different_recipe_cannot_claim_a_submission_or_bypass_its_scope(self):
        with self.assertRaisesRegex(px.Error, "scope"):
            self.save(scope="unrelated")
        plan = self.save()
        queue = plan.prepare_pool("first", directory=self.home / "queue")
        fresh = plan.configure(policy=px.Policy())
        with self.assertRaises(px.Error):
            fresh.prepare_pool("first", directory=queue.directory)
        with self.assertRaises(px.Error):
            fresh.open_pool("first")
        store = Science(self.root).store
        sub = store.get(queue.submission)
        with self.assertRaisesRegex(px.Error, "differs from its saved experiment"):
            verify(
                store,
                {**sub, "parents": [fresh.id]},
                {**queue.manifest, "experiment": fresh.id},
            )
        refs = list(lineage.references(View(store), [plan.id]))
        self.assertEqual(
            {"executable", "decision", "source", "artifact"}, {r["role"] for r in refs}
        )
        (store.path / "blobs" / queue.manifest["expand"]).unlink()
        with self.assertRaises(px.Error):
            Science(self.root).open_experiment(plan.id)
        self.assertEqual(self.project.status(plan).status, "unavailable")

    def test_reproduction_on_a_copy_preserves_dynamic_inventory_and_fresh_producers(self):
        plan = self.save()
        run = plan.run("seed")
        pin = self.project.snapshot()
        shutil.rmtree(self.source)
        with patch("praxic_evidence.pool.slurm._launch", side_effect=AssertionError("sbatch")):
            result = self.project.reproduce(run, self.home / "copy", snapshot=pin, name="repeat")
        self.assertEqual(set(result.outputs), {"input", "child"})
        self.assertTrue(result.identical and result.fresh)
        self.assertEqual(result.source_plan, plan.id)
        self.assertEqual((result.executor, result.extent), ("local", "saved_local_run"))
        self.assertEqual(self.project.snapshot(), pin)

    def test_configure_and_launch_use_original_execution_settings(self):
        from praxic_evidence import capture
        from praxic_evidence.engines import payload

        with (
            patch.object(payload, "THREAD_VARIABLES", ("FROZEN_NUM_THREADS",)),
            patch.object(capture, "MAX_STREAM_BYTES", 512),
            patch.object(capture, "GRACE_NS", 500_000_000),
        ):
            plan = self.save()
        # Real workers launch in new interpreters with today's defaults.
        derived = plan.configure(allocation_limit=2)
        self.assertEqual(derived.record.pool.execution, plan.record.pool.execution)
        self.assertEqual(derived.configure().id, derived.id)
        report = derived.run("changed")
        self.assertEqual(report.file("child", "reading.json").read_bytes(), b'{"value":7}')

    def test_configure_changes_cluster_settings_but_not_frozen_materials(self):
        plan = self.save(sharing=str(self.home / "shared"))
        big = px.WorkerClass("big", 2, 256, walltime=600, python=sys.executable, account="lab")
        derived = plan.configure(
            pool={
                "classes": [big],
                "partitions": {"big": "compute"},
                "slurm_memory": "per_cpu",
                "slurm_mpi": "pmix",
                "sharing": None,
                "max_allocations": 5,
                "max_compute_seconds": 600,
                "max_storage_bytes": 10**6,
                "max_tasks": 3,
            },
            allocation_limit=2,
        )
        before, after = plan.record.pool, derived.record.pool
        for key in ("cwd", "files", "programs", "artifacts", "about", "expand"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(derived.record.stages, plan.record.stages)
        self.assertEqual(after.classes["big"].python, sys.executable)
        self.assertEqual((after.partitions, after.slurm_mpi), ({"big": "compute"}, "pmix"))
        self.assertIsNone(after.sharing)
        limits = derived.preview().limits
        self.assertEqual((limits.max_allocations, limits.allocation_limit), (5, 2))
        self.assertEqual(
            (limits.max_compute_seconds, limits.max_storage_bytes, limits.max_tasks),
            (600, 10**6, 3),
        )
        # Settings are part of the plan identity and of each submission's check.
        self.assertEqual(derived.configure().id, derived.id)
        self.assertEqual(derived.configure(pool={"sharing": None, "max_tasks": 3}).id, derived.id)
        queue = derived.prepare_pool("cluster", directory=self.home / "queue")
        self.assertEqual(queue.manifest["partitions"], {"big": "compute"})
        self.assertEqual(derived.open_pool("cluster").submission, queue.submission)
        # Default local execution ignores Slurm settings and still runs the saved bytes.
        local = derived.configure(pool={"max_tasks": 2}).run("local")
        self.assertEqual(local.file("child", "reading.json").read_bytes(), b'{"value":7}')
        self.assertEqual(self.project.get(derived.id).record.pool.max_tasks, 3)

    def test_configure_rejects_invalid_or_material_changes(self):
        plan = self.save()
        tiny = px.WorkerClass("tiny", 1, 32)
        cases = [
            ({"files": {}}, "frozen materials"),
            ({"runtimes": ["/bin/true"]}, "frozen materials"),
            ({"walltime": 5}, "Unknown pool settings"),
            ({"classes": [tiny]}, "fits no worker class"),
            ({"partitions": {"gpu": "short"}}, "partitions"),
            ({"slurm_memory": "auto"}, "memory mode"),
            ({"slurm_mpi": "Bad MPI"}, "slurm_mpi"),
            ({"sharing": "relative"}, "sharing directory"),
            ({"sharing": str(self.root / ".praxic" / "x")}, "sharing directory"),
            ({"max_allocations": 0}, "max_allocations"),
            ({"max_compute_seconds": -1}, "max_compute_seconds"),
            ({"classes": [{"name": "cpu", "cores": 1, "memory": 128, "pyhton": "x"}]}, "class"),
            ({"classes": [px.WorkerClass("cpu", 1, 128, python="python3")]}, "Python path"),
        ]
        for changes, message in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(px.Error, message):
                plan.configure(pool=changes)
        with self.assertRaises(px.Error) as raised:
            plan.configure(jobs=2)
        self.assertEqual(raised.exception.code, "invalid_argument")
        with self.assertRaisesRegex(px.Error, "Two different"):
            plan.configure(allocation_limit=2, pool={"allocation_limit": 3})
        local = self.project.plan(
            "Local",
            scope="test",
            cwd=self.source,
            stages=[px.Stage("other", {"name": "other", "argv": ["/bin/true"]})],
        )
        with self.assertRaisesRegex(px.Error, "Only pools"):
            local.configure(pool={"max_tasks": 2})

    def fake_slurm(self):
        tools = self.home / "bin"
        tools.mkdir()
        install(tools, execute=True)
        self.enterContext(patch.dict(os.environ, {"PATH": f"{tools}:{os.environ['PATH']}"}))
        return tools

    def test_slurm_reproduction_uses_a_shared_queue_and_a_local_copy(self):
        plan = self.save(sharing=str(self.home / "shared"))
        run = plan.run("seed")
        pin = self.project.snapshot()
        shared = sorted((self.home / "shared").rglob("*"))
        tools = self.fake_slurm()
        queue = self.home / "cluster" / "queue"
        result = self.project.reproduce(
            run,
            self.home / "copy",
            snapshot=pin,
            name="cluster",
            slurm={
                "directory": str(queue),
                "poll_seconds": 0.01,
                "pool": {"partitions": {"cpu": "short"}},
            },
        )
        self.assertTrue(result.identical and result.fresh)
        self.assertEqual((result.executor, result.extent), ("slurm", "saved_slurm_run"))
        self.assertEqual(result.queue, str(queue))
        self.assertEqual(set(result.outputs), {"input", "child"})
        calls = (tools / "sbatch.calls").read_text().splitlines()
        self.assertTrue(calls and all("--partition=short" in c for c in calls))
        # Workers saw only the queue. The evidence database stayed in the copy.
        self.assertEqual(list(queue.rglob("records.db")), [])
        self.assertTrue((self.home / "copy" / ".praxic" / "records.db").exists())
        copy = px.open(self.home / "copy")
        fresh = copy.get(result.run).report()
        self.assertEqual(fresh.status, "succeeded")
        derived = copy.get(result.plan).record.pool
        self.assertEqual(derived.partitions, {"cpu": "short"})
        self.assertIsNone(derived.sharing)
        self.assertEqual(copy.get(result.plan).history()[0].directory, str(queue))
        self.assertEqual(self.project.snapshot(), pin)
        self.assertEqual(sorted((self.home / "shared").rglob("*")), shared)

    def test_non_ascii_shared_mount_cannot_host_the_evidence_copy(self):
        shared = self.home / "données de recherche"
        mount = str(shared).replace(" ", r"\040")
        info = (
            "1 0 0:1 / / rw - ext4 root rw\n"
            f"2 1 0:2 / {mount} rw - nfs4 server rw\n"
            f"3 2 0:3 / {mount}/local rw - ext4 disk rw\n"
        )
        with patch.object(Path, "read_bytes", return_value=info.encode()):
            self.assertEqual(bindings._filesystem(shared / "local" / "copy"), "ext4")
            with self.assertRaisesRegex(Error, "local filesystem, not nfs4"):
                bindings._slurm_options(
                    Store(self.root), shared / "copy", {"directory": self.home / "queue"}
                )

    def test_slurm_reproduction_is_explicit_and_checked_before_copying(self):
        plan = self.save()
        run = plan.run("seed")
        pin = self.project.snapshot()
        copy = self.home / "copy"

        def refused(message, **options):
            with self.assertRaisesRegex(px.Error, message) as raised:
                self.project.reproduce(run, copy, snapshot=pin, name="again", **options)
            self.assertFalse(copy.exists())
            return raised.exception

        queue = str(self.home / "queue")
        refused("absolute", slurm={"directory": "queue"})
        refused("apart from the copy", slurm={"directory": str(copy / "queue")})
        refused("slurm as", slurm={"directory": queue, "partition": "short"})
        refused("poll interval", slurm={"directory": queue, "poll_seconds": 0})
        refused("shared computation", slurm={"directory": queue, "pool": {"sharing": queue}})
        refused("frozen materials", slurm={"directory": queue, "pool": {"files": {}}})
        with patch.object(bindings, "_filesystem", return_value="lustre"):
            refused("local filesystem", slurm={"directory": queue})
        with self.assertRaisesRegex(px.Error, "declared environment"):
            bindings.reproduce(
                Science(self.root),
                run.id,
                copy,
                snapshot=pin,
                name="again",
                env={"A": "1"},
                slurm={"directory": queue},
            )
        self.assertFalse(copy.exists())
        local = self.project.plan(
            "Local",
            scope="test",
            cwd=self.source,
            stages=[px.Stage("other", {"name": "other", "argv": ["/bin/true"]})],
        )
        fixed = local.run("fixed")
        with self.assertRaisesRegex(px.Error, "saved worker pool"):
            self.project.reproduce(
                fixed, copy, snapshot=self.project.snapshot(), name="x", slurm={"directory": queue}
            )
        self.assertFalse(copy.exists())

    def test_slurm_reproduction_deadline_leaves_jobs_and_names_the_queue(self):
        run = self.save().run("seed")
        tools = self.fake_slurm()
        queue = self.home / "queue"
        with (
            patch.dict(os.environ, {"HOLD": "1"}),
            patch.object(slurm, "time", wraps=slurm.time) as clock,
        ):
            # The first poll submits and the second sees the pending job.
            clock.monotonic.return_value = 0

            def elapse(seconds):
                clock.monotonic.return_value += seconds

            clock.sleep.side_effect = elapse
            with self.assertRaises(px.Error) as raised:
                self.project.reproduce(
                    run,
                    self.home / "copy",
                    snapshot=self.project.snapshot(),
                    name="held",
                    timeout=1,
                    slurm={"directory": str(queue), "poll_seconds": 0.5},
                )
        error = raised.exception
        self.assertEqual(error.code, "manager_timeout")
        self.assertIn(str(queue), str(error))
        self.assertEqual(error.diagnostics["slurm"]["jobs"][0]["state"], "PENDING")
        self.assertEqual(len((tools / "sbatch.calls").read_text().splitlines()), 1)

    def test_reproduction_does_not_submit_more_jobs_after_its_deadline(self):
        run = self.save().run("seed")
        with (
            patch.object(slurm, "_advance") as advance,
            patch.object(slurm, "time", wraps=slurm.time) as clock,
        ):
            clock.monotonic.return_value = 0

            def slow_poll(*args):
                clock.monotonic.return_value = 0.8
                return "waiting"

            advance.side_effect = slow_poll
            clock.sleep.side_effect = lambda _: setattr(clock.monotonic, "return_value", 1.1)
            with self.assertRaises(px.Error) as raised:
                self.project.reproduce(
                    run,
                    self.home / "copy",
                    snapshot=self.project.snapshot(),
                    name="late",
                    timeout=1,
                    slurm={"directory": str(self.home / "queue"), "poll_seconds": 0.5},
                )
        self.assertEqual(raised.exception.code, "manager_timeout")
        advance.assert_called_once()
        self.assertAlmostEqual(clock.sleep.call_args.args[0], 0.2)

    def test_partial_reports_and_interrupted_launch_can_be_reopened(self):
        plan = self.save()
        with patch("praxic_evidence.pool.local.time") as clock:
            clock.monotonic.side_effect = [0, 3]
            with self.assertRaises(px.Error) as raised:
                plan.run("start", timeout=1)
        self.assertEqual(raised.exception.code, "manager_timeout")
        queue = plan.open_pool("start")
        self.assertEqual(queue.status()["workers"], {})
        self.assertEqual(queue.run_local()["status"], "succeeded")
        snapshot = self.project.publish_pool(queue, partial=True)
        self.assertFalse(snapshot.report().complete)
        self.assertEqual(
            snapshot.file("child", "reading.json").read_bytes(), self.data.read_bytes()
        )
        with self.assertRaisesRegex(px.Error, "complete successful"):
            self.project.reproduce(
                snapshot, self.home / "scratch", snapshot=self.project.snapshot(), name="again"
            )
        final = plan.run("start")
        self.assertTrue(final.launch.resumed and final.launch.recovered)
        self.assertEqual(final.launch.fresh_timings_ns, {})
        self.assertIsNone(final.launch.nodes.child.elapsed_ns)
        self.assertEqual(
            final.report().nodes.child.execution, snapshot.report().nodes.child.execution
        )
        history = plan.history()[0]
        self.assertCountEqual(history.runs, [snapshot.id, final.id])
        self.assertEqual(history.publications, {snapshot.id: "partial", final.id: "succeeded"})
        preview = self.project.preview_change(
            px.Retraction(self.file, reason="bad units"), snapshot=self.project.snapshot()
        )
        effects = {effect.run: effect for effect in preview.stage_effects}
        self.assertTrue(effects[snapshot.id].uncertainty)
        self.assertFalse(effects[final.id].uncertainty)
        self.assertEqual(history.directory, str(queue.directory))

    def test_extra_runtime_drift_blocks_local_launch_but_leaves_the_recipe_readable(self):
        extra = self.home / "possible"
        shutil.copy("/bin/true", extra)
        plan = self.save(runtimes=[sys.executable, str(extra)])
        extra.unlink()
        self.assertEqual(self.project.status(plan).status, "available")
        info = plan.preview()
        self.assertFalse(info.launchable)
        self.assertFalse(info.executables[str(extra)].present)
        with self.assertRaises(px.Error) as raised:
            plan.run("changed")
        self.assertEqual(raised.exception.code, "experiment_drift")
        self.assertEqual(plan.history(), [])

    def test_changing_dynamic_inventory_fails_reproduction(self):
        flag = self.home / "short"
        decision = self.branch.read_text().replace(
            "    yield Task",
            f"    import os\n    if os.path.exists({str(flag)!r}): return\n    yield Task",
        )
        self.branch.write_text(decision)
        run = self.save().run("initial")
        flag.touch()
        with self.assertRaises(px.Error) as raised:
            self.project.reproduce(
                run, self.home / "scratch", snapshot=self.project.snapshot(), name="different"
            )
        self.assertEqual(raised.exception.code, "reproduction_failed")
        self.assertEqual(set(raised.exception.diagnostics["fresh"]), {"input"})

    def cli(self, *args):
        process = run_cli(self.root, "--json", "--study", "trial", *args)
        self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
        return json.loads(process.stdout)["result"]

    def api(self, operation, **args):
        result = self.project.request({"schema": px.SCHEMA, "operation": operation, "args": args})
        self.assertEqual(result.exit_code, 0, result)
        return result.result

    def test_cli_and_json_operations_share_plans_submissions_and_published_runs(self):
        recipe = {
            "classes": [{"name": "one", "cores": 1, "memory": 128}],
            "allocation_limit": 1,
            "tasks": [
                {
                    "id": "copy",
                    "step": {
                        "name": "copy",
                        "argv": ["/bin/cp", "input", "out"],
                        "files": ["input"],
                        "outputs": ["out"],
                    },
                }
            ],
        }
        path = self.source / "pool.json"
        path.write_text(json.dumps(recipe))
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected launch")):
            key = self.cli("pool", "save", path, "--scope", "test", "--text", "Copy")["id"]
            self.assertEqual(
                self.api("pool_plan", **recipe, text="Copy", scope="test", cwd=str(self.source)).id,
                key,
            )
            self.assertIn("max_tasks", self.project.describe("pool_plan").pool_plan.defaults)
            config = self.cli("science", "configure", key, "--allocation-limit", "2")
            self.assertEqual(config["allocation_limit"], 2)
            queue = self.home / "batch"
            saved = self.cli("pool", "prepare-saved", key, queue, "--run-id", "job")
            opened = self.api("open_pool", root=key, name="job")
            self.assertEqual(opened.submission, saved["submission"])
            self.assertEqual(opened.status.status, "incomplete")
            self.assertEqual(
                self.api("prepare_pool", root=key, name="job", directory=str(queue)), opened
            )
        self.cli("pool", "local", queue)
        run = self.api("publish_pool", directory=str(queue))
        self.assertEqual(self.cli("pool", "inspect", run.id)["status"], "succeeded")
        self.assertEqual(self.cli("science", "history", key)[0]["runs"], [run.id])
        again = self.cli("science", "run", key, "--run-id", "job", "--directory", queue)
        self.assertEqual(again["id"], run.id)
        result = self.api("launch", root=key, name="new")
        self.assertEqual(self.api("run_report", run=result.id).nodes["copy"].status, "succeeded")
        self.assertEqual(result.nodes["copy"].original_producer.submission, result.submission)
        self.assertTrue(result.fresh_timings_ns["copy"] > 0)
        resumed = self.api("launch", root=key, name="new")
        self.assertEqual(resumed.submission, result.submission)
        self.assertTrue(resumed.nodes["copy"].recovered)
        self.assertEqual(resumed.fresh_timings_ns, {})

    def test_cli_and_json_configure_pool_settings_and_reproduce_options(self):
        key = self.save().id
        settings = self.home / "settings.json"
        settings.write_text(
            json.dumps(
                {
                    "classes": [{"name": "cpu", "cores": 1, "memory": 128, "account": "lab"}],
                    "slurm_mpi": "pmix",
                }
            )
        )
        flags = ["--partition", "cpu=short", "--max-allocations", "4", "--slurm-memory", "per_cpu"]
        result = self.cli("science", "configure", key, "--settings", settings, *flags)
        pool = result["pool"]
        self.assertEqual((pool["partitions"], pool["max_allocations"]), ({"cpu": "short"}, 4))
        self.assertEqual((pool["slurm_memory"], pool["slurm_mpi"]), ("per_cpu", "pmix"))
        self.assertEqual(pool["classes"]["cpu"]["account"], "lab")
        self.assertNotIn("files", pool)
        record = self.project.get(result["id"]).record.pool
        self.assertEqual(record.files, self.project.get(key).record.pool.files)
        shared = self.home / "shared"
        joined = self.cli("science", "configure", result["id"], "--sharing", shared)
        self.assertEqual(joined["pool"]["sharing"], str(shared))
        left = self.cli("science", "configure", joined["id"], "--no-sharing")
        self.assertEqual(left["id"], result["id"])
        settings.write_text('{"partitions": {}}')
        clash = run_cli(
            self.root, "--json", "science", "configure", key, "--settings", settings, *flags
        )
        self.assertEqual(clash.returncode, 2, clash.stdout)
        derived = self.api("configure", root=key, pool={"max_tasks": 3})
        self.assertEqual(self.project.get(derived.id).record.pool.max_tasks, 3)
        refused = self.project.request(
            {
                "schema": px.SCHEMA,
                "operation": "configure",
                "args": {"root": key, "pool": {"files": {}}},
            }
        )
        self.assertEqual(refused.causes[0].code, "invalid_argument")
        self.assertIsNone(self.project.describe("reproduce").reproduce.defaults.slurm)
        wrong = self.project.request(
            {
                "schema": px.SCHEMA,
                "operation": "reproduce",
                "args": {
                    "run": key,
                    "destination": str(self.home / "copy"),
                    "snapshot": self.project.snapshot(),
                    "name": "x",
                    "slurm": "queue",
                },
            }
        )
        self.assertEqual(wrong.causes[0].code, "invalid_request")

    def test_failed_run_is_in_history_and_names_are_unique_across_engines(self):
        step = {"name": "fail", "argv": ["/bin/false"]}
        plan = self.project.pool_plan(
            "Failure",
            scope="test",
            tasks=[px.Task("fail", step)],
            cwd=self.source,
            classes=[CPU],
            allocation_limit=1,
        )
        with self.assertRaises(px.Error) as raised:
            plan.run("broken")
        self.assertEqual(raised.exception.code, "execution_failed")
        self.assertEqual(
            raised.exception.diagnostics["submissions"][0]["nodes"]["fail"]["status"], "failed"
        )
        (run,) = plan.history()[0].runs
        self.assertEqual(self.project.get(run).report().status, "failed")
        local = self.project.plan(
            "Local",
            scope="test",
            cwd=self.source,
            stages=[px.Stage("other", {"name": "other", "argv": ["/bin/true"]})],
        )
        with self.assertRaises(px.Error):
            local.run("broken")
        local.run("taken")
        with self.assertRaises(px.Error) as raised:
            plan.prepare_pool("taken")
        self.assertEqual(raised.exception.code, "run_conflict")

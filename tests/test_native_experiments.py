"""Saved native experiments use the same project graph as local file plans."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client as px
from praxic_evidence import lineage
from praxic_evidence.graph import View
from praxic_evidence.pool.experiments import verify
from praxic_evidence.science import Science
from praxic_evidence.store import digest
from tests.cli import run_cli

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
        result = self.project.reproduce(run, self.home / "copy", snapshot=pin, name="repeat")
        self.assertEqual(set(result.outputs), {"input", "child"})
        self.assertTrue(result.identical and result.fresh)
        self.assertEqual(result.source_plan, plan.id)
        self.assertEqual(self.project.snapshot(), pin)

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
        self.assertEqual(
            final.report().nodes.child.execution, snapshot.report().nodes.child.execution
        )
        history = plan.history()[0]
        self.assertCountEqual(history.runs, [snapshot.id, final.id])
        self.assertEqual(history.publications, {snapshot.id: "partial", final.id: "succeeded"})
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
        return json.loads(process.stdout)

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
        self.assertEqual(raised.exception.code, "run_failed")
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

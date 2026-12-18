"""A plan, its attempts and its conclusions have distinct stable identities."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch, experiments
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science, readout
from praxic_evidence.store import METADATA, Error, digest, parse


class ExperimentTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.home / "original sources"
        self.work.mkdir()
        (self.work / "increment").write_text("2")
        self.script = self.work / "compute.py"
        self.script.write_text(
            "import json\nfrom pathlib import Path\n"
            "total = int(Path('data/number').read_text()) + int(Path('increment').read_text())\n"
            "Path('out.json').write_text(json.dumps({'case_id':'n', 'total':total}))\n"
        )
        self.graph = Science(self.home / "lab", study="sequences")
        self.scope = {"data": "first batch"}
        source = self.home / "number"
        source.write_text("3")
        self.file_id = self.graph.file_result(source=source, text="Reading", scope=self.scope)
        self.stage = dispatch.Stage(
            "add",
            {
                "name": "add",
                "argv": [sys.executable, "-B", "-I", "-S", "compute.py"],
                "code": ["compute.py"],
                "files": ["increment"],
                "inputs": {"data/number": self.file_id},
                "outputs": ["out.json"],
            },
        )
        self.policy = Policy(reuse={"*": {"mode": "content"}})

    def plan(self, **kw):
        options = {
            "scope": self.scope,
            "cwd": self.work,
            "stages": [self.stage],
            "policy": self.policy,
        }
        return self.graph.plan("Add the offset", **(options | kw))

    def test_branch_default_uses_available_slots_and_respects_explicit_limits(self):
        stages = [dispatch.Stage(f"add{i}", self.stage.step) for i in range(6)]
        masks = Policy(placement={"cpus": [2, 4]})
        with patch("os.sched_getaffinity", return_value=set(range(8))):
            self.assertEqual(self.plan().record["jobs"], 1)
            saved = self.plan(stages=stages)
            self.assertEqual(saved.record["jobs"], 4)
            self.assertEqual(self.plan(stages=stages, policy=masks).record["jobs"], 2)
            self.assertEqual(self.plan(stages=stages, jobs=1).record["jobs"], 1)
            self.assertEqual(self.plan(stages=stages, jobs=6).record["jobs"], 6)
        with patch("os.sched_getaffinity", return_value={2}):
            self.assertEqual(self.plan(stages=stages, policy=masks).record["jobs"], 1)
            self.assertEqual(saved.configure().id, saved.id)
            self.assertEqual(saved.configure(jobs=1).record["jobs"], 1)
        for invalid in (False, 0, -1, 1.5, "2"):
            with self.subTest(jobs=invalid), self.assertRaises(Error):
                self.plan(stages=stages, jobs=invalid)

    @patch("os.sched_getaffinity", return_value={0, 1, 2, 3})
    def test_default_respects_node_pinning_cuda_and_changed_placement(self, _affinity):
        stages = [dispatch.Stage(f"add{i}", self.stage.step) for i in range(4)]
        saved = self.plan(stages=stages)
        self.assertEqual(saved.record["jobs"], 4)
        for masks, expected in (
            ([[0], [0], [0], [0]], 1),
            ([[0], [0], [2], [3]], 1),
            ([[0, 1], [0, 1], [2], [3]], 2),
            ([[0], [1], [2], [3]], 4),
        ):
            nodes = {stage.id: mask for stage, mask in zip(stages, masks, strict=True)}
            policy = Policy(placement={"cpus": [0, 1, 2, 3], "nodes": nodes})
            with self.subTest(masks=masks):
                self.assertEqual(self.plan(stages=stages, policy=policy).record["jobs"], expected)
                self.assertEqual(saved.configure(policy=policy).record["jobs"], expected)
        for restricted in (
            Policy(placement={"cpus": [0]}),
            Policy(placement={"cuda_device": "GPU-00000000-0000-0000-0000-000000000000"}),
            Policy(record=["cuda"]),
        ):
            with self.subTest(policy=restricted):
                narrow = saved.configure(policy=restricted)
                self.assertEqual(narrow.record["jobs"], 1)
                self.assertEqual(narrow.configure(policy=self.policy).record["jobs"], 1)
                self.assertEqual(saved.configure(policy=restricted, jobs=3).record["jobs"], 3)
                self.assertEqual(self.plan(stages=stages, policy=restricted).record["jobs"], 1)
        self.assertEqual(saved.record["jobs"], 4)

    def test_restored_bytes_history_cache_and_selection(self):
        plan = self.plan()
        self.assertEqual(self.plan().id, plan.id)
        self.assertEqual(plan.history(), [])
        source_digest = digest(self.script.read_bytes())
        self.script.write_text("raise Exception('edited')")
        other = self.plan()
        self.assertNotEqual(other.id, plan.id)
        self.work.rename(self.home / "moved")
        self.stage.step["files"].clear()
        self.policy.reuse.clear()
        plan = Science(self.home / "lab").open_experiment(plan.id)
        self.assertEqual(plan.science.study, "sequences")
        self.assertEqual(plan.configure().id, plan.id)
        cold, resume, warm = [plan.run(name) for name in ("cold", "cold", "warm")]
        nodes = [plan.report(key)["nodes"]["add"] for key in (cold, resume, warm)]
        self.assertTrue(nodes[0]["fresh"])
        self.assertTrue(nodes[1]["duplicate"])
        self.assertTrue(nodes[2]["cached"])
        self.assertIsNone(nodes[2]["elapsed_ns"])
        self.assertEqual(len({n["execution"] for n in nodes}), 1)
        self.assertEqual(
            {r["name"]: len(r["runs"]) for r in plan.history()}, {"cold": 2, "warm": 1}
        )
        result = plan.result(warm, node="add", output="out.json", metric="total")
        self.assertEqual(self.graph[result]["value"], 5)
        file = plan.file(warm, node="add", output="out.json", text="Raw output")
        self.assertEqual(parse(self.graph.read_file(file))["total"], 5)
        trace = self.graph.trace(result, files=True)
        for key in [plan.id, self.file_id, warm, nodes[0]["worker"]]:
            self.assertIn(key, trace["records"])
        self.assertIn(result, self.graph.impact(source_digest, by_digest=True)["records"])
        self.assertIn(plan.id, self.graph.impact(source_digest, by_digest=True)["records"])
        with self.assertRaisesRegex(Error, "different experiment"):
            other.file(warm, node="add", output="out.json", text="Misattributed")
        with self.assertRaisesRegex(Error, "different graph"):
            other.run("cold")

    def test_retry_after_failed_manager_is_auditable(self):
        plan = self.plan()
        with patch("subprocess.Popen", side_effect=FileNotFoundError), self.assertRaises(OSError):
            plan.run("failure")
        history = plan.history()[0]
        self.assertEqual(history["runs"], [])
        (key,) = history["failures"]
        self.assertEqual(self.graph[key]["submission"], history["submission"])
        run = plan.run("failure")
        self.assertEqual(plan.history(), [{**history, "runs": [run]}])
        self.assertTrue(plan.report(run)["nodes"]["add"]["fresh"])

    def test_handoff_reserves_run_names_without_launch_directories(self):
        plan = self.plan()
        original = plan.run("first")
        for action in ("retrieve", "run"):
            project = self.home / action
            for name in ("blobs", "records"):
                shutil.copytree(self.graph.store.path / name, project / ".praxic" / name)
            graph = Science(project)
            moved = graph.open_experiment(plan.id)
            history = moved.history()
            self.assertEqual(history[0]["runs"], [original])
            self.assertEqual(
                sorted(p.name for p in graph.store.path.iterdir()), ["blobs", "records"]
            )
            if action == "retrieve":
                key = moved.result(original, node="add", output="out.json", metric="total")
                self.assertEqual(graph[key]["value"], 5)
                file = moved.file(original, node="add", output="out.json", text="Reopened")
                self.assertEqual(parse(graph.read_file(file))["total"], 5)
                continue
            with (
                patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")),
                self.assertRaisesRegex(Error, "location") as caught,
            ):
                moved.run("first")
            self.assertEqual(caught.exception.code, "run_conflict")
            self.assertEqual(moved.history(), history)
            self.assertFalse((project / "dispatch").exists())
            other = moved.run("second")
            self.assertNotEqual(other, original)
            self.assertEqual({row["name"] for row in moved.history()}, {"first", "second"})
        self.assertEqual(plan.history(), history)

    def test_missing_local_marker_restores_the_original_submission(self):
        plan = self.plan()
        original = plan.run("first")
        shutil.rmtree(self.graph.store.root / "dispatch")
        same = plan.run("first")
        a = plan.report(original)["nodes"]["add"]
        b = plan.report(same)["nodes"]["add"]
        self.assertTrue(b["duplicate"])
        self.assertEqual(a["execution"], b["execution"])
        self.assertEqual(len(plan.history()), 1)

    def test_find_and_execute_a_saved_plan_from_another_process(self):
        plan = self.plan()
        g = self.graph
        note = g.note("Retain raw output", about=[plan.id])

        def invoke(*args):
            command = [
                sys.executable,
                "-B",
                "-m",
                "praxic_evidence",
                "--root",
                str(g.store.root),
                "--json",
                "science",
                *args,
            ]
            return parse(subprocess.check_output(command))

        catalog = invoke("catalog")
        entries = {item["id"]: item for item in catalog["objects"]}
        self.assertTrue(entries[plan.id]["saved_plan"])
        self.assertEqual(entries[note]["role"], "Note")
        self.assertEqual(entries[self.file_id]["role"], "Result")
        self.assertEqual(invoke("history", plan.id), [])
        self.assertEqual(g.catalog(snapshot=catalog["snapshot"]), catalog)
        run = invoke("run", plan.id, "--run-id", "two")
        self.assertEqual(run, plan.report(run["id"]))
        self.assertEqual(invoke("history", plan.id), plan.history())
        with self.assertRaises(Error):
            g.catalog(snapshot=catalog["snapshot"])
        multi = self.plan(
            stages=[dispatch.Stage(f"x{i}", self.stage.step) for i in range(4)], jobs=4
        )
        cpu = str(min(os.sched_getaffinity(0)))
        narrow = invoke("configure", multi.id, "--cpus", cpu)
        self.assertEqual(narrow["jobs"], 1)
        self.assertEqual(g.open_experiment(narrow["id"]).record["jobs"], 1)
        explicit = invoke("configure", multi.id, "--cpus", cpu, "--jobs", "2")
        self.assertEqual(explicit["jobs"], 2)
        self.assertEqual(g.open_experiment(explicit["id"]).record["jobs"], 2)

    def test_alternate_policy_reuses_definition_without_reading_workdir(self):
        plan = self.plan()
        self.script.unlink()
        fresh = plan.configure(jobs=2, policy=Policy())
        self.assertNotEqual(fresh.id, plan.id)
        self.assertEqual(fresh.record["materials"], plan.record["materials"])
        for name in ("one", "two"):
            self.assertTrue(fresh.report(fresh.run(name))["nodes"]["add"]["fresh"])
        with self.assertRaises(Error):
            plan.configure(jobs=0)

    def test_enabled_managers_use_the_saved_materials(self):
        plan = self.plan()
        for engine in dispatch.ENGINES:
            with self.subTest(engine=engine):
                selected = plan.configure(engine=engine)
                self.assertEqual(selected.id, self.plan(engine=engine).id)
                self.assertEqual(selected.configure().id, selected.id)
                self.assertEqual(selected.record["materials"], plan.record["materials"])
                self.assertEqual(selected.configure(engine=dispatch.DEFAULT_ENGINE).id, plan.id)
        with self.assertRaises(Error):
            plan.configure(engine="unknown")

    def test_historical_plans_require_an_explicit_branch_copy(self):
        plan = self.plan()
        fields = {k: v for k, v in plan.record.items() if k not in METADATA}
        store = self.graph.store
        self.work.rename(self.home / "moved")
        for engine in set(dispatch.RECORDED_ENGINES).difference(dispatch.ENGINES):
            record = store.add(
                "experiment_plan",
                "sequences",
                {**fields, "engine": engine},
                parents=plan.record["parents"],
            )
            before = store.ids()
            with self.subTest(engine=engine), patch("subprocess.Popen") as launch:
                old = self.graph.open_experiment(record["id"])
                self.assertEqual(old.history(), [])
                with self.assertRaises(Error) as caught:
                    old.run("old")
                self.assertEqual(caught.exception.code, "archived_engine")
                self.assertFalse((store.path / "experiments").exists())
                self.assertEqual(before, store.ids())
                self.assertEqual(old.configure().id, plan.id)
                self.assertEqual(old.record["engine"], engine)
                launch.assert_not_called()
        selected = old.configure()
        report = selected.report(selected.run("continued"))
        self.assertEqual(report["engine"], dispatch.DEFAULT_ENGINE)
        self.assertTrue(report["nodes"]["add"]["fresh"])
        self.assertEqual(old.history(), [])

    def test_unavailable_input_or_plan_blocks_transitive_support(self):
        g = self.graph
        plan = self.plan()
        run = plan.run("one")
        result = plan.result(run, node="add", output="out.json", metric="total")
        file = plan.file(run, node="add", output="out.json", text="Output")
        self.assertTrue(g.status(result)["usable"])
        self.assertIn(file, g.impact(self.file_id)["records"])
        g.retract(self.file_id, reason="Bad source")
        for key in (plan.id, file, result):
            self.assertEqual(g.status(key)["status"], "unavailable")
        self.assertEqual(parse(g.read_file(file))["total"], 5)
        with self.assertRaises(Error):
            plan.run("two")
        with self.assertRaises(Error):
            self.plan()
        self.assertEqual(len(plan.history()), 1)

    def test_edited_snapshot_and_missing_blob_are_rejected(self):
        plan = self.plan()
        run = plan.run("first")
        source = self.graph.store.path / "experiments" / plan.id / "compute.py"
        source.chmod(0o600)
        source.write_text("print('new')")
        with self.assertRaisesRegex(Error, "Runtime or restored input"):
            plan.run("second")
        self.assertTrue(plan.report(run)["nodes"]["add"]["fresh"])
        key = plan.record["materials"]["add"]["code"][0]["blob"]
        (self.graph.store.path / "blobs" / key).unlink()
        self.assertEqual(self.graph.status(plan.id)["status"], "unavailable")
        with self.assertRaises(Error):
            self.graph.open_experiment(plan.id)
        with self.assertRaises(Error):
            plan.report(run)

    def test_rehashed_plan_with_different_code_cannot_claim_a_run(self):
        plan = self.plan()
        run = plan.run("one")
        report = plan.report(run)
        submission = self.graph[report["submission"]]
        self.script.write_text("raise ValueError('edited')")
        changed = self.plan()
        with self.assertRaisesRegex(Error, "source differs"):
            experiments.verify_submission(
                self.graph.store, {**submission, "parents": [changed.id]}, report["nodes"]
            )
        fields = {k: v for k, v in plan.record.items() if k not in METADATA}
        fields["materials"]["add"]["code"][0]["path"] = "../escape"
        bad = self.graph.store.add(
            "experiment_plan", "sequences", fields, parents=plan.record["parents"]
        )
        self.assertEqual(self.graph.status(bad["id"])["status"], "unavailable")

    def test_malformed_plans_fail_before_a_submission(self):
        for change in (
            {"scope": "unrelated"},
            {"stages": []},
            {"jobs": False},
            {"stages": [self.stage, self.stage]},
        ):
            with self.subTest(change=change), self.assertRaises(Error):
                self.plan(**change)
        with self.assertRaises(Error):
            self.graph.open_experiment(self.file_id)
        self.script.rename(self.home / "other")
        self.script.symlink_to(self.home / "other")
        with self.assertRaisesRegex(Error, "Symlink"):
            self.plan()
        self.assertFalse((self.graph.store.root / "dispatch").exists())

    @unittest.skipUnless(os.getenv("PRAXIC_LEAN_TOOLCHAIN"), "requires Lean")
    def test_withdrawing_a_plan_blocks_the_proof_without_rewriting_history(self):
        toolchain = os.environ["PRAXIC_LEAN_TOOLCHAIN"]
        g, plan = self.graph, self.plan()
        run = plan.run("one")
        reading = plan.result(run, node="add", output="out.json", metric="total")
        target = g.hypothesis("Reported sum", f"{readout(reading)} < 6", scope=self.scope)
        proof = g.prove(target, "by rw [h0]; decide", using=[reading], toolchain=toolchain)
        self.assertEqual(proof["status"], "accepted")
        self.assertTrue(g.status(target)["usable"])
        replacement = plan.configure(jobs=2)
        g.retract(plan.id, reason="Repeat the experiment", replacement=replacement.id)
        self.assertEqual(g.status(plan.id)["status"], "superseded")
        self.assertEqual(g.status(replacement.id)["status"], "available")
        self.assertIn(target, g.impact(plan.id)["records"])
        replay = g.replay(target, toolchain=toolchain)
        self.assertTrue(replay["ok"])
        self.assertFalse(replay["live"]["supported"])
        self.assertEqual(replay["proofs"][0]["outcome"], "confirmed_accepted")

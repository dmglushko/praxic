"""Exercise static plans through fresh CLI processes and observe actual launches."""

import base64
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.store import Store

ROOT = Path(__file__).resolve().parents[1]


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.plan = self.root / "plan.json"
        self.log = self.root / "launches"
        self.source = self.root / "source.txt"
        self.source.write_text("3")
        # A marker outside the private working directories reveals unexpected launches.
        marker = f"""import sys
from pathlib import Path
with open({str(self.log)!r}, 'a') as log:
    print(Path(sys.argv[0]).name, file=log)
"""
        (self.root / "copy.py").write_text(
            marker + "Path('out.txt').write_bytes(Path('source.txt').read_bytes())\n"
        )
        (self.root / "double.py").write_text(
            marker + "print(2 * int(Path('in.txt').read_text()))\n"
        )
        self.copy = {
            "name": "copy",
            "argv": [sys.executable, "copy.py"],
            "code": ["copy.py"],
            "files": ["source.txt"],
            "outputs": ["out.txt"],
            "cache": "use",
        }
        self.double = {
            "name": "double",
            "argv": [sys.executable, "double.py"],
            "code": ["double.py"],
            "inputs": {"in.txt": {"step": "copy", "output": "out.txt"}},
            "cache": "use",
        }
        self.cli("init")

    def cli(self, *args, error=None):
        command = [sys.executable, "-B", "-m", "praxic_evidence", "--root", self.root, "--json"]
        result = subprocess.run(
            [*command, *args], cwd=ROOT, check=False, capture_output=True, timeout=30
        )
        self.assertEqual(result.returncode, 2 if error else 0, result)
        if error:
            self.assertEqual(json.loads(result.stderr)["error"], error)
        else:
            return json.loads(result.stdout)

    def write_plan(self, **limits):
        self.plan.write_text(json.dumps({"steps": [self.copy, self.double], **limits}))

    def execute(self, run_id):
        result = self.cli("flow", "run", self.plan, "--run-id", run_id)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual([step["name"] for step in result["steps"]], ["copy", "double"])
        return result["steps"]

    def inspect_flow(self, *args):
        def snapshot():
            return {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}

        before = snapshot()
        result = self.cli("flow", *args)
        self.assertEqual(snapshot(), before)
        return result["steps"]

    def test_adaptive_handoff_resume_and_replay(self):
        def simulate(run_id):
            command = [
                sys.executable,
                "-B",
                "-m",
                "examples.workflow.adaptive",
                self.root,
                "--run-id",
                run_id,
            ]
            return json.loads(subprocess.check_output(command, cwd=ROOT, timeout=30))

        original = simulate("study")
        levels = original["levels"]
        self.assertEqual([x["excess"] for x in levels], [64, 16, 4, 2])
        self.assertFalse(any(x["cached"] for x in levels))
        claim = original["claim"]
        self.assertEqual(self.cli("use", claim)["status"], "supported")
        traced = self.cli("trace", claim)["records"]
        for level in levels:
            for role in ("measurement", "execution", "artifact"):
                self.assertIn(level[role], traced)
        impact = self.cli("impact", levels[0]["measurement"])
        self.assertIn(claim, [c["id"] for c in impact["claims"]])

        self.assertEqual(simulate("study"), original)
        replay = simulate("replay")
        for first, second in zip(levels, replay["levels"], strict=True):
            self.assertTrue(second["cached"])
            self.assertEqual(first["execution"], second["execution"])
            self.assertNotEqual(first["artifact"], second["artifact"])
        self.assertEqual(len(self.cli("list", "--kind", "attempt")["records"]), 4)
        status = self.cli("--study", "cooling", "flow", "status", "replay")
        self.assertEqual(status["budget"]["launches"], 0)
        self.assertEqual(
            self.cli("list", "--kind", "workflow_run")["records"][0]["study"], "cooling"
        )

    def test_plan_resume_and_content_reuse(self):
        self.write_plan()
        actions = self.inspect_flow("plan", self.plan)
        self.assertEqual([s["action"] for s in actions], ["run", "deferred"])
        first = self.execute("first")
        self.assertFalse((self.root / "out.txt").exists())
        status = self.inspect_flow("status", "first")
        self.assertEqual([s["execution"] for s in status], [s["execution"] for s in first])
        resumed = self.execute("first")
        reused = self.execute("second")
        for original, duplicate, hit in zip(first, resumed, reused, strict=True):
            self.assertFalse(original["cached"])
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["request"], original["request"])
            self.assertTrue(hit["cached"])
            self.assertIsNone(hit["attempt"])
            self.assertEqual(hit["execution"], original["execution"])
            self.assertNotEqual(hit["request"], original["request"])
            self.assertFalse(hit["drift"])
        self.assertEqual(self.log.read_text().splitlines(), ["copy.py", "double.py"])
        zero = self.cli("flow", "status", "second")["budget"]
        self.assertEqual((zero["launches"], zero["elapsed_ns"]), (0, 0))
        self.assertIsNone(reused[0]["elapsed_ns"])

        self.source.write_text("4")
        self.cli("flow", "run", self.plan, "--run-id", "first", error="step_conflict")
        changed = self.execute("third")
        self.assertEqual([s["cached"] for s in changed], [False, False])
        self.assertEqual(self.log.read_text().splitlines(), ["copy.py", "double.py"] * 2)

    def measure(self, step):
        return self.cli(
            "measure",
            "--subject",
            "report",
            "--case",
            "A",
            "--unit",
            "count",
            "--date",
            "2024-01-01",
            "--artifact",
            step["stdout"],
            "--pointer",
            "",
        )

    def test_named_hit_discloses_drift_until_refresh(self):
        self.double["cache_name"] = "report"
        self.write_plan()
        _, original = self.execute("baseline")
        self.source.write_text("4")
        generated, stale = self.execute("changed")
        self.assertFalse(generated["cached"])
        self.assertEqual(stale["execution"], original["execution"])
        self.assertTrue(stale["drift"])
        measurement = self.measure(stale)
        self.assertEqual(measurement["value"], 6)
        claim = self.cli("equals", measurement["id"], "6")
        assessment = self.cli("use", claim["id"])
        self.assertEqual(assessment["status"], "supported")
        self.assertIn(stale["hit"], [entry["hit"] for entry in assessment["cache_drift"]])

        self.double.update(cache="refresh", refresh_reason="Source changed")
        self.write_plan()
        _, fresh = self.execute("refresh")
        self.assertFalse(fresh["cached"])
        self.assertNotEqual(fresh["execution"], original["execution"])
        self.double["cache"] = "read_only"
        del self.double["refresh_reason"]
        self.write_plan()
        _, latest = self.execute("latest")
        self.assertTrue(latest["cached"])
        self.assertEqual(latest["execution"], fresh["execution"])
        self.assertFalse(latest["drift"])
        self.assertEqual(self.measure(latest)["value"], 8)

    def test_read_only_miss_and_launch_limit(self):
        self.copy.update(cache="read_only", cache_name="missing")
        self.write_plan()
        self.cli("flow", "run", self.plan, "--run-id", "cold", error="cache_miss")
        self.assertFalse(self.log.exists())

        self.copy["cache"] = "use"
        self.write_plan(max_steps=1)
        for _ in range(2):
            self.cli("flow", "run", self.plan, "--run-id", "limited", error="budget_exceeded")
        self.assertEqual(self.log.read_text().splitlines(), ["copy.py"])
        preview = self.inspect_flow("plan", self.plan, "--run-id", "limited")
        self.assertEqual(preview[1]["reason"], "budget_exceeded")
        self.assertEqual(self.cli("flow", "status", "limited")["budget"]["launches_left"], 0)

    def test_artifact_read_and_corrupt_resume(self):
        self.write_plan()
        self.execute("base")
        _, cached = self.execute("again")
        artifact_id = cached["stdout"]
        command = [sys.executable, "-B", "-m", "praxic_evidence", "--root", self.root]
        self.assertEqual(
            subprocess.check_output([*command, "read", artifact_id], cwd=ROOT, timeout=10),
            b"6\n",
        )
        self.assertEqual(base64.b64decode(self.cli("read", artifact_id)["base64"]), b"6\n")
        store = Store(self.root)
        path = store.path / "blobs" / store.get(artifact_id)["blob"]
        path.unlink()
        self.cli("read", artifact_id, error="not_found")
        self.cli("flow", "status", "again", error="not_found")
        self.cli("flow", "run", self.plan, "--run-id", "again", error="not_found")
        self.assertEqual(self.log.read_text().splitlines(), ["copy.py", "double.py"])

    def test_failed_log_is_available_only_as_a_diagnostic(self):
        script = "import sys; print(17, file=sys.stderr); sys.exit(1)"
        self.plan.write_text(
            json.dumps({"steps": [{"name": "bad", "argv": [sys.executable, "-c", script]}]})
        )
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "praxic_evidence",
                "--root",
                self.root,
                "--json",
                "flow",
                "run",
                self.plan,
                "--run-id",
                "bad",
            ],
            check=False,
            cwd=ROOT,
            timeout=10,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 1, result)
        log = json.loads(result.stdout)["steps"][0]["stderr"]
        self.cli("read", log, error="unsuccessful_execution")
        diagnostic = self.cli("read", log, "--diagnostic")
        self.assertTrue(diagnostic["diagnostic"])
        self.assertFalse(diagnostic["truncated"])
        self.assertEqual(base64.b64decode(diagnostic["base64"]), b"17\n")
        self.cli(
            "measure",
            "--artifact",
            log,
            "--pointer",
            "",
            "--case",
            "A",
            "--subject",
            "result",
            "--date",
            "2024-01-01",
            "--unit",
            "u",
            error="unsuccessful_execution",
        )

    def test_named_drift_propagates_through_a_second_content_hit(self):
        self.copy.update(cache_name="frozen")
        self.write_plan()
        original, _ = self.execute("original")
        self.source.write_text("9")
        reused, downstream = self.execute("drift")
        self.assertTrue(downstream["cached"])
        self.assertEqual(downstream["drift"], [])
        measurement = self.measure(downstream)
        claim = self.cli("equals", measurement["id"], "6")["id"]
        self.assertEqual([r["hit"] for r in self.cli("use", claim)["cache_drift"]], [reused["hit"]])
        self.assertIn(original["execution"], self.cli("trace", claim)["records"])
        self.assertIn(claim, self.cli("impact", reused["hit"])["records"])
        self.assertIn("inputs", self.cli("brief", claim)["text"])
        # A note about a saved verdict is a valid parent in a complete store.
        saved = self.cli("save", claim)["id"]
        self.cli("note", "Check this verdict again", "--about", saved)
        self.assertEqual(self.execute("after-note")[0]["execution"], original["execution"])

    def test_untracked_script_cannot_silently_key_the_cache(self):
        for token in (str(self.root / "copy.py"), "../copy.py", "--script=/opt/script.py"):
            self.copy["argv"][1] = token
            self.write_plan()
            self.cli("flow", "plan", self.plan, error="invalid_plan")
            self.cli("flow", "run", self.plan, "--run-id", "unsafe", error="invalid_plan")
        self.assertFalse(self.log.exists())

    def test_same_run_rejects_missing_request_before_launch_even_with_cache_off(self):
        self.copy.update(cache="off")
        self.write_plan()
        first, _ = self.execute("once")
        (Store(self.root).path / "records" / (first["request"] + ".json")).unlink()
        self.cli("flow", "run", self.plan, "--run-id", "once", error="corrupt")
        self.assertEqual(self.log.read_text().splitlines(), ["copy.py", "double.py"])

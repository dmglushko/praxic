"""Praxic's serial runner and the version 1 plan it reads."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.engines import parse_plan

REPO = Path(__file__).resolve().parents[1]
WORKER = """
import sys
with open(sys.argv[1], "a", encoding="utf-8") as log:
    print(sys.argv[2], file=log)
sys.exit(int(sys.argv[3]))
"""


class LocalRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.log = self.root / "calls"

    def node(self, name, deps=(), status=0):
        argv = [sys.executable, "-B", "-c", WORKER, str(self.log), name, str(status)]
        return {"id": name, "argv": argv, "deps": list(deps)}

    def run_plan(self, nodes, **env):
        plan = self.root / "plan.json"
        data = {"version": 1, "jobs": 1, "run_dir": str(self.root), "nodes": nodes}
        plan.write_text(json.dumps(data))
        return subprocess.run(
            [sys.executable, "-B", "-S", "-m", "praxic_evidence.engines.local", plan],
            check=False,
            cwd=self.root,
            env={"PYTHONPATH": str(REPO), **env},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def calls(self):
        return self.log.read_text().split() if self.log.exists() else []

    def test_dependency_order_and_retired_slurm_bridge_is_ignored(self):
        nodes = [self.node("c", ["b"]), self.node("b", ["a"]), self.node("a")]
        bridge = {"PRAXIC_SLURM_BRIDGE": "loopback-v1", "SLURM_CONF": "/run/praxic/slurm.conf"}
        result = self.run_plan(nodes, **bridge)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), ["a", "b", "c"])
        report = json.loads((self.root / "engine.json").read_bytes())
        self.assertEqual(report.keys(), {"engine", "version", "nodes"})
        self.assertEqual((report["engine"], report["version"]), ("local", "1"))
        self.assertEqual(report["nodes"].keys(), {"a", "b", "c"})
        for item in report["nodes"].values():
            self.assertEqual(item.keys(), {"elapsed_ns"})
            self.assertGreater(item["elapsed_ns"], 0)
        self.assertFalse((self.root / "slurm").exists())

    def test_invalid_plan_runs_nothing(self):
        result = self.run_plan([self.node("a"), self.node("b", ["missing"])])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown dependency", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.root / "engine.json").exists())

    def test_failure_stops_descendants_without_a_report(self):
        result = self.run_plan([self.node("a", status=3), self.node("b", ["a"])])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls(), ["a"])
        self.assertFalse((self.root / "engine.json").exists())


class PlanTests(unittest.TestCase):
    def test_reject_anything_but_a_version_1_graph(self):
        node = {"id": "a", "argv": ["/bin/true"], "deps": []}
        data = {"version": 1, "jobs": 1, "run_dir": "/tmp/run", "nodes": [node]}
        plan = parse_plan(json.dumps(data).encode())
        self.assertEqual(
            (plan.run_dir, plan.jobs, plan.nodes[0].argv), (Path("/tmp/run"), 1, ("/bin/true",))
        )
        for changes in (
            {"slurm": "fixture"},
            {"version": True},
            {"version": 2},
            {"jobs": 0},
            {"run_dir": "relative"},
            {"nodes": [{**node, "id": "A"}]},
            {"nodes": [{**node, "argv": ["/bin/true", "a\0b"]}]},
            {"nodes": [{**node, "deps": ["a", "a"]}]},
            {"nodes": [{**node, "deps": ["b"]}, {"id": "b", "argv": ["/bin/true"], "deps": ["a"]}]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_plan(json.dumps({**data, **changes}).encode())


if __name__ == "__main__":
    unittest.main()

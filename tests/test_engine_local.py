"""Praxic's local runner and the version 1 plan it reads."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.engines import parse_plan, read_plan

REPO = Path(__file__).resolve().parents[1]
# argv: log, name, status, linger seconds, peers. The worker marks itself active
# and arrived, waits until every peer has arrived, records the most workers it
# saw active at once, lingers, and leaves. A missing peer fails after 20 s.
WORKER = """
import os, sys, time
log, name, status, linger, *peers = sys.argv[1:]
root = os.path.dirname(log)
active, arrived = os.path.join(root, "active"), os.path.join(root, "arrived")
for folder in (active, arrived):
    os.makedirs(folder, exist_ok=True)
open(os.path.join(active, name), "x").close()
open(os.path.join(arrived, name), "x").close()
peak, deadline = 0, time.monotonic() + 20
while True:
    peak = max(peak, len(os.listdir(active)))
    if all(os.path.exists(os.path.join(arrived, p)) for p in peers):
        break
    if time.monotonic() > deadline:
        status = "9"
        break
    time.sleep(0.005)
time.sleep(float(linger))
with open(log, "a", encoding="utf-8") as stream:
    print(name, peak, file=stream)
os.remove(os.path.join(active, name))
sys.exit(int(status))
"""


class LocalRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.log = self.root / "calls"
        self.plan = self.root / "plan.json"

    def node(self, name, deps=(), status=0, peers=(), linger=0):
        argv = [sys.executable, "-B", "-c", WORKER, str(self.log), name, str(status), str(linger)]
        return {"id": name, "argv": [*argv, *peers], "deps": list(deps)}

    def run_plan(self, nodes, jobs=1, **env):
        data = {"version": 1, "jobs": jobs, "run_dir": str(self.root), "nodes": nodes}
        self.plan.write_text(json.dumps(data))
        return subprocess.run(
            [sys.executable, "-B", "-S", "-m", "praxic_evidence.engines.local", self.plan],
            check=False,
            cwd=self.root,
            env={"PYTHONPATH": str(REPO), **env},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self):
        rows = self.log.read_text().splitlines() if self.log.exists() else []
        return [(name, int(peak)) for name, peak in map(str.split, rows)]

    def report(self, jobs, nodes):
        report = json.loads((self.root / "engine.json").read_bytes())
        self.assertEqual(report.keys(), {"engine", "version", "jobs", "nodes"})
        self.assertEqual(
            (report["engine"], report["version"], report["jobs"]), ("local", "2", jobs)
        )
        self.assertEqual(list(report["nodes"]), [n.id for n in read_plan(self.plan).nodes])
        deps = {row["id"]: row["deps"] for row in nodes}
        for name, item in report["nodes"].items():
            self.assertEqual(item.keys(), {"started_monotonic_ns", "elapsed_ns", "parents"})
            for key in ("started_monotonic_ns", "elapsed_ns"):
                self.assertIs(type(item[key]), int)
                self.assertGreater(item[key], 0)
            self.assertEqual(item["parents"], deps[name])
            for parent in deps[name]:
                done = report["nodes"][parent]
                end = done["started_monotonic_ns"] + done["elapsed_ns"]
                self.assertGreaterEqual(item["started_monotonic_ns"], end)
        self.assertEqual([p.name for p in self.root.glob(".engine.*")], [])
        return report

    def test_one_slot_keeps_dependency_order_and_ignores_the_retired_slurm_bridge(self):
        nodes = [
            self.node("d", ["b", "c"]),
            self.node("c", ["a"]),
            self.node("b", ["a"]),
            self.node("a"),
        ]
        bridge = {"PRAXIC_SLURM_BRIDGE": "loopback-v1", "SLURM_CONF": "/run/praxic/slurm.conf"}
        result = self.run_plan(nodes, **bridge)
        self.assertEqual(result.returncode, 0, result.stderr)
        order = [n.id for n in read_plan(self.plan).nodes]
        self.assertEqual(self.calls(), [(name, 1) for name in order])
        self.report(1, nodes)
        self.assertFalse((self.root / "slurm").exists())

    def test_two_slots_run_together_and_never_exceed_the_limit(self):
        # a and b each wait for the other, so they finish only if both run at once.
        nodes = [
            self.node("a", peers=["b"]),
            self.node("b", peers=["a"]),
            *(self.node(name, linger=0.05) for name in ("c", "d", "e", "f")),
            self.node("g", ["a", "b"]),
        ]
        result = self.run_plan(nodes, jobs=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        peaks = dict(self.calls())
        self.assertEqual(peaks.keys(), set("abcdefg"))
        self.assertLessEqual(max(peaks.values()), 2)
        self.report(2, nodes)

    def test_a_child_starts_once_its_parents_finish_while_others_still_run(self):
        # a waits for c, and c needs only b: a level-wide barrier would deadlock.
        nodes = [self.node("a", peers=["c"]), self.node("b"), self.node("c", ["b"])]
        result = self.run_plan(nodes, jobs=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({name for name, _ in self.calls()}, {"a", "b", "c"})
        times = self.report(2, nodes)["nodes"]
        a, c = times["a"], times["c"]
        self.assertLess(a["started_monotonic_ns"], c["started_monotonic_ns"])
        self.assertGreater(a["started_monotonic_ns"] + a["elapsed_ns"], c["started_monotonic_ns"])

    def test_failure_drains_running_nodes_and_starts_nothing_else(self):
        nodes = [
            self.node("f", status=3, peers=["s"]),
            self.node("s", peers=["f"], linger=0.5),
            self.node("after_f", ["f"]),
            self.node("after_s", ["s"]),
        ]
        result = self.run_plan(nodes, jobs=2)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Failed nodes: f (exit 3)", result.stderr)
        self.assertEqual([name for name, _ in self.calls()], ["f", "s"])
        self.assertFalse((self.root / "engine.json").exists())
        self.assertEqual(list(self.root.glob(".engine.*")), [])

    def test_invalid_plan_runs_nothing(self):
        result = self.run_plan([self.node("a"), self.node("b", ["missing"])])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown dependency", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.root / "engine.json").exists())

    def test_launch_error_and_signal_block_consumers(self):
        for argv, message in (
            ([str(self.root / "missing")], "missing"),
            (
                [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"],
                "signal 15",
            ),
        ):
            with self.subTest(argv=argv):
                failed = {**self.node("bad"), "argv": argv}
                result = self.run_plan([failed, self.node("blocked", ["bad"])], jobs=2)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Failed nodes: bad", result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse((self.root / "engine.json").exists())

    def test_report_created_during_execution_is_never_replaced(self):
        writer = {**self.node("writer"), "argv": ["/usr/bin/touch", "engine.json"]}
        result = self.run_plan([writer])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "engine.json").read_bytes(), b"")
        self.assertEqual(list(self.root.glob(".engine.*")), [])

    def test_existing_report_is_kept_and_nothing_runs(self):
        stale = self.root / "engine.json"
        stale.write_text("earlier\n")
        result = self.run_plan([self.node("a")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(stale.read_text(), "earlier\n")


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

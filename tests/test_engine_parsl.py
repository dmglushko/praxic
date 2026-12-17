"""Exercise the Parsl adapter from outside the checkout with real subprocesses."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
PARSL = os.getenv("PRAXIC_PARSL_PYTHON")
requires_parsl = unittest.skipUnless(PARSL, "set PRAXIC_PARSL_PYTHON to the Parsl interpreter")
MODULE = "praxic_evidence.engines.parsl"
TRICKY = ["", "two words", "a\nb", "'\"\\", "λ", "*", "$HOME", "$(touch unexpected)", "--"]

WORKER = """
import json
import os
import sys
import time
from pathlib import Path

directory = Path(os.environ["TEST_WORK"])
name, *args = sys.argv[1:]

def record(phase):
    with (directory / "events").open("a") as out:
        print(json.dumps([name, phase, args]), file=out)

record("start")
if name == "bad":
    sys.exit(17)
if name in ("left", "right"):
    # Each sibling must be running before either can finish.
    (directory / name).touch()
    peer = directory / ("right" if name == "left" else "left")
    deadline = time.monotonic() + 10
    while not peer.exists():
        if time.monotonic() > deadline:
            sys.exit("siblings did not run concurrently")
        time.sleep(0.01)
if name == "duplicate":
    time.sleep(0.1)
record("finish")
"""


class ParslTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="parsl test ")))
        self.worker = self.root / "test worker.py"
        self.worker.write_text(WORKER)

    def node(self, name, *deps):
        argv = [sys.executable, "-B", str(self.worker), name, *TRICKY]
        return {"id": name, "argv": argv, "deps": list(deps)}

    def submit(self, nodes, *, jobs=2, label="run", python=(PARSL,)):
        work = self.root / label
        engine = work / "engine files"
        engine.mkdir(parents=True)
        plan = work / "plan.json"
        plan.write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": jobs,
                    "run_dir": str(engine),
                    "nodes": nodes,
                }
            )
        )
        result = subprocess.run(
            [*python, "-B", "-m", MODULE, plan],
            check=False,
            cwd=work,
            env={**os.environ, "PYTHONPATH": str(REPO), "TEST_WORK": str(work)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertFalse((work / "runinfo").exists())
        self.assertFalse((work / "unexpected").exists())
        return result, engine

    def events(self, engine):
        lines = (engine.parent / "events").read_text().splitlines()
        events = []
        for line in lines:
            name, phase, args = json.loads(line)
            self.assertEqual(args, TRICKY)
            events.append((name, phase))
        return events

    def test_validate_before_import_and_never_fall_back(self):
        for label, node, expected in (
            ("invalid", self.node("task", "unknown"), "Unknown dependency"),
            ("missing", self.node("task"), "missing module 'parsl'"),
        ):
            with self.subTest(label=label):
                result, engine = self.submit([node], label=label, python=(sys.executable, "-S"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertFalse((engine.parent / "events").exists())
                self.assertEqual(list(engine.iterdir()), [])

    @requires_parsl
    def test_out_of_order_diamond_and_fresh_rerun(self):
        nodes = [
            self.node("join", "left", "right"),
            self.node("right", "root"),
            self.node("left", "root"),
            self.node("root"),
        ]
        runs = set()
        for label in ("first", "repeat"):
            result, engine = self.submit(nodes, label=label)
            self.assertEqual(result.returncode, 0, result.stderr)
            events = self.events(engine)
            self.assertEqual(events[:2], [("root", "start"), ("root", "finish")])
            self.assertCountEqual(events[2:4], [("left", "start"), ("right", "start")])
            self.assertCountEqual(events[4:6], [("left", "finish"), ("right", "finish")])
            self.assertEqual(events[6:], [("join", "start"), ("join", "finish")])
            receipt = json.loads((engine / "engine.json").read_text())
            self.assertEqual(receipt["engine"], "parsl")
            self.assertTrue(receipt["version"])
            runs.add(receipt["run_id"])
            tasks = receipt["nodes"]
            self.assertEqual(set(tasks), {node["id"] for node in nodes})
            self.assertEqual(len({t["task_id"] for t in tasks.values()}), len(nodes))
            log = (engine / receipt["log"]).read_text()
            self.assertIn(receipt["run_id"], log)
            self.assertNotIn("$(touch unexpected)", log)
            for node in nodes:
                task = tasks[node["id"]]
                self.assertEqual(task["status"], "exec_done")
                for dep in node["deps"]:
                    edge = f"Task {task['task_id']} has dependency task {tasks[dep]['task_id']}"
                    self.assertIn(edge, log)
        self.assertEqual(len(runs), 2)

    @requires_parsl
    def test_serial_limit_and_identical_commands(self):
        duplicate = self.node("duplicate")
        result, engine = self.submit([duplicate, dict(duplicate, id="second")], jobs=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.events(engine), [("duplicate", "start"), ("duplicate", "finish")] * 2)

    @requires_parsl
    def test_missing_executable_blocks_child(self):
        broken = self.node("broken")
        broken["argv"][0] = str(self.root / "no such executable")
        result, engine = self.submit([broken, self.node("child", "broken")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not start worker", result.stderr)
        self.assertIn("(child) dep_fail", result.stderr)
        self.assertFalse((engine.parent / "events").exists())
        self.assertFalse((engine / "engine.json").exists())

    @requires_parsl
    def test_failure_blocks_join_and_descendant_without_retry(self):
        nodes = [
            self.node("sink", "join"),
            self.node("join", "good", "bad"),
            self.node("good"),
            self.node("bad"),
        ]
        result, engine = self.submit(nodes)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("worker returned 17", result.stderr)
        self.assertIn("(join) dep_fail", result.stderr)
        self.assertIn("(sink) dep_fail", result.stderr)
        self.assertCountEqual(
            self.events(engine),
            [
                ("bad", "start"),
                ("good", "start"),
                ("good", "finish"),
            ],
        )
        self.assertFalse((engine / "engine.json").exists())
        (log,) = engine.glob("*/parsl.log")
        self.assertNotIn("$(touch unexpected)", log.read_text() + result.stderr)

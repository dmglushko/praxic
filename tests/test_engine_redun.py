"""Use PRAXIC_REDUN_PYTHON to exercise the real optional scheduler."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
MODULE = "praxic_evidence.engines.redun"
PYTHON = os.getenv("PRAXIC_REDUN_PYTHON")
ARGS = ["", "two words", "a\nb\tc", "'\"\\", "π 温度", "$(touch INJECTED)", "--private-argv"]
WORKER = r"""
import json, os, sys, time
from pathlib import Path
events, label, *args = sys.argv[1:]
events = Path(events)

def record(phase):
    with events.open("a") as out:
        out.write(json.dumps([label, phase, args, os.environ["TEST_MARKER"]]) + "\n")

record("start")
if label == "replica":
    # Neither replica can finish before the other starts.
    deadline = time.monotonic() + 10
    while events.read_text().count('"replica"') < 2:
        if time.monotonic() > deadline:
            raise SystemExit("missing parallel replica")
        time.sleep(0.01)
if label == "serial":
    time.sleep(0.2)
record("end")
if label == "fail":
    raise SystemExit(17)
"""


class RedunImportTest(unittest.TestCase):
    def test_validate_before_importing_redun(self):
        with TemporaryDirectory() as root:
            plan = Path(root) / "plan.json"
            node = {"id": "test", "argv": [sys.executable], "deps": ["unknown"]}
            plan.write_text(json.dumps({"version": 1, "jobs": 1, "run_dir": root, "nodes": [node]}))
            result = subprocess.run(
                [sys.executable, "-B", "-S", "-m", MODULE, plan],
                check=False,
                cwd=root,
                env={"PYTHONPATH": str(REPO)},
                text=True,
                capture_output=True,
                timeout=15,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Unknown dependency", result.stderr)
            self.assertEqual(list(Path(root).iterdir()), [plan])


@unittest.skipUnless(PYTHON, "set PRAXIC_REDUN_PYTHON to the redun environment's Python")
class RedunTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="redun test ")))
        self.events = self.root / "worker events"

    def node(self, name, deps=(), label=None):
        argv = [sys.executable, "-I", "-B", "-c", WORKER, str(self.events), label or name, *ARGS]
        return {"id": name, "argv": argv, "deps": list(deps)}

    def submit(self, nodes, jobs=2):
        directory = Path(self.enterContext(TemporaryDirectory(dir=self.root, prefix="run $ ? ")))
        plan = self.root / "plan.json"
        data = {"version": 1, "jobs": jobs, "run_dir": str(directory), "nodes": nodes}
        plan.write_text(json.dumps(data))
        self.events.write_text("")
        result = subprocess.run(
            [PYTHON, "-B", "-m", MODULE, plan],
            check=False,
            cwd=self.root,
            env={
                **os.environ,
                "PYTHONPATH": str(REPO),
                "REDUN_CONFIG": str(self.root / "unused"),
                "TEST_MARKER": "private-environment-value",
            },
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertFalse((directory / "INJECTED").exists())
        self.assertFalse((self.root / "unused").exists())
        self.assertFalse((self.root / ".redun").exists())
        self.assertTrue((directory / "redun.db").is_file(), result.stderr)
        for secret in ("--private-argv", "private-environment-value"):
            self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertNotIn(secret.encode(), (directory / "redun.db").read_bytes())
        events = []
        for line in self.events.read_text().splitlines():
            name, phase, args, marker = json.loads(line)
            self.assertEqual(args, ARGS)
            self.assertEqual(marker, "private-environment-value")
            events.append((name, phase))
        return directory, result, events

    def test_diamond_and_identical_replicas_run_again_in_a_fresh_submission(self):
        nodes = [
            self.node("join", ["left", "right"]),
            self.node("left", ["source"], "replica"),
            self.node("right", ["source"], "replica"),
            self.node("source"),
        ]
        seen = set()
        for _ in range(2):
            directory, result, events = self.submit(nodes)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                events,
                [
                    ("source", "start"),
                    ("source", "end"),
                    ("replica", "start"),
                    ("replica", "start"),
                    ("replica", "end"),
                    ("replica", "end"),
                    ("join", "start"),
                    ("join", "end"),
                ],
            )
            text = (directory / "engine.json").read_text()
            self.assertNotIn("--private-argv", text)
            self.assertNotIn("private-environment-value", text)
            report = json.loads(text)
            self.assertEqual(report["engine"], "redun")
            self.assertEqual(report["jobs"], 2)
            self.assertTrue(report["version"])
            jobs = report["nodes"]
            self.assertEqual(set(jobs), {node["id"] for node in nodes})
            for node in nodes:
                job = jobs[node["id"]]
                self.assertEqual(job["deps"], node["deps"])
                digest = hashlib.sha256(json.dumps(node["argv"]).encode()).hexdigest()
                self.assertEqual(job["argv_sha256"], digest)
            self.assertNotEqual(jobs["left"]["call_hash"], jobs["right"]["call_hash"])
            ids = {j["job_id"] for j in jobs.values()} | {report["execution_id"]}
            self.assertEqual(len(ids), 5)
            self.assertTrue(ids.isdisjoint(seen))
            seen.update(ids)
            self.assertFalse(any(j["cached"] for j in jobs.values()))
            with closing(sqlite3.connect(directory / report["database"])) as db:
                self.assertEqual(
                    db.execute("SELECT id FROM execution").fetchall(), [(report["execution_id"],)]
                )
                self.assertCountEqual(
                    db.execute("SELECT id, call_hash, cached FROM job WHERE parent_id IS NOT NULL"),
                    [(j["job_id"], j["call_hash"], 0) for j in jobs.values()],
                )
                # Check the native argument lineage, independently of the plan in engine.json.
                self.assertCountEqual(
                    db.execute(
                        "SELECT call_hash, result_call_hash FROM argument "
                        "JOIN argument_result USING (arg_hash)"
                    ),
                    [
                        (jobs[n["id"]]["call_hash"], jobs[d]["call_hash"])
                        for n in nodes
                        for d in n["deps"]
                    ],
                )

    def test_thread_limit_applies_to_independent_commands(self):
        nodes = [self.node(name, label="serial") for name in ("a", "b", "c")]
        _, result, events = self.submit(nodes, jobs=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events, [("serial", "start"), ("serial", "end")] * 3)

    def test_failure_is_not_retried_and_blocks_descendants(self):
        directory, result, events = self.submit(
            [self.node("last", ["middle"]), self.node("middle", ["fail"]), self.node("fail")]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Worker fail returned 17", result.stderr)
        self.assertEqual(events, [("fail", "start"), ("fail", "end")])
        self.assertFalse((directory / "engine.json").exists())

    def test_missing_executable_blocks_child(self):
        missing = self.node("missing")
        missing["argv"][0] = str(self.root / "missing")
        _, result, events = self.submit([missing, self.node("child", ["missing"])])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not launch missing", result.stderr)
        self.assertEqual(events, [])

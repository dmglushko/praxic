"""Portable checks and opt-in per-task execution in the private Slurm fixture."""

import copy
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
from unittest.mock import patch

from praxic_evidence.dispatch import inspect_run
from praxic_evidence.engines import Node, Plan, read_plan, slurm_bridge
from praxic_evidence.store import Error, Store

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "examples/engines/slurm"
REDUN = os.environ.get("PRAXIC_REDUN_PYTHON")
POISSON = os.environ.get("PRAXIC_POISSON_PYTHON") and os.environ.get("POISSON_BLAKE3_LIB")
ENABLE = {"PRAXIC_SLURM_BRIDGE": "loopback-v1"}


class BridgeTests(unittest.TestCase):
    def test_only_explicit_live_fixture_can_submit(self):
        plan = Plan(Path("/unused"), 1, (Node("a", ("/bin/true",)),))
        with patch.dict(os.environ, {"SLURM_CONF": "/run/praxic/slurm.conf"}, clear=True):
            self.assertIsNone(slurm_bridge.connect(plan))
            for value in ("", "1", "loopback-v1"):
                os.environ["PRAXIC_SLURM_BRIDGE"] = value
                with self.subTest(value=value), self.assertRaisesRegex(Error, "local.py --session"):
                    slurm_bridge.connect(plan)
        with TemporaryDirectory() as work:
            path = Path(work) / "plan.json"
            node = {"id": "test", "argv": ["/usr/bin/touch", "ran"], "deps": []}
            path.write_text(json.dumps({"version": 1, "jobs": 1, "run_dir": work, "nodes": [node]}))
            for engine in ("local", "poisson", "redun"):
                proc = subprocess.run(
                    [sys.executable, "-BS", "-m", f"praxic_evidence.engines.{engine}", path],
                    check=False,
                    env={"PYTHONPATH": str(REPO), **ENABLE},
                    cwd=work,
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("local.py --session", proc.stderr)
                self.assertEqual(list(Path(work).iterdir()), [path])

    def test_unbridged_receipts(self):
        for engine in ("local", "redun", "poisson", "aiida"):
            item = {"slurm": {}} if engine == "aiida" else {}
            native = {"engine": engine, "nodes": {"a": item}}
            self.assertEqual(slurm_bridge.sources(native), [])
            slurm_bridge.validate(None, native)
        with self.assertRaises(Error):
            slurm_bridge.sources({"engine": "redun", "nodes": {"a": {"slurm": {}}}})

    def test_portable_validation_checks_task_identity_and_success(self):
        a = Node("a", ("/bin/echo", "π"))
        b = Node("b", a.argv, ("a",))
        plan = Plan(Path("/unused"), 1, (a, b))
        native = {"engine": "local", "slurm_bridge": "loopback-v1", "nodes": {}}
        for job, node in enumerate(plan.nodes, 1):
            name = f"px-{node.id}-1234567890abcdef"
            argv = json.dumps(node.argv, separators=(",", ":")).encode()
            allocation = {
                "cluster": "praxic",
                "nodes": "praxic",
                "partition": "local",
                "cpus": 1,
                "tasks": 1,
                "node_count": 1,
                "cpus_per_task": 1,
            }
            row = {
                "job_id": job,
                "name": name,
                "sluid": f"sDCSMA2AT4XX0{job}",
                "cluster": "praxic",
                "nodes": "praxic",
                "partition": "local",
                "cpus": 1,
                "version": "25.11.4",
                "batch_host": "praxic",
                "job_state": ["COMPLETED"],
                "exit_code": 0,
                "signal": 0,
                "restart_cnt": 0,
                "submit_time": 10 * job,
                "start_time": 10 * job,
                "end_time": 10 * job + 1,
                "worker": {
                    "node": node.id,
                    "job_id": job,
                    "name": name,
                    "hostname": "praxic",
                    "argv_sha256": hashlib.sha256(argv).hexdigest(),
                    "allocation": allocation,
                    "affinity": [0],
                },
            }
            native["nodes"][node.id] = {"slurm": row}
        self.assertEqual(len(slurm_bridge.sources(native)), 6)
        slurm_bridge.validate(plan, native)
        for key, value in (
            ("job_id", True),
            ("job_state", ["FAILED"]),
            ("exit_code", False),
            ("exit_code", 9),
            ("signal", 15),
            ("restart_cnt", 1),
            ("cpus", True),
            ("partition", "other"),
            ("batch_host", "other"),
            ("version", "unexpected"),
            ("sluid", "sDCSMA2AT4XX01"),
            ("submit_time", 10),
            ("worker.job_id", 1),
            ("worker.argv_sha256", "0" * 64),
            ("worker.affinity", [False]),
            ("worker.affinity", [1]),
            ("worker.allocation.cpus", 2),
            ("worker.allocation.tasks", True),
            ("worker.node", "a"),
        ):
            modified = copy.deepcopy(native)
            item = modified["nodes"]["b"]["slurm"]
            *path, field = key.split(".")
            for part in path:
                item = item[part]
            item[field] = value
            with self.subTest(key=key, value=value), self.assertRaises(Error):
                slurm_bridge.validate(plan, modified)
        with self.assertRaisesRegex(Error, "placement"):
            slurm_bridge.validate(plan, native, allocations={"a": {}, "b": {"affinity": [2]}})
        row["job_id"] = row["worker"]["job_id"] = 1
        with self.assertRaisesRegex(Error, "Repeated Slurm job_id"):
            slurm_bridge.validate(plan, native)


@unittest.skipUnless(os.environ.get("PRAXIC_SLURM_ROOT"), "requires extracted loopback Slurm")
class RealBridgeTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory(prefix="bridge %j "))).resolve()

    def session(self, output, *command):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                FIXTURE / "local.py",
                "--session",
                "--writable",
                self.base,
                output,
                "--",
                *command,
            ],
            check=False,
            env={**os.environ, "PYTHONPATH": str(REPO)},
            timeout=180,
            text=True,
            capture_output=True,
        )

    def diamond(self, engine, python, *env):
        command = [
            "/usr/bin/env",
            *env,
            "/usr/bin/python3",
            "-B",
            FIXTURE / "bridge.py",
            engine,
            "--python",
            python,
        ]
        output = self.base / "success"
        proc = self.session(output, *command)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first, second = map(json.loads, proc.stdout.splitlines())
        self.assertEqual((first["hits"], second["hits"]), (0, 4))
        store = Store(output / engine)
        reports = [inspect_run(store, v["run"]) for v in (first, second)]
        jobs = set()
        for v in first, second:
            self.assertEqual((v["answer"], v["edges"]), (42, 4))
            self.assertEqual(set(v["jobs"]), {"source", "left", "right", "join"})
            jobs.update(v["jobs"].values())
        self.assertEqual(jobs, set(range(1, 9)))
        for key, row in reports[0]["nodes"].items():
            self.assertTrue(row["fresh"])
            reused = reports[1]["nodes"][key]
            self.assertTrue(reused["cached"])
            self.assertEqual(row["execution"], reused["execution"])
            self.assertEqual(reused["allocation"]["affinity"], [min(os.sched_getaffinity(0))])
        for file in (output / engine / "dispatch").glob("*/attempt-*/engine/engine.json"):
            native = json.loads(file.read_bytes())
            folder = file.parent
            plan = read_plan(folder.parent / "plan.json")
            slurm_bridge.validate(plan, native, folder=folder)
            self.assertEqual(len(slurm_bridge.sources(native)), 12)
            if engine == "redun":
                with closing(sqlite3.connect(folder / "redun.db")) as db:
                    db.execute("DELETE FROM tag WHERE key='praxic_slurm'")
                    db.commit()
            elif engine == "poisson":
                path = folder / native["report"]
                data = json.loads(path.read_bytes())
                data["branches"][0]["stages"][0]["execution"]["environment"]["slurm_bridge"] = {}
                path.write_text(json.dumps(data))
            else:
                path = folder / "slurm/join/scontrol.json"
                data = json.loads(path.read_bytes())
                data["jobs"][0]["restart_cnt"] = 1
                path.write_text(json.dumps(data))
            with self.assertRaises(Error):
                slurm_bridge.validate(plan, native, folder=folder)
            slurm_bridge.validate(plan, native)

        failed = self.base / "failed"
        proc = self.session(failed, *command, "--fail")
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(list(failed.rglob("engine.json")))
        (control,) = failed.rglob("scontrol.json")
        self.assertEqual(control.parent.name, "source")
        (job,) = json.loads(control.read_bytes())["jobs"]
        self.assertEqual(job["job_state"], ["FAILED"])
        self.assertEqual(job["exit_code"]["return_code"]["number"], 1)
        self.assertEqual(job["restart_cnt"], 0)
        store = Store(failed / engine)
        records = [store.get(key) for key in store.ids()]
        self.assertEqual([r["step"] for r in records if r["kind"] == "request"], ["source"])
        self.assertEqual([r["exit_code"] for r in records if r["kind"] == "execution"], [17])
        self.assertEqual(
            [r["kind"] for r in records if r["kind"].startswith("manager_")], ["manager_failure"]
        )

    def test_local(self):
        self.diamond("local", "/usr/bin/python3")

    @unittest.skipUnless(REDUN, "set PRAXIC_REDUN_PYTHON")
    def test_redun(self):
        self.diamond("redun", REDUN)

    @unittest.skipUnless(POISSON, "configure the archived Poisson runner and BLAKE3")
    def test_poisson(self):
        self.diamond(
            "poisson",
            sys.executable,
            *[
                f"{key}={os.environ[key]}"
                for key in ("PRAXIC_POISSON_PYTHON", "POISSON_BLAKE3_LIB")
            ],
        )

    def test_literal_argv_and_signal(self):
        output = self.base / "literal %j"
        args = ["", "π", "line\nbreak", "$(touch INJECTED)", "--private-argument"]
        code = """
import json, os, sys
assert 'PRAXIC_SLURM_BRIDGE' not in os.environ
with open('seen', 'w') as stream:
    json.dump([os.environ['SLURM_JOB_ID'], sys.argv[1:]], stream)
"""
        plan = self.base / "plan.json"
        nodes = [
            {"id": "a", "deps": [], "argv": ["/usr/bin/python3", "-IB", "-c", code, *args]},
            {"id": "b", "deps": ["a"], "argv": ["/bin/sh", "-c", "kill -TERM $$"]},
            {"id": "c", "deps": ["b"], "argv": ["/bin/true"]},
        ]
        plan.write_text(
            json.dumps({"version": 1, "jobs": 1, "run_dir": str(output), "nodes": nodes})
        )
        proc = self.session(
            output,
            "/usr/bin/env",
            "PRAXIC_SLURM_BRIDGE=loopback-v1",
            "/usr/bin/python3",
            "-B",
            "-m",
            "praxic_evidence.engines.local",
            plan,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((output / "INJECTED").exists())
        self.assertEqual(json.loads((output / "seen").read_bytes()), ["1", args])
        self.assertNotIn(b"--private-argument", (output / "slurm/a/scontrol.json").read_bytes())
        (job,) = json.loads((output / "slurm/b/scontrol.json").read_bytes())["jobs"]
        self.assertEqual(job["exit_code"]["signal"]["id"]["number"], 15)
        self.assertFalse((output / "slurm/c").exists())
        self.assertFalse((output / "engine.json").exists())

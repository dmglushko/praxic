"""Opt in with PRAXIC_TEST_AIIDA=1 and PRAXIC_SLURM_ROOT in the AiiDA environment."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from examples.engines.slurm.client import summarize
from praxic_evidence.dispatch import inspect_run
from praxic_evidence.engines import receipts
from praxic_evidence.store import Store

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "examples/engines/slurm"
MODULE = "praxic_evidence.engines.aiida"


def plan(directory, argv):
    node = {"id": "test", "argv": argv, "deps": []}
    return {"version": 1, "jobs": 1, "run_dir": str(directory), "nodes": [node]}


def archive(folder):
    with (
        zipfile.ZipFile(folder / "provenance.aiida") as source,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        db.deserialize(source.read("db.sqlite3"))
        return {
            label: (uuid, json.loads(attrs), json.loads(extras))
            for label, uuid, attrs, extras in db.execute(
                "SELECT label,uuid,attributes,extras FROM db_dbnode WHERE process_type IS NOT NULL"
            )
        }


class GuardTests(unittest.TestCase):
    def test_refuse_host_or_misspelled_opt_in_before_importing_aiida(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            path = folder / "plan.json"
            path.write_text(json.dumps(plan(folder, ["/usr/bin/touch", str(folder / "ran")])))
            for setting in ("fixture", "cluster", ""):
                with self.subTest(setting=setting):
                    result = subprocess.run(
                        [sys.executable, "-BS", "-m", MODULE, str(path)],
                        cwd=REPO,
                        check=False,
                        env={**os.environ, "PRAXIC_AIIDA_SLURM": setting},
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("requires local.py --session", result.stderr)
                    self.assertEqual(list(folder.iterdir()), [path])


@unittest.skipUnless(
    os.environ.get("PRAXIC_TEST_AIIDA") == "1" and os.environ.get("PRAXIC_SLURM_ROOT"),
    "requires aiida-core and extracted Slurm",
)
class SlurmTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.output = self.work / "batch %j with spaces"
        self.logs = self.output / "slurm"

    def session(self, *command, expected=0):
        proc = subprocess.run(
            [
                "/usr/bin/python3",
                "-B",
                FIXTURE / "local.py",
                "--session",
                "--writable",
                self.work,
                self.output,
                "--",
                *command,
            ],
            env={**os.environ, "PYTHONPATH": str(REPO)},
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, expected, proc.stderr)
        return proc

    def diamond(self, *options, expected=0):
        return self.session(
            "/usr/bin/python3",
            "-B",
            FIXTURE / "aiida_diamond.py",
            sys.executable,
            *options,
            expected=expected,
        )

    def check_job(self, uid, job):
        self.assertEqual(job["name"], f"aiida-{uid}")
        folder = self.logs / job["name"]
        raw = json.loads((folder / "controller.json").read_bytes())
        worker = json.loads((folder / "worker.json").read_bytes())
        self.assertEqual(job, {**summarize(job, raw), "worker": worker})
        self.assertEqual(job["version"], "25.11.4")
        self.assertEqual(job["partition"], "local")
        self.assertEqual(job["cpus"], 1)
        self.assertEqual(job["restart_cnt"], 0)
        self.assertEqual(worker["job_id"], job["job_id"])
        self.assertEqual(worker["name"], job["name"])
        self.assertEqual(worker["affinity"], [min(os.sched_getaffinity(0))])
        self.assertEqual(worker["hostname"], "praxic")
        self.assertEqual(job["batch_host"], worker["hostname"])
        self.assertIn(
            f"Launching batch JobId={job['job_id']} SLUID={job['sluid']} ",
            (self.logs / "slurmd.log").read_text(),
        )

    def test_dispatch_diamond_allocates_again_for_praxic_hits(self):
        cold, warm = map(json.loads, self.diamond().stdout.splitlines())
        self.assertEqual(cold["cached"], [])
        self.assertCountEqual(warm["cached"], ["seed", "left", "right", "join"])
        store = Store(self.output)
        seen = []
        executions = {}
        for run in (cold, warm):
            self.assertEqual(run["answer"], 42)
            attempt = Path(run["directory"])
            report = inspect_run(store, run["id"])
            self.assertEqual(receipts.check(store, report, attempt), 4)
            self.assertEqual(report["placement"]["effective_jobs"], 1)
            native = json.loads(store.blob(store.get(run["id"])["native"]))
            self.assertEqual(
                (native["scheduler"], native["transport"]), ("core.slurm", "core.local")
            )
            tasks = json.loads(store.blob(report["native_receipts"]))["tasks"]
            processes = archive(attempt / "engine")
            for name, row in report["nodes"].items():
                uid, attrs, extras = processes[name]
                self.assertEqual(attrs["exit_status"], 0)
                self.assertTrue(attrs["metadata_inputs"]["metadata"]["disable_cache"])
                self.assertNotIn("_aiida_cached_from", extras)
                item = native["nodes"][name]
                self.assertEqual(uid, item["uuid"])
                job = item["slurm"]
                self.assertEqual(job, extras["slurm"])
                self.check_job(uid, job)
                self.assertEqual(job["job_state"], ["COMPLETED"])
                self.assertEqual((job["exit_code"], job["signal"]), (0, 0))
                worker = job["worker"]
                self.assertEqual(worker["argv_sha256"], tasks[name]["argv_sha256"])
                for key in ("affinity", "hostname"):
                    self.assertEqual(row["allocation"][key], worker[key])
                self.assertEqual(row["fresh"], run is cold)
                self.assertEqual(row["execution"], executions.setdefault(name, row["execution"]))
                seen.append(job)
            by_id = {item["uuid"]: item["slurm"] for item in native["nodes"].values()}
            for task in tasks.values():
                for parent in task["parents"]:
                    self.assertLessEqual(
                        by_id[parent]["end_time"], by_id[task["id"]]["submit_time"]
                    )
        for key in ("job_id", "sluid", "name"):
            self.assertEqual(len({j[key] for j in seen}), 8)
        self.assertEqual((self.logs / "slurmd.log").read_text().count("Launching batch JobId="), 8)

    def test_dispatch_failure_stops_join_and_retains_native_evidence(self):
        self.diamond("--fail", expected=1)
        (attempt,) = self.output.glob("dispatch/*/attempt-*")
        self.assertIn("for right FAILED, exit 1", (attempt / "manager.log").read_text())
        self.assertFalse((attempt / "engine/engine.json").exists())
        self.assertFalse((attempt / "join.id").exists())
        processes = archive(attempt / "engine")
        self.assertEqual(set(processes), {"run_commands", "seed", "left", "right"})
        self.assertEqual(processes["run_commands"][1]["exit_status"], 402)
        uid, attrs, extras = processes["right"]
        self.assertEqual(attrs["exit_status"], 402)
        self.check_job(uid, extras["slurm"])
        self.assertEqual(extras["slurm"]["job_state"], ["FAILED"])
        self.assertEqual(len(list(self.logs.glob("aiida-*"))), 3)

    def direct(self, argv):
        path = self.work / "plan.json"
        path.write_text(json.dumps(plan(self.output, argv)))
        return [sys.executable, "-B", "-m", MODULE, path]

    def test_session_without_opt_in_stays_local(self):
        command = self.direct(["/bin/sh", "-ec", 'test -z "$SLURM_JOB_ID"'])
        self.session(*command)
        native = json.loads((self.output / "engine.json").read_bytes())
        self.assertNotIn("scheduler", native)
        self.assertNotIn("slurm", native["nodes"]["test"])
        self.assertNotIn("Launching batch", (self.logs / "slurmd.log").read_text())

    def test_completed_job_without_worker_observation_fails_closed(self):
        command = self.direct(
            ["/bin/sh", "-ec", 'mv "/run/praxic/streams/$SLURM_JOB_NAME/worker.json" lost']
        )
        result = self.session("/usr/bin/env", "PRAXIC_AIIDA_SLURM=fixture", *command, expected=1)
        self.assertIn("Unexpected Slurm allocation or worker command", result.stderr)
        _, attrs, extras = archive(self.output)["test"]
        self.assertEqual(attrs["exit_status"], 401)
        self.assertEqual(extras["slurm"]["job_state"], ["COMPLETED"])
        self.assertEqual(extras["slurm"]["exit_code"], 0)
        self.assertIsNone(extras["slurm"]["worker"])
        self.assertFalse((self.output / "engine.json").exists())

    def test_cancel_real_job_and_preserve_argv(self):
        args = ["", "a b", "line\r\nbreak", "'\"; $(touch bad) *", "Δ", "--"]
        program = """
import json, os, sys, time
from pathlib import Path
assert 'PRAXIC_AIIDA_SLURM' not in os.environ and 'LD_LIBRARY_PATH' not in os.environ
Path("arguments").write_text(json.dumps(sys.argv[1:]))
Path("started").write_text(os.environ["SLURM_JOB_ID"])
time.sleep(120)
"""
        command = self.direct(["/usr/bin/python3", "-IB", "-c", program, *args])
        cancel = """
PRAXIC_AIIDA_SLURM=fixture "$@" &
adapter=$!
until test -s started; do kill -0 "$adapter"; sleep 0.1; done
scancel "$(cat started)"
wait "$adapter"
"""
        result = self.session("/bin/sh", "-eu", "-c", cancel, "session", *command, expected=1)
        self.assertIn("CANCELLED", result.stderr)
        self.assertFalse((self.output / "bad").exists())
        self.assertEqual(json.loads((self.output / "arguments").read_bytes()), args)
        uid, attrs, extras = archive(self.output)["test"]
        self.assertEqual(attrs["exit_status"], 402)
        self.check_job(uid, extras["slurm"])
        self.assertEqual(extras["slurm"]["job_state"], ["CANCELLED"])
        self.assertEqual(extras["slurm"]["signal"], 15)

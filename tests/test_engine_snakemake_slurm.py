"""Use the real Slurm plugin and controller only when both fixture paths are set."""

import json
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.dispatch import inspect_run
from praxic_evidence.engines import read_plan, receipts, snakemake_slurm
from praxic_evidence.store import Error, Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/engines/slurm"
ENGINE = "praxic_evidence.engines.snakemake"
PYTHON = os.getenv("PRAXIC_SNAKEMAKE_SLURM_PYTHON")


def write_plan(directory, argv):
    engine = directory / "engine"
    engine.mkdir()
    plan = directory / "plan.json"
    node = {"id": "test", "deps": [], "argv": argv}
    plan.write_text(json.dumps({"version": 1, "jobs": 1, "run_dir": str(engine), "nodes": [node]}))
    return plan


class GuardTests(unittest.TestCase):
    def test_refuse_before_importing_snakemake_or_running_a_command(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        plan = write_plan(directory, ["/usr/bin/touch", str(directory / "started")])
        for setting in ("", "yes", "slurm", "fixture"):
            with self.subTest(setting=setting):
                result = subprocess.run(
                    [sys.executable, "-BS", "-m", ENGINE, plan],
                    check=False,
                    env={
                        "PYTHONPATH": str(ROOT),
                        "PRAXIC_SNAKEMAKE_SLURM": setting,
                        "SLURM_CONF": "/run/praxic/slurm.conf",
                        "PRAXIC_SLURM_OUTPUT": str(directory),
                    },
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("local.py --session", result.stderr)
                self.assertFalse((directory / "started").exists())
                self.assertFalse(list((directory / "engine").iterdir()))

    def test_preserve_local_inventories_but_reject_partial_delegation(self):
        local = {"nodes": {"a": {}}}
        snakemake_slurm.validate_inventory(local)
        self.assertEqual(snakemake_slurm.sources(local), [])
        with self.assertRaises(Error):
            snakemake_slurm.validate_inventory({"nodes": {"a": {"slurm": {}}}})
        with self.assertRaises(Error):
            snakemake_slurm.validate_inventory({**local, "slurm": {}})
        with self.assertRaises(Error):
            snakemake_slurm.sources({"slurm": {}, "logs": ["../outside"]})


@unittest.skipUnless(
    PYTHON and os.getenv("PRAXIC_SLURM_ROOT"),
    "set PRAXIC_SNAKEMAKE_SLURM_PYTHON and PRAXIC_SLURM_ROOT to run offline Slurm",
)
class SlurmTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.output = self.work / "cluster"

    def session(self, *command, options=(), expected=0):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                FIXTURE / "local.py",
                "--session",
                *options,
                self.output,
                "--",
                *command,
            ],
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            check=False,
            capture_output=True,
            text=True,
            timeout=450,
        )
        self.assertEqual(proc.returncode, expected, proc.stderr)
        return proc

    def diamond(self, *args, expected=0):
        return self.session(
            sys.executable, "-B", FIXTURE / "snakemake_diamond.py", PYTHON, *args, expected=expected
        )

    def test_dispatch_diamond_reuses_only_scientific_work(self):
        proc = self.diamond()
        cold, warm = map(json.loads, proc.stdout.splitlines())
        store = Store(self.output)
        self.assertEqual(cold["hits"], [])
        self.assertEqual(set(warm["hits"]), {"seed", "left", "right", "join"})
        self.assertEqual(len(set(cold["jobs"].values()) | set(warm["jobs"].values())), 8)
        launches = (self.output / "slurm/slurmd.log").read_text()
        self.assertEqual(launches.count("Launching batch JobId="), 8)
        self.assertEqual(launches.count("launch task StepId="), 8)
        originals = {}
        for row in (cold, warm):
            self.assertEqual(row["result"], 22)
            attempt = Path(row["attempt"])
            folder = attempt / "engine"
            report = inspect_run(store, row["id"])
            self.assertEqual(receipts.check(store, report, attempt), 4)
            native = json.loads((folder / "engine.json").read_bytes())
            plan = read_plan(attempt / "plan.json")
            snakemake_slurm.validate_inventory(native)
            snakemake_slurm.validate_files(folder, plan, native)
            self.assertEqual(native["slurm"]["status_command"], "squeue")
            self.assertEqual(native["slurm"]["version"], "25.11.4")
            self.assertEqual(len({v["jobid"] for v in native["nodes"].values()}), 4)
            metadata = {}
            for path in (folder / ".snakemake/metadata").iterdir():
                record = json.loads(path.read_bytes())
                metadata[record["rule"]] = record
            for name, item in native["nodes"].items():
                record = metadata[item["rule"]]
                self.assertFalse(record["incomplete"])
                inputs = json.loads((folder / item["receipt"]).read_bytes())["inputs"]
                self.assertEqual(
                    record["input_checksums"], {k: "sha256:" + v for k, v in inputs.items()}
                )
                worker = report["nodes"][name]
                allocation = item["slurm"]
                job = row["jobs"][name]
                self.assertEqual(allocation["job_id"], job)
                self.assertIn(f"JobId={job} SLUID={allocation['sluid']} ", launches)
                self.assertIn(f"StepId={job}.{allocation['step_id']} ", launches)
                self.assertEqual(allocation["affinity"], [min(os.sched_getaffinity(0))])
                self.assertEqual(worker["allocation"]["affinity"], allocation["affinity"])
                self.assertEqual(worker["allocation"]["hostname"], "praxic")
                self.assertEqual(worker["fresh"], row is cold)
                if row is cold:
                    originals[name] = worker["execution"]
                else:
                    self.assertIsNone(worker["elapsed_ns"])
                    self.assertEqual(worker["execution"], originals[name])
        self.check_tampering(folder, plan, native)

    def check_tampering(self, folder, plan, native):
        for changes in (
            {"state": "FAILED"},
            {"exit_code": False},
            {"affinity": []},
            {"job_id": native["nodes"]["join"]["slurm"]["job_id"]},
        ):
            changed = deepcopy(native)
            changed["nodes"]["seed"]["slurm"].update(changes)
            with self.subTest(changes=changes), self.assertRaises(Error):
                snakemake_slurm.validate_inventory(changed)
        changed = deepcopy(native)
        changed["nodes"]["seed"]["slurm"]["job_id"] += 500
        with self.assertRaises(Error):
            snakemake_slurm.validate_files(folder, plan, changed)
        controller = folder / "slurm.json"
        raw = json.loads(controller.read_bytes())
        for changes in (
            {"comment": "unrelated"},
            {"job_state": ["CANCELLED"]},
            {"restart_cnt": 1},
            {"cpus": {"set": False, "infinite": False, "number": 1}},
        ):
            changed = deepcopy(raw)
            changed["jobs"][0].update(changes)
            controller.write_text(json.dumps(changed))
            with self.subTest(changes=changes), self.assertRaises(Error):
                snakemake_slurm.validate_files(folder, plan, native)

    def test_failed_worker_preserves_controller_failure_and_blocks_join(self):
        proc = self.diamond("--fail", expected=1)
        self.assertIn("snakemake exited", proc.stderr)
        (attempt,) = (self.output / "dispatch").glob("*/attempt-*")
        folder = attempt / "engine"
        self.assertFalse((folder / "engine.json").exists())
        self.assertFalse((folder / "receipts/right.json").exists())
        self.assertFalse((attempt / "join.id").exists())
        jobs = json.loads((folder / "slurm.json").read_bytes())["jobs"]
        self.assertEqual(len(jobs), 3)
        by_rule = {j["comment"]: j for j in jobs}
        self.assertNotIn("rule_praxic_join", by_rule)
        failed = by_rule["rule_praxic_right"]
        self.assertEqual(failed["job_state"], ["FAILED"])
        self.assertEqual(failed["restart_cnt"], 0)
        self.assertNotEqual(failed["exit_code"]["return_code"]["number"], 0)
        self.assertIn("right failed", Path(failed["stdout_expanded"]).read_text())
        store = Store(self.output)
        records = [store.get(key) for key in store.ids()]
        self.assertEqual(
            [r["exit_code"] for r in records if r["kind"] == "execution" and r["exit_code"]], [23]
        )
        self.assertEqual(sum(r["kind"] == "manager_failure" for r in records), 1)
        self.assertFalse(any(r["kind"] == "manager_run" for r in records))

    def test_saved_plan_is_local_until_explicitly_enabled(self):
        work = self.work / "shared work"
        work.mkdir()
        args = ["", "a b", "a\nb", "'\"\\", "λ", "{input}", "$(touch injected)", "private-value"]
        command = """
import json, os, sys
with open("../events", "a") as out:
    print(json.dumps([os.getenv("SLURM_JOB_ID"), os.getenv("SLURM_STEP_ID"), sys.argv[1:]]), file=out)
"""
        plan = write_plan(work, [sys.executable, "-B", "-c", command, *args])
        # Reuse a single plan inside the same session, including a forced rerun.
        self.session(
            "/bin/sh",
            "-ec",
            '"$@"\nexport PRAXIC_SNAKEMAKE_SLURM=fixture\n"$@"\n"$@"',
            "session",
            PYTHON,
            "-B",
            "-m",
            ENGINE,
            plan,
            options=("--writable", work),
        )
        local, delegated, repeat = map(json.loads, (work / "events").read_text().splitlines())
        self.assertEqual(local, [None, None, args])
        self.assertEqual(delegated, ["1", "0", args])
        self.assertEqual(repeat, ["2", "0", args])
        saved = json.loads((work / "engine/slurm.json").read_bytes())
        self.assertEqual([job["job_id"] for job in saved["jobs"]], [2])
        self.assertFalse((work / "engine/injected").exists())
        for path in (work / "engine").rglob("*"):
            if path.is_file():
                self.assertNotIn(b"private-value", path.read_bytes(), str(path))

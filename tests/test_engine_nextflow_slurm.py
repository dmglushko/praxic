"""Guard the default path and opt in to a real Nextflow / loopback Slurm session."""

import csv
import json
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.dispatch import inspect_run
from praxic_evidence.engines import nextflow, nextflow_slurm, receipts
from praxic_evidence.store import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/engines/slurm"
ADAPTER = [sys.executable, "-B", "-m", "praxic_evidence.engines.nextflow"]
DEMO = [sys.executable, "-B", FIXTURE / "nextflow.py"]


class GuardTests(unittest.TestCase):
    def test_only_explicit_fixture_mode_can_select_slurm(self):
        env = {"SLURM_CONF": "/run/praxic/slurm.conf", "PRAXIC_SLURM_OUTPUT": "/tmp"}
        self.assertFalse(nextflow_slurm.configure(dict(env)))
        self.assertNotIn("slurm", nextflow._config(2))
        for mode in ("", "1", "slurm", "fixture"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "fixture"):
                nextflow_slurm.configure({**env, "PRAXIC_NEXTFLOW_SLURM": mode})

    def test_refuse_before_launch_outside_a_session(self):
        with TemporaryDirectory() as work:
            folder = Path(work).resolve()
            run = folder / "engine"
            run.mkdir()
            plan = folder / "plan.json"
            plan.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "jobs": 1,
                        "run_dir": str(run),
                        "nodes": [{"id": "test", "argv": ["/bin/true"], "deps": []}],
                    }
                )
            )
            proc = subprocess.run(
                [*ADAPTER, plan],
                check=False,
                cwd=folder,
                capture_output=True,
                text=True,
                timeout=10,
                env={"PYTHONPATH": str(ROOT), "PRAXIC_NEXTFLOW_SLURM": "fixture"},
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("local.py --session", proc.stderr)
            self.assertEqual(list(run.iterdir()), [])

    def test_local_inventory_cannot_be_mistaken_for_a_slurm_receipt(self):
        native = {"nodes": {"a": {"native_id": "42"}}}
        nextflow_slurm.validate(native)
        with self.assertRaises(ValueError):
            nextflow_slurm.validate({**native, "executor": "slurm"})
        with self.assertRaises(ValueError):
            nextflow_slurm.validate({**native, "slurm": {"version": "25.11.4", "jobs": {}}})
        native["nodes"]["a"]["queue"] = "local"
        with self.assertRaises(ValueError):
            nextflow_slurm.validate(native)


@unittest.skipUnless(
    os.environ.get("PRAXIC_TEST_NEXTFLOW_SLURM") == "1" and os.environ.get("PRAXIC_SLURM_ROOT"),
    "requires standalone Nextflow and the extracted Slurm fixture",
)
class SlurmTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.output = self.work / "batch %j with spaces"
        self.affinity = [min(os.sched_getaffinity(0))]

    def launch(self, *command, options=(), success=True):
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
            check=False,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            timeout=180,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode == 0, success, proc)
        return proc

    def test_dispatcher_diamond_and_warm_reuse(self):
        proc = self.launch(*DEMO)
        cold, warm = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([cold["cache_hits"], warm["cache_hits"]], [0, 4])
        store = Store(self.output)
        seen = set()
        first = {}
        for result in (cold, warm):
            self.assertEqual(result["answer"], 42)
            self.assertEqual(result["edges"], 4)
            # The whole cluster has exited. Recheck both the portable and raw evidence.
            report = inspect_run(store, result["run"])
            attempt = Path(result["directory"])
            self.assertEqual(receipts.check(store, report, attempt), 4)
            native = json.loads(store.blob(store.get(report["id"])["native"]))
            folder = attempt / "engine"
            nextflow_slurm.validate(native, folder)
            self.assertEqual(native["executor"], "slurm")
            self.assertEqual(native["slurm"]["version"], "25.11.4")
            tasks = native["nodes"]
            jobs = native["slurm"]["jobs"]
            self.assertEqual(len(jobs), 4)
            self.assertTrue(seen.isdisjoint(jobs))
            seen.update(jobs)
            for name, row in tasks.items():
                self.assertEqual((row["status"], row["attempt"]), ("COMPLETED", "1"))
                job = jobs[row["native_id"]]
                self.assertEqual(job["job_id"], int(row["native_id"]))
                self.assertEqual(job["submit_line"], "sbatch .command.run")
                self.assertEqual(job["dependency"], "")
                self.assertEqual(job["worker"]["affinity"], self.affinity)
                batch = (folder / row["workdir"] / ".command.run").read_text()
                self.assertIn(f"#SBATCH -J nf-px_{name}\n", batch)
                self.assertIn("#SBATCH --no-requeue\n", batch)
                self.assertNotIn("#SBATCH --dependency", batch)
                node = report["nodes"][name]
                self.assertEqual(
                    node["allocation"], {"hostname": "praxic", "affinity": self.affinity}
                )
                if result is cold:
                    self.assertTrue(node["fresh"])
                    first[name] = node["execution"]
                else:
                    self.assertTrue(node["cached"])
                    self.assertEqual(node["execution"], first[name])
                    self.assertIsNone(node["elapsed_ns"])
            for branch in ("left", "right"):
                self.assertLessEqual(int(tasks["seed"]["complete"]), int(tasks[branch]["submit"]))
                self.assertLessEqual(int(tasks[branch]["complete"]), int(tasks["join"]["submit"]))
        log = (self.output / "slurm/slurmctld.log").read_text()
        self.assertEqual(log.count("_slurm_rpc_submit_batch_job:"), 8)
        self.check_tampering(native, folder)

    def test_saved_profile_alone_cannot_select_slurm(self):
        source = self.work / "source"
        source.mkdir()
        config = source / "nextflow.config"
        config.write_text(nextflow._config(1, slurm=True))
        proc = self.launch(
            "/usr/bin/env",
            "NXF_OFFLINE=true",
            "NXF_PLUGINS_DEFAULT=false",
            "NXF_OPTS=-XX:ActiveProcessorCount=2 -XX:TieredStopAtLevel=1 -Xmx384m",
            Path(sys.executable).with_name("nextflow"),
            "-C",
            config,
            "config",
            "-flat",
            "-profile",
            "praxicFixture",
            options=("--writable", source),
        )
        self.assertIn("process.executor = 'local'", proc.stdout)

    def check_tampering(self, native, folder):
        key = native["nodes"]["seed"]["native_id"]
        other = native["nodes"]["join"]["native_id"]
        job = native["slurm"]["jobs"][key]
        for change in (
            {"restart_cnt": 1},
            {"exit_code": False},
            {"job_state": ["FAILED"]},
            {"workdir": "../unrelated"},
            {"dependency": "afterok:1"},
            {"worker": None},
            {"sluid": native["slurm"]["jobs"][other]["sluid"]},
            {"worker": {**job["worker"], "job_id": int(other)}},
            {"worker": {**job["worker"], "affinity": [self.affinity[0] + 1]}},
        ):
            altered = deepcopy(native)
            altered["slurm"]["jobs"][key].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                nextflow_slurm.validate(altered)
        altered = deepcopy(native)
        altered["nodes"]["join"]["native_id"] = key
        with self.assertRaises(ValueError):
            nextflow_slurm.validate(altered)
        marker = folder / job["workdir"] / ".praxic-slurm"
        marker.write_text(marker.read_text().replace(key + "\n", other + "\n", 1))
        with self.assertRaisesRegex(ValueError, "worker evidence"):
            nextflow_slurm.validate(native, folder)

    def test_failed_branch_never_submits_join(self):
        proc = self.launch(*DEMO, "--fail", success=False)
        self.assertIn("nextflow exited", proc.stderr)
        (folder,) = self.output.glob("dispatch/*/attempt-*/engine")
        self.assertFalse((folder / "engine.json").exists())
        self.assertFalse((folder.parent / "join.id").exists())
        with (folder / "trace.tsv").open(newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        (failed,) = [row for row in rows if row["process"] == "px_right"]
        self.assertEqual((failed["status"], failed["attempt"]), ("FAILED", "1"))
        jobs = json.loads((folder / "slurm.json").read_text())["jobs"]
        names = [job["name"] for job in jobs.values()]
        self.assertNotIn("nf-px_join", names)
        self.assertEqual(names.count("nf-px_right"), 1)
        job = jobs[failed["native_id"]]
        self.assertEqual(job["job_state"], ["FAILED"])
        self.assertEqual(job["exit_code"], int(failed["exit"]))
        self.assertEqual(job["restart_cnt"], 0)

    def test_exact_arguments_and_worker_environment(self):
        data = self.work / "data"
        run = data / "engine%j"
        run.mkdir(parents=True)
        args = ["", "a b", "é", "line\nbreak", "'\"*", "$(touch injected)", "--help", ""]
        script = """
import json, os, sys
print(json.dumps([sys.argv[1:], os.environ["SLURM_JOB_ID"], os.environ["PATH"],
                  os.getenv("LD_LIBRARY_PATH"), os.getenv("PRAXIC_NEXTFLOW_SLURM")]))
"""
        node = {"id": "x" * 63, "deps": [], "argv": [sys.executable, "-B", "-c", script, *args]}
        plan = data / "plan.json"
        plan.write_text(json.dumps({"version": 1, "jobs": 1, "run_dir": str(run), "nodes": [node]}))
        self.launch(
            "/usr/bin/env",
            "PRAXIC_NEXTFLOW_SLURM=fixture",
            "NXF_CLI_OPTS=-stub-run",
            "SBATCH_PARTITION=wrong",
            *ADAPTER,
            plan,
            options=("--writable", data),
        )
        native = json.loads((run / "engine.json").read_text())
        row = native["nodes"][node["id"]]
        task = run / row["workdir"]
        self.assertFalse((task / "injected").exists())
        self.assertEqual(
            json.loads((task / ".command.out").read_text()),
            [args, row["native_id"], "/usr/bin:/bin", None, None],
        )
        self.assertNotIn("touch injected", (run / "main.nf").read_text())

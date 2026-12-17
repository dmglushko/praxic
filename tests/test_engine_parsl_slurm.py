"""Opt-in native Parsl delegation to the disposable loopback Slurm controller."""

import json
import os
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.dispatch import inspect_run
from praxic_evidence.engines import parsl_slurm, read_plan, receipts
from praxic_evidence.store import Error, Store

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "examples/engines/slurm"
PARSL = os.getenv("PRAXIC_PARSL_PYTHON")
MODULE = "praxic_evidence.engines.parsl"


class FixtureGuards(unittest.TestCase):
    def test_refuse_host_and_unrecognized_opt_in_before_import(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        plan = root / "plan.json"
        node = {"id": "test", "argv": ["/usr/bin/touch", str(root / "ran")], "deps": []}
        data = {"version": 1, "jobs": 1, "run_dir": str(root), "nodes": [node]}
        for opt_in in ("fixture", "1", "", "remote"):
            with self.subTest(opt_in=opt_in):
                plan.write_text(json.dumps(data))
                result = subprocess.run(
                    [sys.executable, "-B", "-S", "-m", MODULE, plan],
                    check=False,
                    cwd=root,
                    env={
                        "PYTHONPATH": str(REPO),
                        "PRAXIC_PARSL_SLURM": opt_in,
                        "SLURM_CONF": "/run/praxic/slurm.conf",
                        "PRAXIC_SLURM_OUTPUT": str(root),
                    },
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("local.py --session", result.stderr)
                self.assertEqual(list(root.iterdir()), [plan])
        plan.write_text(json.dumps({**data, "slurm": "fixture"}))
        with self.assertRaises(ValueError):
            read_plan(plan)

    def test_local_receipts_need_no_other_files(self):
        native = {"nodes": {"x": {"task_id": 0, "status": "exec_done"}}}
        self.assertEqual(parsl_slurm.sources(native), [])
        for extra in ({"executor": "htex"}, {"slurm": {}}):
            with self.assertRaises(Error):
                parsl_slurm.sources(native | extra)


# Run all three graphs in one session so a reused job ID cannot hide a local
# fallback. Inspect the remaining processes before local.py tears down the PID namespace.
SESSION = """
ps -e -o comm= > before
cat > simple.json <<'EOF'
{"version":1,"jobs":2,"run_dir":"/tmp/plain","nodes":[{"id":"test","argv":["/usr/bin/true"],"deps":[]}]}
EOF
if PRAXIC_PARSL_SLURM=fixture /usr/bin/python3 -BS -m praxic_evidence.engines.parsl simple.json 2>limit; then
    exit 90
fi
"$1" -B -m praxic_evidence.engines.parsl simple.json
cp /tmp/plain/engine.json plain.json
/usr/bin/python3 -B "$2" "$1"
if /usr/bin/python3 -B "$2" "$1" --fail >failed.out 2>failed.err; then exit 91; fi
squeue --noheader > pending
ps -e -o comm= > after
"""


@unittest.skipUnless(PARSL and os.getenv("PRAXIC_SLURM_ROOT"), "requires Parsl and private Slurm")
class ParslSlurmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        cls.output = base / "session %j with spaces $(touch unexpected)"
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                FIXTURE / "local.py",
                "--session",
                cls.output,
                "--",
                "/bin/sh",
                "-eu",
                "-c",
                SESSION,
                "session",
                PARSL,
                FIXTURE / "parsl_diamond.py",
            ],
            check=False,
            env={**os.environ, "PYTHONPATH": str(REPO)},
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode:
            raise AssertionError(f"session failed ({result.returncode}): {result.stderr}")
        cls.cold, cls.warm = map(json.loads, result.stdout.splitlines())
        cls.store = Store(cls.output)

    def test_explicit_opt_in_and_release(self):
        self.assertIn("jobs=1", (self.output / "limit").read_text())
        plain = json.loads((self.output / "plain.json").read_bytes())
        self.assertNotEqual(plain["executor"], "htex")
        self.assertNotIn("slurm", plain)
        self.assertEqual((self.output / "pending").read_text(), "")
        self.assertCountEqual(
            (self.output / "before").read_text().splitlines(),
            (self.output / "after").read_text().splitlines(),
        )
        self.assertFalse(any(self.output.rglob("unexpected")))
        controller = (self.output / "slurm/slurmctld.log").read_text()
        self.assertEqual(controller.count("_slurm_rpc_submit_batch_job:"), 3)
        self.assertEqual(controller.count("_slurm_rpc_kill_job:"), 3)
        self.assertEqual(
            (self.output / "slurm/slurmd.log").read_text().count("Launching batch JobId="), 3
        )

    def test_new_parsl_tasks_and_scientific_reuse(self):
        self.assertEqual([self.cold["cache_hits"], self.warm["cache_hits"]], [0, 4])
        for key in ("job_id", "sluid", "name"):
            self.assertNotEqual(self.cold["allocation"][key], self.warm["allocation"][key])
        prior = {}
        for result in (self.cold, self.warm):
            self.assertEqual(result["result"], 35)
            attempt = Path(result["directory"])
            folder = attempt / "engine"
            report = inspect_run(self.store, result["run"])
            self.assertEqual(receipts.check(self.store, report, attempt), 4)
            engine = json.loads((folder / "engine.json").read_bytes())
            self.assertEqual(engine["executor"], "htex")
            job = engine["slurm"]
            self.assertEqual(job, result["allocation"])
            self.assertEqual(job["job_state"], ["CANCELLED"])
            self.assertEqual(job["signal"], 15)
            self.assertIn(
                f"JobId={job['job_id']} SLUID={job['sluid']}",
                (self.output / "slurm/slurmd.log").read_text(),
            )
            self.assertEqual({row["executor_id"] for row in engine["nodes"].values()}, {1, 2, 3, 4})
            plan = read_plan(attempt / "plan.json")
            log = (folder / engine["log"]).read_text()
            parsl_slurm.check(folder, plan, engine, log)
            self.assertIn("Tasks in state States.memo_done: 0", log)
            for name, row in report["nodes"].items():
                actual = engine["nodes"][name]
                self.assertEqual(actual["status"], "exec_done")
                self.assertEqual(actual["worker"]["job_id"], job["job_id"])
                self.assertEqual(actual["worker"]["affinity"], [min(os.sched_getaffinity(0))])
                self.assertEqual(row["allocation"]["affinity"], actual["worker"]["affinity"])
                self.assertEqual(row["allocation"]["hostname"], "praxic")
                self.assertEqual(row["execution"], prior.setdefault(name, row["execution"]))

    def test_failed_worker_preserves_allocation_and_blocks_join(self):
        records = [self.store.get(k) for k in self.store.ids()]
        (failure,) = (r for r in records if r["kind"] == "manager_failure")
        directory = Path(failure["attempt_dir"])
        log = (directory / "manager.log").read_text()
        self.assertIn("(left) failed", log)
        self.assertIn("(join) dep_fail", log)
        plan = read_plan(directory / "plan.json")
        released = {n.id for n in plan.nodes if (directory / f"{n.id}.id").exists()}
        self.assertEqual(released, {"right", "seed"})
        self.assertFalse((directory / "engine/engine.json").exists())
        [job] = json.loads((directory / "engine/slurm.json").read_bytes())["jobs"]
        self.assertEqual(job["job_state"], ["CANCELLED"])
        self.assertNotIn(job["job_id"], [d["allocation"]["job_id"] for d in (self.cold, self.warm)])
        self.assertEqual(
            [r["exit_code"] for r in records if r["kind"] == "execution" and r["exit_code"]], [17]
        )
        (worker,) = (directory / "engine").rglob("worker_0.log")
        self.assertEqual(worker.read_text().count("Received executor task "), 3)

    def test_reject_swapped_or_tampered_worker_evidence(self):
        attempt = Path(self.cold["directory"])
        folder = attempt / "engine"
        engine = json.loads((folder / "engine.json").read_bytes())
        plan = read_plan(attempt / "plan.json")
        log = (folder / engine["log"]).read_text()
        for field, value in (
            ("job_id", 99),
            ("rank", False),
            ("pool_id", "../.."),
            ("affinity", [0, 1]),
        ):
            altered = deepcopy(engine)
            altered["nodes"]["join"]["worker"][field] = value
            with self.subTest(field=field), self.assertRaises(Error):
                parsl_slurm.check(folder, plan, altered, log)
        altered = deepcopy(engine)
        altered["slurm"]["sluid"] = self.warm["allocation"]["sluid"]
        with self.assertRaisesRegex(Error, "controller"):
            parsl_slurm.check(folder, plan, altered, log)
        with self.assertRaisesRegex(Error, "launches"):
            parsl_slurm.check(folder, plan, engine, log.replace("executor id 1", "executor id 2"))
        with self.assertRaisesRegex(Error, "Missing Slurm allocation"):
            parsl_slurm.check(folder, plan, {"nodes": {"seed": {}}}, log)
        with self.assertRaisesRegex(Error, "launches"):
            parsl_slurm.check(folder, plan, engine, log.replace("try 0 launched", "try 1 launched"))
        other = read_plan(Path(self.warm["directory"]) / "plan.json")
        with self.assertRaisesRegex(Error, "worker evidence"):
            parsl_slurm.check(folder, other, engine, log)

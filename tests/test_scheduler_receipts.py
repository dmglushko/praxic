"""Check saved scheduler receipts offline, including retired managers and local Slurm runs."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from praxic_evidence.dispatch import ENGINES, RECORDED_ENGINES, inspect_run
from praxic_evidence.engines import (
    Node,
    Plan,
    nextflow_slurm,
    parsl_slurm,
    receipts,
    slurm_bridge,
    snakemake_slurm,
)
from praxic_evidence.store import Error, Store, canonical, parse

REPO = Path(__file__).resolve().parents[1]
ATTEMPTS = ("fresh", "cached", "duplicate")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def raw_check(engine, folder, plan, native):
    """The manager-specific raw file checks, which take the attempt folder explicitly."""
    slurm_bridge.validate(plan, native, folder=folder)
    if engine != "local":
        getattr(receipts, engine)(folder, plan, native)


class ControllerTests(unittest.TestCase):
    def test_require_exact_job_and_launch_inventory(self):
        session = Path(self.enterContext(tempfile.TemporaryDirectory()))
        logs = session / "slurm"
        logs.mkdir()
        (logs / "controller.conf").write_text("SLURM_VERSION = 25.11.4\nMinJobAge = 3600 sec\n")
        event = "JobId=3 SLUID=sEXAMPLE\n"
        submit = "_slurm_rpc_submit_batch_job: " + event
        launch = "Launching batch " + event
        for ns, nl in ((1, 1), (0, 1), (1, 0), (2, 1), (1, 2)):
            with self.subTest(submitted=ns, launched=nl):
                (logs / "slurmctld.log").write_text(submit * ns)
                (logs / "slurmd.log").write_text(launch * nl)
                if ns == nl == 1:
                    receipts.controller(session, [(3, "sEXAMPLE")])
                else:
                    with self.assertRaises(Error):
                        receipts.controller(session, [(3, "sEXAMPLE")])
        with self.assertRaises(Error):
            receipts.controller(session, [(3, "sOTHER")])

    def test_native_allocation_must_agree_with_the_worker_even_on_reuse(self):
        job = {
            "job_id": 12,
            "sluid": "sEXAMPLE",
            "cluster": "praxic",
            "partition": "local",
            "affinity": [0],
            "hostname": "praxic",
        }
        native = {"engine": "snakemake", "slurm": {}, "nodes": {"one": {"slurm": job}}}
        allocated = {
            "affinity": [0],
            "hostname": "praxic",
            "slurm": {"job_id": 12, "partition": "local", "cluster": "praxic"},
        }
        rows = {"one": {"allocation": allocated, "facts": {"slurm": {"job_id": 4}}}}
        receipts.check_workers(native, rows, list(allocated))
        for path, value in (
            ("job_id", 4),
            ("job_id", True),
            ("partition", "batch"),
            ("cluster", "other"),
            ("hostname", "other"),
            ("affinity", [False]),
            ("affinity", [1]),
        ):
            with self.subTest(field=path), self.assertRaises(Error):
                altered = deepcopy(rows)
                facts = altered["one"]["allocation"]
                (facts if path in facts else facts["slurm"])[path] = value
                receipts.check_workers(native, altered, list(allocated))


class PortableReceiptTests(unittest.TestCase):
    def test_checks_import_no_workflow_manager(self):
        code = (
            "import importlib.util, sys\n"
            "from praxic_evidence.engines import receipts\n"
            "print(sorted(m for m in sys.modules if m.split('.')[0] in sys.argv[1:]))\n"
            "print([n for n in sys.argv[1:] if importlib.util.find_spec("
            "'praxic_evidence.engines.' + n)])\n"
        )
        managers = ("parsl", "snakemake", "redun", "aiida", "nextflow", "poisson_runner")
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-c", code, *managers, "poisson", "local"],
            check=True,
            cwd=REPO,
            env={"PYTHONPATH": str(REPO)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            result.stdout.splitlines(),
            ["[]", str([m for m in (*managers, "poisson") if m in ENGINES])],
        )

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
            modified = deepcopy(native)
            item = modified["nodes"]["b"]["slurm"]
            *path, field = key.split(".")
            for part in path:
                item = item[part]
            item[field] = value
            with self.subTest(key=key, value=value), self.assertRaises(Error):
                slurm_bridge.validate(plan, modified)
        row["job_id"] = row["worker"]["job_id"] = 1
        with self.assertRaisesRegex(Error, "Repeated Slurm job_id"):
            slurm_bridge.validate(plan, native)

    def test_local_inventories_need_no_scheduler_files(self):
        self.assertEqual(parsl_slurm.sources({"nodes": {"x": {"task_id": 0}}}), [])
        for extra in ({"executor": "htex"}, {"slurm": {}}):
            with self.subTest(extra=extra), self.assertRaises(Error):
                parsl_slurm.sources({"nodes": {"x": {"task_id": 0}}} | extra)
        local = {"nodes": {"a": {}}}
        snakemake_slurm.validate_inventory(local)
        self.assertEqual(snakemake_slurm.sources(local), [])
        for native in (
            {"nodes": {"a": {"slurm": {}}}},
            {**local, "slurm": {}},
        ):
            with self.subTest(native=native), self.assertRaises(Error):
                snakemake_slurm.validate_inventory(native)
        with self.assertRaises(Error):
            snakemake_slurm.sources({"slurm": {}, "logs": ["../outside"]})
        native = {"nodes": {"a": {"native_id": "42"}}}
        nextflow_slurm.validate(native)
        for changed in (
            {**native, "executor": "slurm"},
            {**native, "slurm": {"version": "25.11.4", "jobs": {}}},
            {"nodes": {"a": {"native_id": "42", "queue": "local"}}},
        ):
            with self.subTest(changed=changed), self.assertRaises(Error):
                nextflow_slurm.validate(changed)

    def test_snakemake_receipt_must_match_command_and_parent_bytes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "receipts").mkdir()
        a = Node("a", ("/bin/true",))
        b = Node("b", ("/bin/true", "second"), ("a",))
        plan = Plan(root, 1, (a, b))
        engine = {"nodes": {}}
        for jobid, node in enumerate(plan.nodes, 1):
            path = f"receipts/{node.id}.json"
            record = {
                "jobid": jobid,
                "rule": f"praxic_{node.id}",
                "returncode": 0,
                "argv_sha256": sha256(json.dumps(node.argv, separators=(",", ":")).encode()),
                "inputs": {f"receipts/{p}.json": engine["nodes"][p]["sha256"] for p in node.deps},
            }
            raw = json.dumps(record).encode()
            (root / path).write_bytes(raw)
            engine["nodes"][node.id] = {
                "jobid": jobid,
                "rule": record["rule"],
                "receipt": path,
                "sha256": sha256(raw),
            }
        receipts.snakemake(root, plan, engine)
        second = root / "receipts/b.json"
        saved = json.loads(second.read_bytes())
        for invalid in (
            {"jobid": 1},
            {"returncode": False},
            {"returncode": 23},
            {"inputs": {}},
            {"slurm": {}},
        ):
            raw = json.dumps(saved | invalid).encode()
            second.write_bytes(raw)
            changed = deepcopy(engine)
            changed["nodes"]["b"]["sha256"] = sha256(raw)
            with self.subTest(invalid=invalid), self.assertRaises(Error):
                receipts.snakemake(root, plan, changed)
        second.write_bytes(json.dumps(saved).encode())
        with self.assertRaises(Error):
            receipts.snakemake(root, Plan(root, 1, (a, Node("b", ("/bin/true",), ("a",)))), engine)
        first = root / "receipts/a.json"
        first.write_bytes(first.read_bytes() + b"\n")
        with self.assertRaises(Error):
            receipts.snakemake(root, plan, engine)


@unittest.skipUnless(os.getenv("PRAXIC_SLURM_TRIALS"), "requires saved task-level Slurm trials")
class SavedSlurmTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.environ["PRAXIC_SLURM_TRIALS"])

    def test_all_raw_receipts_and_allocations_after_controller_shutdown(self):
        for engine in RECORDED_ENGINES:
            with self.subTest(engine=engine):
                root = self.base / engine
                store = Store(root / "study")
                rows = parse((root / "report.json").read_bytes())["runs"]
                jobs = []
                first = None
                for mode in ATTEMPTS:
                    saved = rows[mode]
                    report = inspect_run(store, saved["id"])
                    run = store.get(saved["id"])
                    path = Path(parse(store.blob(run["plan"]))["run_dir"])
                    self.assertEqual(receipts.check(store, report, path.parent), saved["edges"])
                    projection = parse(store.blob(run["receipts"]))["slurm"]
                    self.assertEqual(projection["tasks"], saved["slurm"])
                    scheduled = {(x["job_id"], x["sluid"]) for x in saved["slurm"].values()}
                    self.assertEqual(len(scheduled), 1 if engine == "parsl" else 9)
                    jobs.extend(scheduled)
                    executions = {}
                    for name, row in report["nodes"].items():
                        self.assertTrue(row[mode])
                        self.assertEqual(row["elapsed_ns"] is not None, mode == "fresh")
                        assignment = row["allocation"]["slurm"]
                        self.assertEqual(assignment["job_id"], saved["slurm"][name]["job_id"])
                        executions[name] = (row["worker"], row["execution"], row["facts"])
                    if first is None:
                        first = executions
                    self.assertEqual(executions, first)
                receipts.controller(root / "session", jobs)

    def test_disagreeing_controller_metadata_and_inventories_are_rejected(self):
        for engine in RECORDED_ENGINES:
            with self.subTest(engine=engine):
                root = self.base / engine
                store = Store(root / "study")
                rid = parse((root / "report.json").read_bytes())["runs"]["fresh"]["id"]
                run = store.get(rid)
                sub = store.get(run["submission"])
                raw = store.blob(run["native"])
                native = receipts.inventory(raw, sub)
                node = native["nodes"]["p2_solve_native"]
                if engine == "parsl":
                    allocation = native["slurm"]
                elif engine == "nextflow":
                    allocation = native["slurm"]["jobs"][node["native_id"]]
                else:
                    allocation = node["slurm"]
                allocation["sluid"] = "sEXAMPLE000000"
                with self.assertRaises(Error):
                    receipts.verify(store, run, sub, native)
                if engine == "aiida":
                    original = receipts.inventory(raw, sub)
                    for key, value in (
                        ("cpus", True),
                        ("restart_cnt", False),
                        ("signal", 15),
                        ("job_state", ["FAILED"]),
                        ("sluid", ""),
                        ("worker", None),
                    ):
                        changed = deepcopy(original)
                        changed["nodes"]["p2_solve_native"]["slurm"][key] = value
                        with self.subTest(key=key), self.assertRaises(Error):
                            receipts.inventory(canonical(changed), sub)
                    path = Path(parse(store.blob(run["plan"]))["run_dir"])
                    with self.assertRaisesRegex(Error, "archive and Slurm"):
                        receipts.aiida(path, receipts.parse_plan(store.blob(run["plan"])), native)
                    del native["scheduler"]
                    with self.assertRaises(Error):
                        receipts.inventory(json.dumps(native), sub)

    def test_relocated_raw_files_still_pass_until_a_controller_record_changes(self):
        for engine in RECORDED_ENGINES:
            with self.subTest(engine=engine):
                root = self.base / engine
                store = Store(root / "study")
                rid = parse((root / "report.json").read_bytes())["runs"]["fresh"]["id"]
                run = store.get(rid)
                native = receipts.inventory(store.blob(run["native"]), store.get(run["submission"]))
                plan = receipts.parse_plan(store.blob(run["plan"]))
                folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "engine"
                shutil.copytree(plan.run_dir, folder, symlinks=True)

                raw_check(engine, folder, plan, native)
                if engine == "aiida":
                    continue  # The archive is compressed. See the native test above.
                name, job = next(iter(receipts.allocations(native).items()))
                bridged = "slurm_bridge" in native
                path = folder / (f"slurm/{name}/scontrol.json" if bridged else "slurm.json")
                text = path.read_text()
                self.assertIn(job["sluid"], text)
                path.chmod(0o600)
                path.write_text(text.replace(job["sluid"], "sZZZZZZZZZZZZZ"))
                with self.assertRaises(ValueError):
                    raw_check(engine, folder, plan, native)

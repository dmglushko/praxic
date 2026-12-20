"""Scientific consumers reopen native evidence after the worker directory is gone."""

import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import bindings, dispatch, tables
from praxic_evidence.graph import View
from praxic_evidence.inspection import EvidenceView
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Task, WorkerClass, prepare
from praxic_evidence.science import Science
from praxic_evidence.store import METADATA, Error, Store, canonical

CPU = WorkerClass("cpu", 1, 256)
DETAILS = {"text": "Trial reading", "scope": "test"}
BRANCH = """
from praxic_evidence.pool import Task

def expand(task, outputs):
    step = {
        "name": "copy",
        "argv": ["/bin/cp", "data", "reading.json"],
        "inputs": {"data": {"step": task.id, "output": "out"}},
        "outputs": ["reading.json"],
    }
    return [Task("first", step), Task("second", step)]
"""


def revise(store, record, **changes):
    fields = {k: v for k, v in record.items() if k not in METADATA}
    return store.add(record["kind"], record["study"], fields | changes, parents=record["parents"])


class NativeScience(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Store(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.archive.init()
        cls.cpus = sorted(os.sched_getaffinity(0))[:2]
        reuse = {"*": {"mode": "content"}}
        recorded = Policy(placement={"cpus": cls.cpus}, record=["architecture"])
        policies = {
            "cold": recorded.override(reuse=reuse),
            "warm": Policy(reuse=reuse, record=[]),
            "again": Policy(reuse=reuse, record=[]),
            "fresh": recorded,
        }
        cls.saved = {}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "number").write_text('{"score":7}')
            (root / "branch.py").write_text(BRANCH)
            step = {
                "name": "input",
                "argv": ["/bin/cp", "number", "out"],
                "files": ["number"],
                "outputs": ["out"],
            }
            for name, policy in policies.items():
                pool = prepare(
                    cls.archive,
                    "trial",
                    name,
                    [Task("seed", step, expand=True)],
                    cwd=root,
                    directory=root / name,
                    classes=[CPU],
                    allocation_limit=3 if name == "warm" else 1,
                    policy=policy,
                    expand=root / "branch.py",
                )
                pool.run_local(["cpu"])
                cls.saved[name] = pool.publish(cls.archive)
        cls.runs = {name: report["id"] for name, report in cls.saved.items()}
        cold = cls.saved["cold"]["nodes"]
        cls.producer, cls.alias = sorted(("first", "second"), key=lambda k: cold[k]["cached"])

    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(self.archive.path, self.store.path)
        self.science = Science(self.store, study="review")

    def compare(self, names, node, **options):
        return self.science.compare_runs(
            [self.runs[key] for key in names],
            node=node,
            policy=Policy(comparison=options),
            **DETAILS,
        )

    def test_file_provenance_and_json_results_share_original_occurrence(self):
        g = self.science
        opts = {"node": self.alias, "output": "reading.json", **DETAILS}
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            files = {k: g.file_result(run=run, **opts) for k, run in self.runs.items()}
            experiment = g.from_runs(list(self.runs.values()), **opts)
            reading = g.result(experiment, self.runs["warm"], "score")
            self.assertEqual(g[reading]["value"], 7)
            self.assertEqual(g.read_file(files["warm"]), b'{"score":7}')
            info = bindings.provenance(g, files["warm"])
            self.assertTrue(info["workflow"]["verified"])
            self.assertEqual(info["workflow"]["name"], "warm")
            self.assertEqual(info["workflow"]["origin"], "seed")
            self.assertEqual(info["workflow"]["task_attempts"], [])
            self.assertEqual(info["original_producer"]["name"], "cold")
            self.assertEqual(info["original_producer"]["node"], self.producer)
            producer = self.saved["cold"]["nodes"][self.producer]
            self.assertEqual(info["occurrence"]["producer"], producer["execution"])
            self.assertIn(producer["worker"], g.trace(reading)["records"])
            with self.store.verified(View(self.store).snapshot) as checked:
                self.assertEqual(Science(checked).status(reading)["status"], "available")
        bindings.discredit(g, files["cold"], reason="Unreliable acquisition")
        self.assertEqual(g.status(files["warm"])["status"], "unavailable")
        self.assertEqual(g.status(reading)["status"], "unavailable")
        self.assertEqual(g.status(files["fresh"])["status"], "available")

    def test_timing_and_placement_follow_actual_producer(self):
        g = self.science
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            fresh = self.compare(
                ["cold", "fresh"],
                self.producer,
                repetitions=2,
                match=["placement.cpus", "placement.allocation_limit", "manager"],
            )
            self.assertEqual(g.manifest(fresh)["metrics"][0]["eligible"], 1)
            mixed = self.compare(["cold", "warm"], self.producer)
            document = g.manifest(mixed)
            self.assertEqual(
                document["metrics"][0],
                {
                    "case_id": "comparison",
                    "eligible": 0,
                    "executions": 1,
                },
            )
            cold, warm = document["provenance"]["samples"]
            self.assertGreater(cold["elapsed_ns"], 0)
            self.assertIsNone(warm["elapsed_ns"])
            self.assertEqual(warm["execution"], cold["execution"])
            self.assertEqual(warm["placement"]["allocation_limit"], 3)
            self.assertEqual(warm["facts"]["placement"], {"allocation_limit": 1, "cpus": self.cpus})
            self.assertNotIn("architecture", warm["allocation"])
            self.assertEqual(warm["facts"]["architecture"], cold["facts"]["architecture"])
            with self.assertRaises(Error):
                g.result(mixed, self.runs["warm"], "elapsed_ns")
            reused = self.compare(["cold", "warm"], self.alias, fresh=False)
            rows = g.manifest(reused)["metrics"]
            self.assertEqual(rows[0], {"case_id": "comparison", "eligible": 0, "executions": 1})
            self.assertFalse(any("elapsed_ns" in row for row in rows))

    def test_shared_producer_is_inspected_once_per_table_build(self):
        projection = {"comparison": asdict(Policy()), "node": self.alias, "measurement": "command"}
        runs = [self.runs["warm"], self.runs["again"]]
        cold = self.runs["cold"]
        with patch.object(dispatch, "inspect_run", wraps=dispatch.inspect_run) as inspect:
            table = tables.record(self.store, runs, projection=projection)
            self.assertCountEqual([c.args[1] for c in inspect.call_args_list], [*runs, cold])
            inspect.reset_mock()
            document = tables.read(self.store, table["id"])
            self.assertCountEqual([c.args[1] for c in inspect.call_args_list], [*runs, cold])
            samples = document["provenance"]["samples"]
            self.assertTrue(all(s["cached"] for s in samples))
            self.assertEqual(samples[0]["execution"], samples[1]["execution"])
            inspect.reset_mock()
            tables.record(self.store, [cold, *runs], projection=projection)
            self.assertCountEqual([c.args[1] for c in inspect.call_args_list], [*runs, cold])
        (self.store.path / "blobs" / self.store.get(cold)["native"]).unlink()
        with self.assertRaises(Error):
            tables.read(self.store, table["id"])

    def test_damaged_siblings_do_not_invalidate_a_verified_producer(self):
        projection = {"comparison": asdict(Policy()), "node": self.alias, "measurement": "command"}
        table = tables.record(self.store, [self.runs["warm"]], projection=projection)
        original = self.store.get(self.runs["cold"])
        damaged = self.store.put_blob(b"sibling")
        missing = self.store.put_blob(b"missing")
        siblings = [revise(self.store, original, native=key) for key in (damaged, missing)]
        blob = self.store.path / "blobs" / damaged
        blob.chmod(0o600)
        blob.write_bytes(b"corrupt")
        (self.store.path / "blobs" / missing).unlink()
        view = EvidenceView(self.store)
        related = view.related

        def lookup(kind, key):
            if kind == "manager_run" and key == original["submission"]:
                return [*siblings, original]
            return related(kind, key)

        with patch.object(view, "related", lookup):
            document = tables.read(view, table["id"])
        self.assertTrue(document["provenance"]["samples"][0]["cached"])
        self.assertFalse(view.failures)
        self.assertIn(original["native"], view.checked)

    def test_reject_swapped_sibling_and_fabricated_fresh_timing(self):
        record = self.store.get(self.runs["cold"])
        nodes = dict(record["nodes"])
        nodes["first"], nodes["second"] = nodes["second"], nodes["first"]
        wrong = revise(self.store, record, nodes=nodes)
        with self.assertRaises(Error):
            self.science.file_result(
                run=wrong["id"], node="first", output="reading.json", **DETAILS
            )
        exp = self.compare(["warm"], self.alias)
        table = self.store.get(self.science[exp]["table"])
        fake = tables.read(self.store, table["id"])
        fake["provenance"]["samples"][0].update(fresh=True, elapsed_ns=10)
        altered = revise(self.store, table, blob=self.store.put_blob(canonical(fake)))
        with self.assertRaises(Error):
            tables.read(self.store, altered["id"])
        # A cache hit still needs the originating pool's worker evidence for comparison.
        (self.store.path / "blobs" / record["native"]).unlink()
        with self.assertRaises(Error):
            self.compare(["warm"], self.alias)

    def test_failed_decision_excludes_the_completed_commands_timing_and_outputs(self):
        root = self.store.root
        branch = root / "decision.py"
        branch.write_text("def expand(task, outputs): raise ValueError('bad decision')")
        (root / "number").write_text('{"score":7}')
        step = {
            "name": "copy",
            "argv": ["/bin/cp", "number", "out"],
            "files": ["number"],
            "outputs": ["out"],
        }
        pool = prepare(
            self.store,
            "branch",
            "trial",
            [Task("input", step, expand=True)],
            cwd=root,
            directory=root / "failed",
            classes=[CPU],
            allocation_limit=1,
            expand=branch,
        )
        pool.run_local()
        report = pool.publish(self.store)
        node = report["nodes"]["input"]
        self.assertEqual(self.store.get(node["execution"])["status"], "succeeded")
        self.assertEqual(node["status"], "failed")
        self.assertFalse(node["fresh"])
        self.assertIsNone(node["elapsed_ns"])
        with self.assertRaisesRegex(Error, "successful task"):
            self.science.compare_runs([report["id"]], node="input", policy=Policy(), **DETAILS)
        with self.assertRaises(Error):
            self.science.file_result(run=report["id"], node="input", output="out", **DETAILS)
        with self.assertRaises(Error):
            self.science.from_runs([report["id"]], node="input", output="out", **DETAILS)

    def test_recovery_does_not_make_completed_branch_a_second_repetition(self):
        root = self.store.root
        marker = root / "once"
        script = (
            f"import os\nif not os.path.exists({str(marker)!r}):\n"
            f" open({str(marker)!r},'w').close()\n os.kill(os.getpid(),9)"
        )
        tasks = [
            Task("ok", {"name": "ok", "argv": ["/bin/true"]}),
            Task("lost", {"name": "lost", "argv": [sys.executable, "-c", script]}),
        ]
        pool = prepare(
            self.store,
            "retry",
            "first",
            tasks,
            cwd=root,
            directory=root / "retry",
            classes=[CPU],
            allocation_limit=1,
            failure_mode="continue_on_error",
        )
        pool.run_local()
        first = pool.publish(self.store)
        self.assertEqual(first["status"], "unknown_outcome")
        pool.retry("lost", reason="The interrupted process had no external effects")
        pool.run_local()
        second = pool.publish(self.store)
        self.assertEqual(second["status"], "succeeded")
        self.assertEqual(first["nodes"]["ok"]["execution"], second["nodes"]["ok"]["execution"])
        self.assertEqual(dispatch.inspect_run(self.store, first["id"])["status"], "unknown_outcome")
        with self.assertRaisesRegex(Error, "successful task"):
            self.science.compare_runs([first["id"]], node="lost", policy=Policy(), **DETAILS)
        with self.assertRaisesRegex(Error, "claimed fresh twice"):
            self.science.compare_runs(
                [first["id"], second["id"]],
                node="ok",
                policy=Policy(comparison={"repetitions": 2}),
                **DETAILS,
            )

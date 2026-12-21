"""Portable command graphs, scientific cache identity and evidence handoff."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.dispatch import Stage, inspect_run, prepare
from praxic_evidence.engines import read_plan, receipts
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.store import METADATA, Error, Store, canonical
from tests.record_damage import remove_record


class PolicyTests(unittest.TestCase):
    def test_require_known_facts_and_match_types(self):
        policy = Policy(reuse={"*": {"mode": "content", "match": ["cpu_model", "sw.blas"]}})
        facts = {"cpu_model": "A", "sw": {"blas": "abc"}}
        self.assertEqual(policy.decision("solve", facts)["cache"], "use")
        for missing in (None, {}, [], "", {"version": None}):
            facts["sw"]["blas"] = missing
            decision = policy.decision("solve", facts)
            self.assertEqual(decision["cache"], "off")
            self.assertEqual(decision["missing"], ["sw.blas"])
        readonly = Policy(reuse={"solve": {"mode": "read_only", "match": ["unknown"]}})
        with self.assertRaisesRegex(Error, "Missing required observations"):
            readonly.decision("solve", facts)

    def test_what_must_match_can_instead_vary(self):
        def sample(i, fact):
            return {"execution": str(i), "fresh": True, "facts": {"cpu": fact, "ranks": 1}}

        rows = [sample(i, f) for i, f in enumerate(["A", "A", "B", "B"])]
        fixed = Policy(comparison={"match": ["cpu"], "repetitions": 2})
        vary = Policy(comparison={"match": ["ranks"], "vary": ["cpu"], "repetitions": 2})
        self.assertTrue(fixed.compare(rows[:2])["eligible"])
        self.assertFalse(fixed.compare(rows)["eligible"])
        self.assertTrue(vary.compare(rows)["eligible"])
        self.assertFalse(vary.compare(rows[:-1])["eligible"])
        self.assertFalse(vary.compare(rows[:2])["eligible"])
        self.assertFalse(fixed.compare([rows[0]] * 2)["eligible"])
        self.assertFalse(fixed.compare([sample(0, None), sample(1, None)])["eligible"])
        self.assertFalse(fixed.compare([sample(0, 1), sample(1, True)])["eligible"])
        self.assertFalse(fixed.compare([{**rows[0], "fresh": False}, rows[1]])["eligible"])
        self.assertTrue(
            Policy(comparison={"fresh": False}).compare([{**rows[0], "fresh": False}])["eligible"]
        )

    def test_individual_soname(self):
        p = Policy(reuse={"*": {"mode": "content", "match": ["libraries.libblas.so.3"]}})
        facts = {"libraries": {"libblas.so.3": "abc", "other": "def"}}
        self.assertEqual(p.decision("solve", facts)["match"], {"libraries.libblas.so.3": "abc"})
        self.assertEqual(
            p.decision("solve", {"libraries": {"libblas.so.2": "abc"}})["cache"], "off"
        )

    def test_validate_policy(self):
        for args in (
            {"version": True},
            {"reuse": {"s": {"mode": "junk"}}},
            {"comparison": {"match": ["cpu"], "vary": ["cpu"]}},
            {"placement": {"cpus": [False]}},
            {"comparison": {"repetitions": 0}},
            {"comparison": {"typo": 1}},
            {"record": ["false"]},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                Policy(**args)
        with (
            patch("os.sched_getaffinity", return_value={1}),
            self.assertRaisesRegex(Error, "outside the allocation"),
        ):
            Policy(placement={"cpus": [2]}).observe()


def writer_stages(root):
    (root / "writer.py").write_text('open("out", "w").write("value")\n')
    return [
        Stage(
            "write",
            {
                "name": "make",
                "argv": [sys.executable, "-B", "writer.py"],
                "code": ["writer.py"],
                "outputs": ["out"],
            },
        ),
        Stage(
            "copy",
            {
                "name": "copy",
                "argv": ["/bin/cp", "data", "result"],
                "inputs": {"data": {"step": "write", "output": "out"}},
                "outputs": ["result"],
            },
        ),
    ]


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="work space ")))
        self.store = Store(self.root)
        self.store.init()
        self.source = self.root / "writer.py"
        self.nodes = writer_stages(self.root)
        self.policy = Policy(reuse={"*": {"mode": "content"}})

    def graph(self, name, policy=None, stages=None):
        return prepare(
            self.store,
            "test",
            name,
            self.nodes if stages is None else stages,
            cwd=self.root,
            engine="local",
            policy=policy or self.policy,
        )

    def test_stage_id_diagnostics(self):
        bad = replace(self.nodes[0], id="first-step")
        with self.assertRaises(Error) as caught:
            self.graph("bad", stages=[bad])
        self.assertIn("'first-step'", str(caught.exception))
        self.assertIn("[a-z][a-z0-9_]{0,62}", str(caught.exception))
        with self.assertRaisesRegex(Error, "Duplicate stage ID 'write'"):
            self.graph("bad", stages=[self.nodes[0]] * 2)
        self.assertEqual(self.store.ids(), [])

    def test_placement_keys_must_name_submitted_nodes(self):
        for placement in (
            {"nodes": {"write": [1]}},
            {"cpus": [0], "nodes": {"write": [1]}},
            {"cpus": [0], "nodes": {"missing": [0]}},
            {"cpus": [0], "nodes": {"copy": []}},
        ):
            with self.subTest(placement=placement), self.assertRaises(Error):
                self.graph("bad", replace(self.policy, placement=placement))
        self.assertEqual(self.store.ids(), [])

    def test_new_submissions_are_local_only(self):
        for engine in ("parsl", "poisson", "snakemake", "redun", "aiida", "nextflow", "unknown"):
            with self.subTest(engine=engine), self.assertRaises(Error):
                prepare(self.store, "test", "bad", self.nodes, cwd=self.root, engine=engine)
        self.assertEqual(self.store.ids(), [])
        self.assertFalse((self.root / "dispatch").exists())
        submission = prepare(self.store, "test", "local", self.nodes, cwd=self.root)
        self.assertEqual(submission.record["engine"], "local")
        with patch("subprocess.Popen") as launch, self.assertRaises(Error):
            replace(submission, record={**submission.record, "engine": "parsl"}).run()
        launch.assert_not_called()

    def test_default_limit_is_frozen_for_recovery(self):
        with patch("os.sched_getaffinity", return_value={2, 4, 6, 8, 10}):
            first = self.graph("auto")
        self.assertEqual(first.record["jobs"], 2)
        with patch("os.sched_getaffinity", return_value={2}):
            recovered = self.graph("auto")
            other = self.graph("other")
        self.assertEqual(first.record, recovered.record)
        self.assertEqual(read_plan(recovered.plan).jobs, 2)
        self.assertEqual(other.record["jobs"], 1)
        with self.assertRaisesRegex(Error, "different graph"):
            prepare(
                self.store, "test", "auto", self.nodes, cwd=self.root, policy=self.policy, jobs=1
            )

    def test_changed_submission_and_matching_plan_are_rejected_before_launch(self):
        submission = self.graph("altered")
        plan = json.loads(submission.plan.read_bytes())
        plan["jobs"] = submission.record["jobs"] = 5
        submission.plan.write_bytes(canonical(plan))
        with (
            patch("subprocess.Popen") as launch,
            self.assertRaisesRegex(Error, "Submission changed"),
        ):
            submission.run()
        launch.assert_not_called()
        self.assertNotEqual(self.store.get(submission.record["id"])["jobs"], 5)

    def test_changed_plan_is_rejected_before_launch(self):
        submission = self.graph("tamper")
        plan = json.loads(submission.plan.read_bytes())
        plan["nodes"][0]["argv"][4] = "raise SystemExit(0)"
        submission.plan.write_bytes(canonical(plan))
        with patch("subprocess.Popen") as launch, self.assertRaisesRegex(Error, "Worker command"):
            submission.run()
        launch.assert_not_called()
        kinds = [self.store.get(key)["kind"] for key in self.store.ids()]
        self.assertEqual(sorted(kinds), ["manager_failure", "submission"])

    @unittest.skipUnless(len(os.sched_getaffinity(0)) >= 2, "requires two logical CPUs")
    def test_masks_are_applied_on_the_worker_per_node(self):
        cpus = sorted(os.sched_getaffinity(0))[:2]
        masks = {"write": cpus[:1], "copy": cpus[1:]}
        policy = replace(self.policy, placement={"cpus": cpus, "nodes": masks})
        report = self.graph("masks", policy).run()
        for key, row in report["nodes"].items():
            self.assertEqual(row["facts"]["affinity"], masks[key])
            execution = self.store.get(row["execution"])
            self.assertGreater(execution["started_monotonic_ns"], 0)

    def test_validated_plan_accepts_only_graphs(self):
        path = self.root / "plan.json"
        node = {"id": "a", "argv": ["/bin/true"], "deps": []}
        data = {"version": 1, "jobs": 1, "nodes": [node], "run_dir": str(self.root)}
        for changes in (
            {"jobs": True},
            {"nodes": []},
            {"extra": True},
            {"run_dir": "."},
            {"nodes": [node, node]},
            {"nodes": [{**node, "deps": ["a"]}]},
            {"nodes": [{**node, "deps": ["missing"]}]},
            {"nodes": [{**node, "id": "../unsafe"}]},
            {"nodes": [{**node, "argv": ["relative"]}]},
        ):
            path.write_text(json.dumps({**data, **changes}))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read_plan(path)
        with self.assertRaisesRegex(Error, "earlier step"):
            self.graph("bad", stages=self.nodes[::-1])
        self.assertEqual(self.store.ids(), [])

    def test_native_task_values_are_required(self):
        sub = {"engine": "local", "dispatcher": {}, "stages": {"job": {"step": {}}}}
        for item in (None, {}, {"elapsed_ns": 0}, {"elapsed_ns": "1"}):
            raw = canonical({"engine": "local", "version": "1", "nodes": {"job": item}})
            with self.subTest(item=item), self.assertRaisesRegex(Error, "unsuccessful"):
                receipts.inventory(raw, sub)

        raw = canonical({"engine": "local", "version": "1", "nodes": {"other": {"elapsed_ns": 1}}})
        with self.assertRaisesRegex(Error, "task inventory"):
            receipts.inventory(raw, sub)

    def test_retired_manager_receipts_name_the_checking_revision(self):
        for engine in ("poisson", "parsl", "snakemake", "redun", "aiida", "nextflow"):
            sub = {"engine": engine, "stages": {"job": {"step": {}}}}
            raw = canonical({"engine": engine, "version": "1", "nodes": {"job": {}}})
            with self.subTest(engine=engine), self.assertRaisesRegex(Error, "d50d0d5") as caught:
                receipts.inventory(raw, sub)
            self.assertEqual(caught.exception.code, "archived_engine")
        sub = {"engine": "local", "stages": {"job": {"step": {}}}}
        with self.assertRaises(Error) as caught:
            receipts.inventory(canonical({"engine": "local", "version": "1", "nodes": {}}), sub)
        self.assertEqual(caught.exception.code, "archived_engine")

    def test_modified_helper_equal_bytes_and_explicit_reuse(self):
        one = self.graph("one").run()
        self.assertEqual(receipts.check(self.store, one, Path(one["directory"])), 1)
        with self.assertRaisesRegex(Error, "different graph"):
            self.graph("one", policy=Policy())
        self.source.write_text(self.source.read_text() + "# one edit\n")
        two = self.graph("two").run()
        self.assertTrue(all(v["fresh"] for v in two["nodes"].values()))
        self.assertNotEqual(one["nodes"]["copy"]["key"], two["nodes"]["copy"]["key"])
        bytes_only = Policy(reuse={"*": {"mode": "content", "upstream": "bytes"}})
        three = self.graph("three", bytes_only).run()
        self.source.write_text(self.source.read_text() + "# a second edit\n")
        four = self.graph("four", bytes_only).run()
        self.assertTrue(four["nodes"]["write"]["fresh"])
        self.assertEqual(four["nodes"]["copy"]["execution"], three["nodes"]["copy"]["execution"])
        self.assertTrue(four["nodes"]["copy"]["cached"])

    def test_failed_worker_never_releases_descendants(self):
        self.source.write_text("raise SystemExit(17)\n")
        with self.assertRaisesRegex(Error, "local exited"):
            self.graph("fail").run()
        records = [self.store.get(k) for k in self.store.ids()]
        self.assertEqual([r["step"] for r in records if r["kind"] == "request"], ["make"])
        self.assertEqual(len([r for r in records if r["kind"] == "manager_failure"]), 1)

    @unittest.skipUnless(
        hasattr(os, "sched_getaffinity") and len(os.sched_getaffinity(0)) >= 2,
        "requires two logical CPUs",
    )
    def test_live_worker_observations_are_distinct_from_producer_facts(self):
        cpus = sorted(os.sched_getaffinity(0))[:2]
        narrow = replace(self.policy, placement={"cpus": cpus[:1]})
        broad = replace(self.policy, placement={"cpus": cpus})
        self.graph("first", narrow, self.nodes[:1]).run()
        node = self.graph("second", broad, self.nodes[:1]).run()["nodes"]["write"]
        self.assertTrue(node["cached"])
        self.assertEqual(node["allocation"]["affinity"], cpus)
        self.assertEqual(node["facts"]["affinity"], cpus[:1])
        strict = replace(broad, reuse={"*": {"mode": "content", "match": ["affinity"]}})
        node = self.graph("third", strict, self.nodes[:1]).run()["nodes"]["write"]
        self.assertTrue(node["fresh"])
        self.assertEqual(node["facts"]["affinity"], cpus)


class SavedDispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="work space ")))
        cls.archive = Store(root)
        cls.archive.init()
        stages = writer_stages(root)
        policy = Policy(reuse={"*": {"mode": "content"}})

        def run(name):
            return prepare(cls.archive, "test", name, stages, cwd=root, policy=policy).run()

        cls.cold = run("cold")
        cls.duplicate = run("cold")
        cls.warm = run("warm")
        # A handoff carries only the saved evidence, with no live source or scheduler files.
        (root / "writer.py").unlink()
        shutil.rmtree(root / "dispatch")

    def setUp(self):
        # Each damage scenario gets its own database and blobs.
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(self.archive.path, self.store.path)

    def test_resume_reuse_and_handoff(self):
        cold, duplicate, warm = self.cold, self.duplicate, self.warm
        for key in ("write", "copy"):
            fresh = cold["nodes"][key]
            self.assertTrue(fresh["fresh"])
            self.assertTrue(warm["nodes"][key]["cached"])
            self.assertTrue(duplicate["nodes"][key]["duplicate"])
            for report in (warm, duplicate):
                node = report["nodes"][key]
                self.assertEqual(node["execution"], fresh["execution"])
                self.assertIsNone(node["elapsed_ns"])
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            self.assertEqual(inspect_run(self.store, warm["id"])["nodes"], warm["nodes"])
        artifact = self.store.get(cold["nodes"]["copy"]["outputs"]["result"])
        blob = self.store.path / "blobs" / artifact["blob"]
        blob.chmod(0o600)
        blob.write_bytes(b"bad")
        with self.assertRaises(Error):
            inspect_run(self.store, warm["id"])

    def test_reject_rehashed_native_edge_and_command(self):
        cold = self.cold
        run = self.store.get(cold["id"])

        def changed(field, data):
            fields = {k: v for k, v in run.items() if k not in METADATA}
            fields[field] = self.store.put_blob(canonical(data))
            altered = self.store.add("manager_run", run["study"], fields, parents=run["parents"])
            return inspect_run(self.store, altered["id"])

        saved = json.loads(self.store.blob(run["receipts"]))
        self.assertEqual(saved["tasks"]["copy"]["parents"], ["write"])
        saved["tasks"]["copy"]["parents"] = []
        with self.assertRaisesRegex(Error, "Saved native task evidence"):
            changed("receipts", saved)
        plan = json.loads(self.store.blob(run["plan"]))
        plan["nodes"][0]["argv"][4] = "print(0)"
        with self.assertRaisesRegex(Error, "Worker command changed"):
            changed("plan", plan)
        raw = json.loads(self.store.blob(run["native"]))
        raw["nodes"]["copy"] = None
        with self.assertRaisesRegex(Error, "unsuccessful"):
            changed("native", raw)
        self.assertEqual(cold["placement"]["effective_jobs"], min(2, len(os.sched_getaffinity(0))))
        self.assertEqual(cold["placement"]["peak_jobs"], 1)

    def test_retired_manager_run_is_counted_but_not_inspected(self):
        cold = self.cold
        run, sub = self.store.get(cold["id"]), self.store.get(cold["submission"])
        fields = {k: v for k, v in sub.items() if k not in METADATA}
        old = self.store.add(
            "submission", sub["study"], {**fields, "engine": "parsl"}, parents=sub["parents"]
        )
        fields = {k: v for k, v in run.items() if k not in METADATA}
        parents = [old["id"] if k == sub["id"] else k for k in run["parents"]]
        moved = self.store.add(
            "manager_run", run["study"], {**fields, "submission": old["id"]}, parents=parents
        )
        with self.assertRaisesRegex(Error, "d50d0d5") as caught:
            inspect_run(self.store, moved["id"])
        self.assertEqual(caught.exception.code, "archived_engine")
        self.assertEqual(inspect_run(self.store, cold["id"])["nodes"], cold["nodes"])
        notice = View(self.store).archived
        self.assertEqual(notice["records"], {"retired_manager_submission": 1})
        # Supplied engine names are counted, not echoed.
        self.assertNotIn("parsl", canonical(notice).decode())

    def test_identity_required_even_on_warm_reads(self):
        original, warm = self.cold, self.warm
        worker = original["nodes"]["write"]["worker"]
        self.assertEqual(warm["nodes"]["write"]["worker"], worker)
        remove_record(self.store, worker)
        for row in (original, warm):
            with self.assertRaises(Error):
                inspect_run(self.store, row["id"])

    def test_inconsistent_producer_records_are_rejected(self):
        node = self.cold["nodes"]["write"]
        original = self.store.get
        inconsistent = "Inconsistent successful execution"
        for field, changes, message in (
            ("execution", {"status": "failed"}, inconsistent),
            ("execution", {"exit_code": 9}, inconsistent),
            ("execution", {"exit_code": False}, inconsistent),
            ("execution", {"signal": 15}, inconsistent),
            ("execution", {"error": "aborted"}, inconsistent),
            ("worker", {"study": "other"}, "Worker identity"),
        ):

            def modified(key, target=node[field], changes=changes):
                return original(key) | changes if key == target else original(key)

            with (
                self.subTest(field=field, changes=changes),
                patch.object(self.store, "get", modified),
                self.assertRaisesRegex(Error, message),
            ):
                inspect_run(self.store, self.cold["id"])

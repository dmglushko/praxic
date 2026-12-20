"""Named pool bindings, refresh order, evidence replay and overlapping submissions."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch, flow_cache, tables
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Task, prepare
from praxic_evidence.science import Science
from praxic_evidence.store import METADATA, Error, Store, canonical, parse
from praxic_evidence.workflow import Workflow
from tests.record_damage import remove_record
from tests.test_native_pool import CPU, OK, task

NAMED = {"mode": "named", "cache_name": "reference"}
READ = {"mode": "read_only", "cache_name": "reference"}
REFRESH = {"mode": "refresh", "refresh_reason": "New calibration"}
REPLACE = {**REFRESH, "cache_name": "reference"}
NEW = 'open("out", "w").write("new")'


class NativeReuse(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def prepare(self, name, *tasks, rule=NAMED, policy=None, study="trial", **options):
        return prepare(
            self.store,
            study,
            name,
            tasks,
            cwd=self.root,
            directory=self.root / name,
            classes=[CPU],
            allocation_limit=1,
            policy=policy or Policy(reuse={"*": rule}),
            **options,
        )

    def finish(self, pool):
        pool.run_local()
        return pool.publish(self.store)

    def publish(self, name, *tasks, **options):
        return self.finish(self.prepare(name, *tasks, **options))["nodes"]

    def test_validate_rules_and_roundtrip(self):
        for rule in (
            {"mode": "named"},
            {**NAMED, "cache_name": "  "},
            {**NAMED, "mode": "fresh"},
            {**NAMED, "mode": "content"},
            {**NAMED, "refresh_reason": "wrong mode"},
            {"mode": "refresh"},
            {**REPLACE, "refresh_reason": " "},
            {**REPLACE, "cache_name": 1},
        ):
            with self.subTest(rule=rule), self.assertRaises(Error):
                Policy(reuse={"step": rule})
        policy = Policy(reuse={"a": NAMED, "b": REPLACE, "c": READ, "*": REFRESH})
        path = self.root / "policy.json"
        policy.save(path)
        self.assertEqual(Policy.load(path), policy)
        with self.assertRaisesRegex(Error, "native pool"):
            dispatch.validate([dispatch.Stage("a", task("a").step)], "local", policy, 1, 60)

    def test_missing_observations_strip_inapplicable_cache_metadata(self):
        for mode, rule in (("named", NAMED), ("refresh", REPLACE), ("content", REFRESH)):
            with self.subTest(mode=mode):
                policy = Policy(record=[], reuse={"*": {**rule, "match": ["hostname"]}})
                row = self.publish(mode, task("a"), policy=policy)["a"]
                req = self.store.get(row["request"])
                self.assertEqual(req["cache"], "off")
                self.assertNotIn("cache_name", req)
                self.assertNotIn("refresh_reason", req)
                self.assertEqual(row["decision"]["missing"], ["hostname"])
                self.assertTrue(row["fresh"])
                self.assertIsNone(row["binding"])

    def test_named_hit_discloses_drift_and_downstream_follows_actual_producer(self):
        policy = Policy(reuse={"a": NAMED, "b": {"mode": "content"}})
        b = task("b", deps=["a"])
        cold = self.publish("cold", task("a"), b, policy=policy)
        warm = self.publish("warm", task("a", NEW), b, policy=policy)
        a = warm["a"]
        self.assertEqual(a["producer_key"], cold["a"]["key"])
        self.assertNotEqual(a["key"], a["producer_key"])
        self.assertEqual(a["drift"], ["argv"])
        self.assertEqual(self.store.get(a["hit"])["drift"], ["argv"])
        self.assertIsNone(a["elapsed_ns"])
        self.assertEqual(a["attempts"], [])
        self.assertEqual(warm["b"]["execution"], cold["b"]["execution"])
        self.assertTrue(warm["b"]["cached"])
        revised = self.publish(
            "refresh",
            task("a", NEW),
            b,
            policy=policy.override(reuse={**policy.reuse, "a": REPLACE}),
        )
        self.assertTrue(revised["b"]["fresh"])
        self.assertEqual(revised["a"]["key"], a["key"])
        self.assertEqual(self.store.get(revised["a"]["binding"])["supersedes"], a["binding"])

    def test_same_pool_named_slots_are_independent_of_content_and_studies(self):
        policy = Policy(reuse={"*": NAMED, "x": {"mode": "content"}})
        nodes = self.publish("mixed", task("a"), task("b", NEW), task("x"), policy=policy)
        self.assertEqual(nodes["a"]["execution"], nodes["b"]["execution"])
        self.assertEqual(sorted(len(nodes[k]["attempts"]) for k in ("a", "b")), [0, 1])
        self.assertEqual(sum(bool(n["drift"]) for n in nodes.values()), 1)
        self.assertTrue(nodes["x"]["fresh"])
        self.assertEqual(len(flow_cache.content_heads(View(self.store), "trial")), 1)
        miss = self.publish("other", task("a"), rule=READ, study="independent")["a"]
        self.assertEqual((miss["error"], miss["attempts"]), ("cache_miss", []))

    def test_output_mismatch_and_observation_policy_fail_before_launch(self):
        self.publish("cold", task("a"), policy=Policy(record=[], reuse={"*": NAMED}))
        changed = Task("a", {**task("a").step, "outputs": ["changed"]})
        different = self.publish("outputs", changed)["a"]
        required = {**READ, "match": ["architecture"]}
        missing = self.publish("missing", task("a"), rule=required)["a"]
        for row in (different, missing):
            self.assertEqual(row["error"], "cache_incompatible")
            self.assertFalse(row["attempts"])
        fresh = self.publish("renew", task("a"), rule=REPLACE)["a"]
        hit = self.publish("recorded", task("a"), rule=required)["a"]
        self.assertEqual(hit["execution"], fresh["execution"])
        self.assertTrue(hit["cached"])

    def test_failed_or_concurrent_refresh_does_not_overwrite_the_head(self):
        old = self.publish("old", task("a"))["a"]
        pinned = self.prepare("pinned", task("a"), rule=READ)
        delayed = self.prepare("delayed", task("a"), rule=REPLACE)
        delayed.run_local()
        winner = self.publish("winner", task("a", NEW), rule=REPLACE)["a"]
        binding = self.store.get(winner["binding"])
        self.assertEqual(binding["reason"], REPLACE["refresh_reason"])
        self.assertEqual(binding["supersedes"], old["binding"])
        self.assertEqual(self.store.get(winner["request"])["refresh_reason"], binding["reason"])
        self.assertEqual(self.finish(pinned)["nodes"]["a"]["execution"], old["execution"])
        late = delayed.publish(self.store)
        self.assertEqual(late["nodes"]["a"]["binding_scope"], "pool")
        self.assertEqual(late, delayed.publish(self.store))
        failed = self.publish("failed", task("a", "raise SystemExit(4)"), rule=REPLACE)["a"]
        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(failed["binding"])
        head = self.publish("head", task("a"), rule=READ)["a"]
        self.assertEqual(head["execution"], winner["execution"])

    def test_content_refresh_repeats_and_supersedes_in_execution_order(self):
        cold = self.publish("initial", task("a"), rule={"mode": "content"})["a"]
        # The scheduler breaks ties by ID. Plan order may differ from completion order.
        pool = self.prepare("repeat", task("z"), task("a"), rule=REFRESH)
        report = self.finish(pool)
        rows = report["nodes"]
        order = [e["task"] for e in pool._read().history if e["op"] == "finish"]
        self.assertEqual(len(order), 2)
        previous = cold["binding"]
        for name in order:
            self.assertTrue(rows[name]["fresh"])
            binding = self.store.get(rows[name]["binding"])
            self.assertEqual(binding["supersedes"], previous)
            self.assertEqual(binding["reason"], REFRESH["refresh_reason"])
            previous = binding["id"]
        self.assertEqual(pool.publish(self.store), report)
        warm = self.publish("head", task("a"), rule={"mode": "read_only"})["a"]
        self.assertEqual(warm["binding"], previous)

    def test_explicit_refresh_needs_the_prior_binding_but_never_reads_its_output(self):
        cold = self.publish("cold", task("seed"))["seed"]
        sha = self.store.get(cold["outputs"]["out"])["blob"]
        (self.store.path / "blobs" / sha).unlink()
        with self.assertRaises(Error):
            self.prepare("unusable", task("reader"), rule=READ)
        changed = self.publish("replacement", task("seed", NEW), rule=REPLACE)["seed"]
        self.assertTrue(changed["fresh"])
        self.assertEqual(self.store.get(changed["binding"])["supersedes"], cold["binding"])
        warm = self.publish("warm", task("reader"), rule=READ)["reader"]
        self.assertEqual(warm["execution"], changed["execution"])

    def test_content_refresh_only_pins_relevant_native_heads(self):
        workflow = Workflow(self.store, "trial", "ordered", cwd=self.root)
        workflow.step(**task("ordered").step, cache="use")
        code = self.root / "source.py"
        code.write_text("# old source")
        cold = self.publish(
            "old",
            task("old"),
            task("reader", NEW),
            task("unrelated", OK + "\n"),
            Task("changed", {**task("changed").step, "code": ["source.py"]}),
            rule={"mode": "content"},
        )
        code.write_text("# updated source")
        before, reader = cold["old"], cold["reader"]
        sha = self.store.get(before["outputs"]["out"])["blob"]
        (self.store.path / "blobs" / sha).unlink()
        pool = self.prepare(
            "new",
            task("replace"),
            task("reader", NEW),
            Task("changed", {**task("changed").step, "code": ["source.py"]}),
            policy=Policy(reuse={"*": REFRESH, "reader": {"mode": "read_only"}}),
        )
        cache = pool.manifest["cache"]
        self.assertEqual(set(cache), {before["key"], reader["key"]})
        self.assertEqual(
            cache[before["key"]],
            {"source": {"binding": before["binding"]}, "refresh_only": True, "outputs": {}},
        )
        self.assertIn("out", cache[reader["key"]]["outputs"])
        nodes = self.finish(pool)["nodes"]
        self.assertEqual(nodes["reader"]["execution"], reader["execution"])
        self.assertEqual(
            self.store.get(nodes["replace"]["binding"])["supersedes"], before["binding"]
        )

    def test_content_refresh_keeps_a_dynamic_branch_of_the_same_program(self):
        branch = self.root / "expand.py"
        branch.write_text(
            "from praxic_evidence.pool import Task\n"
            "def expand(task, outputs):\n"
            f"    return [Task('child', {task('derive', NEW).step!r})]\n"
        )
        seed = task("seed", expand=True)
        cold = self.publish("old", seed, rule={"mode": "content"}, expand=branch)
        self.publish("other", task("unrelated", OK + "\n"), rule={"mode": "content"})
        policy = Policy(reuse={"seed": {"mode": "fresh"}, "*": REFRESH})
        pool = self.prepare("again", seed, policy=policy, expand=branch)
        self.assertEqual(list(pool.manifest["cache"]), [cold["child"]["key"]])
        child = self.finish(pool)["nodes"]["child"]
        binding = self.store.get(child["binding"])
        self.assertEqual(binding["supersedes"], cold["child"]["binding"])

    def test_named_hits_between_ordered_workflows_and_pools(self):
        workflow = Workflow(self.store, "trial", "ordered", cwd=self.root)
        first = workflow.step(**task("first").step, cache="use", cache_name="reference")
        pooled = self.publish("pool", task("a", NEW), rule=READ)["a"]
        self.assertEqual(first["execution"], pooled["execution"])
        self.assertIn("environment", pooled["drift"])
        second = self.publish("new", task("a", NEW), rule=REPLACE)["a"]
        result = workflow.step(**task("second").step, cache="read_only", cache_name="reference")
        self.assertEqual(second["execution"], result["execution"])

    def test_compare_ordered_named_hit_without_inventing_a_manager_or_timing(self):
        workflow = Workflow(self.store, "trial", "ordered", cwd=self.root)
        conditions = {"variant": "original", "declared": {"variant": "nested"}}
        first = workflow.step(
            **task("first").step,
            cache="use",
            cache_name="reference",
            conditions=conditions,
            observed={
                "architecture": "original",
                "placement.cpus": [9],
                "manager": "fake",
                "elapsed_ns": 10,
            },
        )
        original = self.store.get(first["request"])
        pool = self.prepare("reader", task("a", NEW), rule=READ)
        report = self.finish(pool)
        shutil.rmtree(pool.directory)
        self.publish("refresh", task("a", NEW), rule=REPLACE)
        science = Science(self.store, study="review")

        def compare(**criteria):
            experiment = science.compare_runs(
                [report["id"]],
                node="a",
                policy=Policy(comparison=criteria),
                text="Review the original execution",
                scope="trial",
            )
            return self.store.get(science[experiment]["table"]), science.manifest(experiment)

        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            table, doc = compare(fresh=False, match=["conditions.variant", "architecture"])
            self.assertEqual(doc["metrics"][0]["eligible"], 1)
            self.assertNotIn("elapsed_ns", doc["metrics"][1])
            sample = doc["provenance"]["samples"][0]
            self.assertTrue(sample["cached"])
            self.assertFalse(sample["fresh"])
            self.assertIsNone(sample["elapsed_ns"])
            self.assertIsNone(sample["producer_submission"])
            self.assertEqual(sample["producer_workflow"], original["workflow"])
            self.assertEqual(sample["producer_step"], "first")
            self.assertEqual(sample["producer_result"], first["result"])
            self.assertEqual(sample["execution"], first["execution"])
            self.assertEqual(sample["producer"], first["request"])
            self.assertEqual(sample["facts"]["conditions"], conditions)
            self.assertEqual(sample["facts"]["architecture"], "original")
            self.assertEqual(sample["facts"]["argv"], original["argv"])
            self.assertNotIn("elapsed_ns", sample["facts"])
            for key in ("manager", "manager_version", "placement", "timer", "upstream"):
                self.assertIsNone(sample["facts"][key])
            self.assertIn(original["workflow"], table["parents"])
            self.assertIn(first["result"], table["parents"])
            self.assertEqual(compare()[1]["metrics"][0]["eligible"], 0)
            self.assertEqual(
                compare(fresh=False, match=["placement.cpus"])[1]["metrics"][0]["eligible"], 0
            )
            remove_record(self.store, first["result"])
            with self.assertRaises(Error):
                tables.read(self.store, table["id"])

    def test_refresh_after_cross_pool_reuse_replaces_the_shared_binding(self):
        sharing = self.root / "shared"
        content = {"mode": "content"}
        owner = self.prepare("producer", task("seed"), rule=content, sharing=sharing)
        branch = self.root / "again.py"
        branch.write_text(
            "from praxic_evidence.pool import Task\n"
            "def expand(task, outputs):\n"
            "    return [Task('repeat', {**task.step, 'name': 'replace'})]\n"
        )
        follower = self.prepare(
            "follower",
            task("read", expand=True),
            policy=Policy(reuse={"read": content, "replace": REFRESH}),
            sharing=sharing,
            expand=branch,
        )
        owner.run_local()
        report = self.finish(follower)
        read, repeat = (report["nodes"][k] for k in ("read", "repeat"))
        self.assertTrue(read["cached"])
        self.assertTrue(repeat["fresh"])
        self.assertEqual(read["key"], repeat["key"])
        self.assertEqual(self.store.get(repeat["binding"])["supersedes"], read["binding"])
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
        head = self.publish("current", task("a"), rule={"mode": "read_only"})["a"]
        self.assertEqual(head["execution"], repeat["execution"])

    def test_private_producer_requires_a_matching_shared_claim_and_group(self):
        content = {"mode": "content"}
        options = {"rule": content, "sharing": self.root / "shared"}
        owner = self.prepare("producer", task("seed"), **options)
        follower = self.prepare("follower", task("a"), **options)
        other = self.publish("other", task("x"), rule=content, sharing=self.root / "unrelated")["x"]
        owner.run_local()
        report = self.finish(follower)
        producer = owner.publish(self.store)["nodes"]["seed"]
        hit = report["nodes"]["a"]
        self.assertEqual(producer["binding_scope"], "pool")
        self.assertTrue(hit["cached"])
        self.assertEqual(hit["execution"], producer["execution"])
        self.assertNotEqual(producer["execution"], other["execution"])
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
        public = self.publish("current", task("a"), rule={"mode": "read_only"})["a"]
        self.assertEqual(public["execution"], other["execution"])
        binding = self.store.get(hit["binding"])
        match = {"binding": binding, "drift": [], "artifacts": binding["artifacts"]}
        shared = follower.collect()["tasks"]["a"]["reuse"]["source"]["shared"]
        for request, source in (
            (hit, None),
            (hit, {**shared, "token": "0" * 32}),
            (other, shared),
            (public, shared),
        ):
            with self.subTest(pool=request["request"], claim=source):
                req = self.store.get(request["request"])
                with self.assertRaises(Error):
                    flow_cache.hit(self.store, req, match, shared=source)
                with self.assertRaises(Error):
                    flow_cache.verify_pool(
                        self.store, "trial", binding, hit["key"], pool=req["pool"], shared=source
                    )

    def test_dynamic_hit_and_offline_drift_checks(self):
        old = self.publish("old", task("old"))["old"]
        branch = self.root / "branch.py"
        branch.write_text(
            "from praxic_evidence.pool import Task\n"
            "def expand(task, outputs):\n"
            "    return [Task('child', {'name': 'derive', 'argv': ['/bin/false'], "
            "'outputs': ['out']})]\n"
        )
        pool = self.prepare(
            "dynamic",
            task("seed", OK, expand=True),
            policy=Policy(reuse={"derive": READ}),
            expand=branch,
            runtimes=["/bin/false"],
        )
        report = self.finish(pool)
        child = report["nodes"]["child"]
        self.assertEqual(child["execution"], old["execution"])
        self.assertIn("executable", child["drift"])
        shutil.rmtree(pool.directory)
        run = self.store.get(report["id"])
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            self.assertEqual(dispatch.inspect_run(self.store, run["id"]), report)
            for change in ({"drift": []}, {"producer_key": child["key"]}):
                receipt = parse(self.store.blob(run["native"]))
                reuse = next(e for e in receipt["events"] if e["op"] == "reuse")
                reuse.update(change)
                fields = {k: v for k, v in run.items() if k not in METADATA}
                fields["native"] = self.store.put_blob(canonical(receipt))
                fake = self.store.add("manager_run", run["study"], fields, parents=run["parents"])
                with self.assertRaises(Error) as caught:
                    dispatch.inspect_run(self.store, fake["id"])
                self.assertEqual(caught.exception.code, "corrupt")

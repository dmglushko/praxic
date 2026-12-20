"""Run the unchanged live workload and inspect the requests behind its shared stage."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.workflow_evaluation import adapters, graphs, native_pool, suite
from examples.workflow_evaluation.native import NativeAdapter
from praxic_evidence.graph import View
from praxic_evidence.pool import Pool, cli
from praxic_evidence.store import Store


class NativeEvaluation(unittest.TestCase):
    def test_trial_plan_and_independent_inventory_checker_on_a_single_worker(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Store(root)
        store.init()
        trial = root / "dynamic"
        native_pool.make(trial, probes=2, jobs=1, delay=1, walltime=60, rounds=2)
        expected, _, leaves = suite.dynamic_oracle(2)
        self.assertEqual(set(json.loads((trial / "expected.json").read_text())), set(expected))
        queue = trial / "queue"
        cli.run(store, "trial", "prepare", plan=trial / "plan.json", directory=queue)
        pool = Pool(queue)
        with self.assertRaisesRegex(ValueError, "Task inventory mismatch"):
            native_pool.check(trial)
        self.assertEqual(pool.run_local()["status"], "succeeded")
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected relaunch")):
            result = native_pool.check(trial)
        self.assertEqual(result["launches"], len(expected))
        self.assertEqual(result["leaves"], len(leaves))
        self.assertEqual(result["peak_allocations"], 1)

    @unittest.skipUnless(len(os.sched_getaffinity(0)) >= 2, "needs concurrent roots")
    def test_fail_fast_waits_for_a_slow_failure_commit(self):
        def slow_failure(name, parents, seed, delay, output, *, fail=False):
            return adapters.command(name, parents, seed, 400 if fail else delay, output, fail=fail)

        with patch("examples.workflow_evaluation.native.command", slow_failure):
            result = suite.evaluate_failures(NativeAdapter(), mode="fail_fast", delay=0)
        self.assertEqual(result["failed"], ["bad_root"])
        self.assertNotIn("good_child", result["completed"])

    def test_live_capabilities(self):
        report = suite.run_suite(NativeAdapter(), probes=2, jobs=2, delay=5)
        for name in (
            "static",
            "dynamic",
            "adaptive",
            "dedup",
            "resources",
            "fail_fast",
            "continue_on_error",
            "takeover",
        ):
            with self.subTest(name=name):
                needs_cpus = name == "resources" and len(os.sched_getaffinity(0)) < 4
                self.assertEqual(report[name]["status"], "unmeasured" if needs_cpus else "pass")

        self.assertEqual(report["dedup"]["launches"], 5)
        self.assertEqual(report["fail_fast"]["failed"], ["bad_root"])
        self.assertEqual(report["continue_on_error"]["completed"], ["good_child", "good_root"])
        self.assertEqual(report["takeover"]["journal_attempts"], 2)
        self.assertEqual(report["takeover"]["reported_attempts"], 2)
        self.assertEqual(report["takeover"]["succeeded"], 1)

    def test_each_branch_requested_shared_stage_and_only_one_attempt_ran(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal = graphs.install_payload(root)
            outputs = NativeAdapter().run_dedup(root, branches=3, jobs=3, delay=80)
            suite.verify_dedup(3, 3, outputs, graphs.read_journal(journal), 80)
            records = View(Store(root)).by_kind
            shared = {
                row["id"]
                for row in records["request"]
                if row["argv"] == adapters.command("shared", (), "0", 80, "out")
            }
            self.assertEqual(len(shared), 3)
            attempts = [a for a in records["attempt"] if a["request"] in shared]
            self.assertEqual(len(attempts), 1)
            reused = [h for h in records["cache_hit"] if h["request"] in shared]
            self.assertEqual(len(reused), 2)
            self.assertEqual({h["request"] for h in reused}, shared - {attempts[0]["request"]})
            self.assertEqual(len({h["execution"] for h in reused}), 1)

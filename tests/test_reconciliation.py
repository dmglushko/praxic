"""Reconcile trial receipts with the records visible to a fresh evaluator."""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence import benchmark, targets
from praxic_evidence.evaluate import Evaluator
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        script = self.root / "solver.py"
        script.write_text("import os, sys\nprint(sys.argv[1])\nsys.exit(os.path.exists('fail'))\n")
        methods = {
            method: {"argv": [sys.executable, "-S", str(script), method], "code": [str(script)]}
            for method in ("baseline", "candidate")
        }
        plan = self.root / "plan.json"
        plan.write_text(json.dumps({"cases": {"easy": methods}, "repetitions": 1, "factor": 2}))
        self.target = targets.target(self.store, "s", plan)["id"]
        self.receipts = []

    def approve(self):
        return targets.approve(self.store, "s", self.target, reason="Review plan")["id"]

    def trial(self, method, approval=None, retry_of=None):
        run = targets.trial(
            self.store,
            "s",
            self.target,
            method=method,
            case="easy",
            rep=1,
            approval=approval,
            retry_of=retry_of,
        )
        self.receipts.append(run["attempt"])
        return run

    def claim(self, approval):
        path = self.root / "receipts.json"
        path.write_text(
            json.dumps({"target": self.target, "attempts": self.receipts, "reuses": []})
        )
        log = benchmark.inventory(self.store, "s", self.target, path, source="trial receipts")
        return benchmark.compare(
            self.store, "s", self.target, approval=approval, inventory=log["id"]
        )["id"]

    def use(self, claim):
        return Evaluator(View(self.store)).use(claim)

    def assert_unknown(self, result, code):
        self.assertEqual(result["status"], "unknown", result)
        self.assertIn(code, {issue["code"] for issue in result["issues"]})

    def test_approval_after_first_request_is_post_hoc(self):
        self.trial("baseline")
        approval = self.approve()
        self.trial("candidate", approval)
        result = self.use(self.claim(approval))
        self.assertEqual(result["coverage"], "matched")
        self.assertEqual(result["approval_status"], "post_hoc")
        self.assert_unknown(result, "approval_required")

    def test_earlier_approval_missing_from_one_request_has_unknown_order(self):
        approval = self.approve()
        self.trial("baseline", approval)
        self.trial("candidate")
        result = self.use(self.claim(approval))
        self.assertEqual(result["coverage"], "matched")
        self.assertEqual(result["approval_status"], "unknown")
        self.assert_unknown(result, "approval_required")

    def test_direct_retry_needs_explicit_exclusion_of_failure(self):
        approval = self.approve()
        baseline = self.trial("baseline", approval)
        marker = self.root / "fail"
        marker.touch()
        failed = self.trial("candidate", approval)
        marker.unlink()
        retry = self.trial("candidate", approval, retry_of=failed["execution"])
        self.assertEqual((failed["status"], retry["status"]), ("failed", "succeeded"))
        claim = self.claim(approval)
        before = self.use(claim)
        self.assertEqual(before["coverage"], "matched")
        self.assert_unknown(before, "unaccounted_attempt")
        self.assertIsNone(before["threshold_met"])

        exclusion = benchmark.exclude(
            self.store,
            "s",
            failed["execution"],
            replacement=retry["execution"],
            reason="Transient failure",
        )
        result = self.use(claim)
        rows = {row["id"]: row for row in result["attempts"]}
        self.assertCountEqual(rows, self.receipts)
        excluded = rows[failed["attempt"]]
        self.assertEqual(excluded["disposition"], "excluded")
        self.assertEqual(excluded["exclusion"], exclusion["id"])
        self.assertEqual(excluded["replacement"], retry["execution"])
        self.assertEqual(rows[retry["attempt"]]["disposition"], "included")
        totals = {
            "baseline": self.store.get(baseline["execution"])["elapsed_ns"],
            "candidate": self.store.get(retry["execution"])["elapsed_ns"],
        }
        self.assertEqual(result["totals_ns"], totals)
        met = totals["baseline"] >= 2 * totals["candidate"]
        self.assertEqual(result["status"], "supported" if met else "refuted")

    def test_successful_retry_cannot_displace_a_success(self):
        approval = self.approve()
        self.trial("baseline", approval)
        first = self.trial("candidate", approval)
        retry = self.trial("candidate", approval, retry_of=first["execution"])
        with self.assertRaises(Error):
            benchmark.exclude(
                self.store,
                "s",
                first["execution"],
                replacement=retry["execution"],
                reason="Prefer retry",
            )
        result = self.use(self.claim(approval))
        self.assert_unknown(result, "duplicate_slot")
        self.assertIsNone(result["threshold_met"])
        self.assertCountEqual([row["id"] for row in result["attempts"]], self.receipts)

    def test_external_inventory_detects_entirely_dropped_retry(self):
        approval = self.approve()
        self.trial("baseline", approval)
        first = self.trial("candidate", approval)
        retry = self.trial("candidate", approval, retry_of=first["execution"])
        claim = self.claim(approval)
        # Leave one successful run in every slot and no dangling retry links.
        for key in ("request", "attempt", "execution", "stdout", "stderr"):
            (self.store.path / "records" / f"{retry[key]}.json").unlink()
        result = self.use(claim)
        self.assert_unknown(result, "inventory_mismatch")
        self.assertEqual(result["coverage"], "mismatch")
        mismatch = next(i for i in result["issues"] if i["code"] == "inventory_mismatch")
        self.assertEqual(mismatch["missing"], [retry["attempt"]])
        self.assertEqual(mismatch["unexpected"], [])

    def test_fresh_timing_needs_pinned_code_but_can_survive_lost_stdout(self):
        approval = self.approve()
        self.trial("baseline", approval)
        run = self.trial("candidate", approval)
        claim = self.claim(approval)
        original = self.use(claim)
        self.assertIn(original["status"], ("supported", "refuted"))
        blobs = self.store.path / "blobs"
        (blobs / self.store.get(run["stdout"])["blob"]).unlink()
        result = self.use(claim)
        self.assertEqual(result["status"], original["status"])
        self.assertEqual(result["totals_ns"], original["totals_ns"])

        code = blobs / self.store.get(run["request"])["code"][0]["blob"]
        code.unlink()
        code.write_bytes(b"changed")
        self.assert_unknown(self.use(claim), "corrupt")

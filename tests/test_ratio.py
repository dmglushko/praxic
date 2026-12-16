"""Exact arithmetic and identity controls for recorded timing claims."""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence import benchmark, comparison, targets
from praxic_evidence.evaluate import Evaluator
from praxic_evidence.graph import View
from praxic_evidence.store import Store


class RatioTest(unittest.TestCase):
    def ratio(self, samples):
        target = {"factor": 10, "cases": {"example": {}}, "repetitions": len(samples)}
        entries = [
            {
                "id": f"{method}-{rep}",
                "case": "example",
                "method": method,
                "rep": rep,
                "execution": f"{method}-{rep}",
                "elapsed_ns": value,
                "disposition": "included",
            }
            for rep, pair in enumerate(samples, 1)
            for method, value in zip(("baseline", "candidate"), pair, strict=True)
        ]
        issues = []
        totals, met = comparison.ratio(target, entries, issues)
        self.assertEqual(issues, [])
        self.assertEqual(totals["candidate"], sum(pair[1] for pair in samples))
        return met

    def test_ratio_of_totals_not_average_of_ratios(self):
        # (20/1 + 2/9)/2 > 10 but 22/10 < 10.
        self.assertFalse(self.ratio([(20, 1), (2, 9)]))

    def test_no_rounding_at_threshold(self):
        self.assertFalse(self.ratio([(10**17 - 1, 10**16)]))
        self.assertTrue(self.ratio([(10**17, 10**16)]))

    def test_reuse_cannot_multiply_repetitions_even_for_recorded_scope(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Store(root)
        store.init()
        methods = {m: {"argv": [sys.executable, "-c", f"print('{m}')"]} for m in targets.METHODS}
        plan = root / "plan.json"
        plan.write_text(json.dumps({"cases": {"case": methods}, "repetitions": 2, "factor": 1}))
        target = targets.target(store, "test", plan)["id"]
        for method in methods:
            run = targets.trial(store, "test", target, method=method, case="case", rep=1)
            benchmark.reuse(
                store,
                "test",
                target,
                method=method,
                case="case",
                rep=2,
                artifact=run["stdout"],
                reason="Copied",
            )
        claim = benchmark.compare(store, "test", target, scope="recorded")
        evaluator = Evaluator(View(store))
        result = evaluator.use(claim["id"])
        self.assertEqual(result["status"], "unknown")
        self.assertEqual([i["code"] for i in result["issues"]], ["duplicate_timing"] * 2)
        self.assertIsNone(result["threshold_met"])
        self.assertIn(claim["id"], evaluator.impact(run["execution"])["records"])

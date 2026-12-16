"""Read-only explanations preserve distinctions made by the evaluator."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from praxic_evidence import records
from praxic_evidence.brief import render
from praxic_evidence.capture import import_file
from praxic_evidence.evaluate import Evaluator
from praxic_evidence.graph import View
from praxic_evidence.measurements import measure
from praxic_evidence.store import Error, Store


class CalibrationBriefTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        self.estimate = self.reading("estimate", 102)
        self.claim = records.claim(self.store, "decision", self.estimate, 3)["id"]

    def reading(self, subject, value):
        path = self.root / "sample"
        path.write_text(str(value))
        return measure(
            self.store,
            "samples",
            subject=subject,
            case="A",
            unit="mm",
            date="2024-02-29",
            artifact=import_file(self.store, "samples", path)["id"],
            pointer="",
        )["id"]

    def justify(self, subject, value):
        premise = records.scope_record(
            self.store,
            "samples",
            "assumption",
            subject=subject,
            unit="mm",
            bound=1,
            reason="Initial certificate",
        )
        return records.justify(
            self.store, "decision", self.claim, self.reading(subject, value), premise["id"]
        )

    def brief(self, key):
        return render(Evaluator(View(self.store)).use(key))

    def test_alternate_support_and_effective_limit(self):
        self.assertIn("no_argument", self.brief(self.claim))
        first = self.justify("first", 100)
        audit = records.scope_record(
            self.store, "samples", "audit", subject="first", unit="mm", bound=2, reason="Correction"
        )
        self.assertIn(f"Claim {self.claim} is open", self.brief(self.claim))
        second = self.justify("second", 101)
        text = self.brief(self.claim)
        for expected in [
            f"Claim {self.claim} is supported",
            "at most 3",
            "case A",
            f"Argument {first['id']} is open",
            "bound 4 mm (insufficient)",
            first["assumption"],
            audit["id"],
            second["assumption"],
            f"Argument {second['id']} is supported",
            "bound 2 mm (sufficient)",
        ]:
            self.assertIn(expected, text)

    def test_missing_bytes_prevent_numerical_evaluation(self):
        first = self.justify("first", 100)
        with patch.object(self.store, "blob", side_effect=Error("not_found", "missing abc123")):
            text = self.brief(self.claim)
        self.assertIn(f"Argument {first['id']} is unknown", text)
        self.assertIn(first["reference"], text)
        self.assertIn("missing abc123", text)
        self.assertNotIn("Difference", text)

    def test_challenge_and_failed_requirement(self):
        first = self.justify("first", 100)
        audit = records.scope_record(
            self.store, "samples", "audit", subject="first", unit="mm", reason="Check reference"
        )
        text = self.brief(self.claim)
        self.assertIn(f"Argument {first['id']} is unknown", text)
        self.assertIn(f"challenged id {audit['id']}", text)
        wrong = records.equals(self.store, "samples", self.estimate, 101)["id"]
        self.assertIn("Expected 101", self.brief(wrong))
        both = records.conjunction(self.store, "decision", [self.claim, wrong])["id"]
        self.assertIn(f"Requirement {wrong} is refuted", self.brief(both))


class ComparisonBriefTests(unittest.TestCase):
    def setUp(self):
        self.result = {
            "id": "c" * 64,
            "study": "speed",
            "predicate": "comparison",
            "snapshot": "s" * 64,
            "visible_records": 10,
            "scope": "fresh",
            "status": "unknown",
            "approval_status": "post_hoc",
            "freshness": "reused",
            "coverage": "mismatch",
            "factor": 10,
            "threshold_met": True,
            "totals_ns": {"baseline": 10**20, "candidate": 10**19},
            "attempts": [{"disposition": "included"}],
            "issues": [{"code": "inventory_mismatch"}],
        }

    def test_threshold_does_not_determine_support(self):
        text = render(self.result)
        for expected in [
            "is unknown",
            "Scope fresh",
            "10 x",
            str(10**20),
            "threshold met",
            "post_hoc",
            "reused",
            "mismatch",
            "Reconcile",
        ]:
            self.assertIn(expected, text)
        self.result.update(
            status="refuted",
            scope="recorded",
            coverage="unknown",
            issues=[],
            totals_ns={"baseline": 10**20 - 1, "candidate": 10**19},
            threshold_met=False,
        )
        text = render(self.result)
        self.assertIn("threshold missed", text)
        self.assertIn(str(10**20 - 1), text)
        self.assertIn("Scope recorded", text)

    def test_incomplete_target_and_unsafe_case(self):
        self.result.update(
            totals_ns=None,
            threshold_met=None,
            attempts=[],
            issues=[
                {"code": "missing_slot", "case": "A\n\x1b[2J\u202e", "rep": n}
                for n in range(1, 1001)
            ],
        )
        text = render(self.result)
        self.assertIn("comparison unavailable", text)
        self.assertIn("997 more missing_slot", text)
        self.assertIn(r"A\n\x1b[2J\u202e", text)
        self.assertTrue(all(line.isprintable() for line in text.split("\n")))

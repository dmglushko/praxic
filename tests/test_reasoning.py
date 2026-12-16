"""Check claims against real evidence in a fresh read view after each change."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence import records
from praxic_evidence.capture import import_file
from praxic_evidence.evaluate import Evaluator
from praxic_evidence.graph import View
from praxic_evidence.measurements import measure
from praxic_evidence.store import Error, Store

DAY = "2024-02-29"
BASE = 2**53


class ReasoningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        self.estimate = self.reading("estimate", BASE + 1)
        self.reference = self.reading("primary", BASE)
        self.premise = self.scope("assumption")
        self.claim = records.claim(self.store, "decision", self.estimate, 2)["id"]

    def reading(self, subject, value, *, declared=False, **changes):
        path = self.root / "reading.json"
        path.write_text(str(value), encoding="utf-8")
        artifact = import_file(self.store, "observations", path)
        fields = {
            "subject": subject,
            "date": DAY,
            "case": "A",
            "unit": "mm",
            "artifact": artifact["id"],
        }
        fields.update({"value": value} if declared else {"pointer": ""})
        return measure(self.store, "observations", **(fields | changes))["id"]

    def scope(self, kind, **changes):
        fields = {
            "subject": "primary",
            "unit": "mm",
            "bound": 1,
            "reason": "Calibration certificate",
        }
        return records.scope_record(self.store, "review", kind, **(fields | changes))["id"]

    def justify(self):
        return records.justify(self.store, "decision", self.claim, self.reference, self.premise)[
            "id"
        ]

    def use(self):
        return Evaluator(View(self.store)).use(self.claim)

    def test_exact_integer_boundary_and_failed_sufficient_condition(self):
        self.assertEqual(self.use()["status"], "open")
        self.justify()
        result = self.use()
        self.assertEqual(result["status"], "supported")
        (argument,) = result["arguments"]
        self.assertEqual((argument["difference"], argument["bound"]), (1, 2))
        strict = records.claim(self.store, "decision", self.estimate, 1)["id"]
        records.justify(self.store, "decision", strict, self.reference, self.premise)
        wrong = records.equals(self.store, "decision", self.estimate, BASE)["id"]
        both = records.conjunction(self.store, "downstream", [strict, wrong])["id"]
        evaluator = Evaluator(View(self.store))
        self.assertEqual(evaluator.use(strict)["status"], "open")
        self.assertEqual(evaluator.use(wrong)["status"], "refuted")
        self.assertEqual(evaluator.use(both)["status"], "refuted")

    def test_reference_must_be_distinct_and_match_estimate(self):
        for changes in ({"case": "B"}, {"date": "2024-02-28"}, {"unit": "cm"}):
            reference = self.reading("primary", BASE, **changes)
            with self.subTest(changes=changes), self.assertRaises(Error):
                records.justify(self.store, "decision", self.claim, reference, self.premise)
        own = self.scope("assumption", subject="estimate")
        with self.assertRaises(Error):
            records.justify(self.store, "decision", self.claim, self.estimate, own)
        self.assertFalse(self.use()["arguments"])

    def test_assumption_must_cover_the_reference(self):
        for changes in (
            {"case": "B"},
            {"subject": "other"},
            {"unit": "cm"},
            {"since": "2024-03-01"},
            {"until": "2024-02-28"},
        ):
            premise = self.scope("assumption", **changes)
            with self.subTest(changes=changes), self.assertRaises(Error):
                records.justify(self.store, "decision", self.claim, self.reference, premise)
        self.assertFalse(self.use()["arguments"])

    def test_relabelling_the_estimate_is_not_a_reference(self):
        other = self.reading("primary", BASE + 1)
        with self.assertRaisesRegex(Error, "same evidence"):
            records.justify(self.store, "decision", self.claim, other, self.premise)

    def test_broken_metadata_prevents_positive_verdict_without_breaking_traversal(self):
        self.justify()
        bad = self.store.add("justification", "broken", {"note": "incomplete"})["id"]
        result = self.use()
        self.assertEqual(result["status"], "unknown")
        self.assertIn(bad, result["unreadable_records"])

    def test_invalid_scopes(self):
        for changes in (
            {"since": "2023-02-29"},
            {"until": "20240229"},
            {"unit": ""},
            {"since": DAY, "until": "2024-02-28"},
            {"case": " "},
            {"reason": ""},
            {"bound": -1},
            {"bound": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(Error):
                self.scope("audit", **changes)
        with self.assertRaises(Error):
            self.scope("assumption", bound=None)

    def test_citing_a_file_does_not_make_a_declaration_extracted_evidence(self):
        declared = self.reading("primary", BASE, declared=True)
        records.justify(self.store, "decision", self.claim, declared, self.premise)
        equal = records.equals(self.store, "review", declared, BASE)["id"]
        evaluator = Evaluator(View(self.store))
        result = evaluator.use(self.claim)
        self.assertEqual(result["status"], "unknown")
        for check in (result["arguments"][0], evaluator.use(equal)):
            self.assertEqual(check["status"], "unknown")
            self.assertIn("declared_measurement", {issue["code"] for issue in check["issues"]})

    def test_overlapping_corrections_include_endpoints_and_keep_largest_bound(self):
        self.justify()
        first = self.scope("audit", until=DAY, bound=5)
        second = self.scope("audit", since=DAY, case="A", bound=2)
        self.scope("audit", until="2024-02-28", bound=100)
        self.scope("audit", case="B", bound=100)
        result = self.use()
        self.assertEqual(result["status"], "open")
        (argument,) = result["arguments"]
        self.assertEqual(set(argument["audits"]), {first, second})
        self.assertEqual(argument["bound"], 6)

    def test_ambiguous_audits_and_unquantified_challenge_need_review(self):
        self.justify()
        uncertain = self.scope("audit", uncertain=True, bound=9)
        different_unit = self.scope("audit", unit="cm")
        challenge = self.scope("audit", bound=None)
        result = self.use()
        self.assertEqual(result["status"], "unknown")
        (argument,) = result["arguments"]
        self.assertEqual(argument["numerical"], "sufficient")
        issues = {issue["id"]: issue["code"] for issue in argument["issues"]}
        self.assertEqual(
            issues,
            {
                uncertain: "unknown_applicability",
                different_unit: "unknown_applicability",
                challenge: "challenged",
            },
        )

    def test_challenge_to_estimate_affects_claim_and_downstream_decision(self):
        self.justify()
        decision = records.conjunction(self.store, "downstream", [self.claim])["id"]
        audit = self.scope("audit", subject="estimate", bound=None)
        evaluator = Evaluator(View(self.store))
        self.assertEqual(evaluator.use(self.claim)["status"], "unknown")
        affected = {row["id"]: row["status"] for row in evaluator.impact(audit)["claims"]}
        self.assertEqual(affected, {self.claim: "unknown", decision: "unknown"})

    def test_corrupt_audit_cannot_restore_support(self):
        self.justify()
        audit = self.scope("audit", bound=5)
        self.assertEqual(self.use()["status"], "open")
        path = self.root / ".praxic" / "records" / f"{audit}.json"
        path.unlink()
        path.write_bytes(b"{}")
        result = self.use()
        self.assertEqual(result["status"], "unknown")
        self.assertIn(audit, result["unreadable_records"])

    def test_nested_objection_cannot_resolve_original_dispute(self):
        self.justify()
        dispute = records.objection(self.store, "review", self.premise, "Wrong batch?")["id"]
        nested = records.objection(self.store, "review", dispute, "Batch label verified")["id"]
        pending = Evaluator(View(self.store))
        self.assertEqual(pending.use(self.claim)["status"], "unknown")
        self.assertIn(nested, pending.view.walk(self.claim)["records"])
        with self.assertRaises(Error):
            records.disposition(self.store, "review", dispute, " ")
        resolved = records.disposition(self.store, "review", dispute, "Batch log matched")["id"]
        result = self.use()
        self.assertEqual(result["status"], "supported")
        (objection,) = result["arguments"][0]["objections"]
        self.assertEqual(objection["id"], dispute)
        self.assertIn(resolved, objection["resolutions"])

    def test_disputed_reference_leaves_independent_support(self):
        primary = self.justify()
        alternate = self.reading("secondary", BASE + 2)
        premise = self.scope("assumption", subject="secondary")
        backup = records.justify(self.store, "decision", self.claim, alternate, premise)["id"]
        before = Evaluator(View(self.store))
        dispute = records.objection(self.store, "review", self.reference, "Possible drift")["id"]
        after = Evaluator(View(self.store))
        (change,) = after.impact(dispute, before)["claims"]
        self.assertEqual(change["id"], self.claim)
        self.assertEqual(change["status"], "supported")
        self.assertFalse(change["status_changed"])
        self.assertEqual(set(change["previous_supports"]), {primary, backup})
        self.assertEqual(change["supports"], [backup])
        records.objection(self.store, "review", self.estimate, "Unverified sample")
        self.assertEqual(self.use()["status"], "unknown")

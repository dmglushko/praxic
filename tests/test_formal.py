"""Rebind proof premises to records, even when two distinct sources agree exactly."""

import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from praxic_evidence import capture, comparator, formal, measurements, records
from praxic_evidence.evaluate import Evaluator
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store


class FormalTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        estimate = self.artifact("estimate", {"A": 102, "B": 199})
        reference = self.artifact("reference", {"A": 100, "B": 200})
        duplicate = self.artifact("second-reference", {"A": 100, "B": 200})
        self.other = self.reading(duplicate, "A", "standard")
        self.args = []
        self.claims = []
        self.assumption = records.scope_record(
            self.store,
            "lab",
            "assumption",
            subject="standard",
            unit="mm",
            bound=1,
            reason="Certificate",
        )
        for name in ("A", "B"):
            x = self.reading(estimate, name, "probe")
            r = self.reading(reference, name, "standard")
            c = records.claim(self.store, "lab", x, 3)["id"]
            self.claims.append(c)
            self.args.append(records.justify(self.store, "lab", c, r, self.assumption["id"])["id"])
        self.target = formal.bind(self.store, "review", self.args, reason="Check both probes")["id"]
        self.inputs = formal.inputs(self.store, self.target)

    def reading(self, artifact, case, subject):
        return measurements.measure(
            self.store,
            "lab",
            subject=subject,
            case=case,
            date="2026-03-01",
            unit="mm",
            artifact=artifact,
            pointer="/" + case,
        )["id"]

    def artifact(self, name, data):
        file = self.root / name
        file.write_text(json.dumps(data))
        return capture.import_file(self.store, "lab", file)["id"]

    def use(self):
        return Evaluator(View(self.store)).use(self.target)

    def audit(self):
        return records.scope_record(
            self.store,
            "quality",
            "audit",
            subject="standard",
            unit="mm",
            bound=2,
            case="A",
            reason="Revised",
        )["id"]

    def test_bad_evidence_never_starts_lean(self):
        self.assertEqual(self.use()["deduction"], "unverified")
        self.assertNotEqual(self.other, self.inputs["table"][0]["reference"]["id"])
        for change in (
            "missing",
            "premise",
            "case",
            "reading",
            "swapped_id",
            "unit",
            "wrong_bytes",
            "bool",
        ):
            table = deepcopy(self.inputs["table"])
            match change:
                case "missing":
                    table.pop()
                case "premise":
                    del table[0]["assumption"]
                case "case":
                    table[0]["estimate"]["case"] = "B"
                case "reading":
                    table[0]["estimate"]["value"] = 101
                case "swapped_id":
                    table[0]["reference"]["id"] = self.other
                case "unit":
                    table[0]["reference"]["unit"] = "cm"
                case "wrong_bytes":
                    table[1]["estimate"]["blob"] = "0" * 64
                case "bool":
                    table[0]["reference_error"] = True
            file = self.root / "candidate.json"
            file.write_text(json.dumps(table))
            with self.subTest(change), patch.object(comparator, "verify") as build:
                proof = formal.verify(
                    self.store, "lab", self.target, toolchain=self.root, table=file
                )
                build.assert_not_called()
                self.assertEqual(proof["status"], "rejected")
                self.assertEqual(proof["issue"]["code"], "mapping_mismatch")
        self.assertEqual(self.use()["status"], "unknown")
        self.assertEqual(len(self.use()["proofs"]), 8)

    def test_missing_justification_links_prevent_binding(self):
        source = self.store.get(self.args[0])
        broken = self.store.add(
            "justification",
            "lab",
            {k: source[k] for k in ("claim", "reference", "assumption", "rule")},
            parents=[source["claim"], source["reference"]],
        )
        with self.assertRaises(Error):
            formal.bind(self.store, "lab", [broken["id"]], reason="Missing assumption link")

    def test_incomplete_disposition_does_not_clear_a_premise(self):
        objection = records.objection(
            self.store, "review", self.assumption["id"], reason="Recheck"
        )["id"]
        self.store.add("disposition", "review", {"objection": objection}, parents=[objection])
        self.assertEqual(self.use()["applications"][0]["status"], "unknown")

    def test_incomplete_comparator_receipt_does_not_break_review(self):
        self.store.add("verification", "review", {"target": self.target}, parents=[self.target])
        self.assertEqual(self.use()["proofs"][0]["status"], "unknown")

    def test_only_sufficient_arguments_can_be_sealed(self):
        self.audit()
        with self.assertRaisesRegex(Error, "unresolved"):
            formal.bind(self.store, "lab", self.args, reason="Changed")
        with patch.object(comparator, "verify") as build:
            self.assertEqual(
                formal.verify(self.store, "lab", self.target, toolchain=self.root)["issue"]["code"],
                "unresolved_bound",
            )
            build.assert_not_called()
        with self.assertRaises(Error):
            formal.bind(self.store, "lab", [self.args[1], self.args[1]], reason="Duplicate")

    @unittest.skipUnless(os.getenv("PRAXIC_LEAN_TOOLCHAIN"), "requires isolated Lean")
    def test_real_application_and_retained_historical_proof(self):
        toolchain = Path(os.environ["PRAXIC_LEAN_TOOLCHAIN"])
        solution = self.root / "Solution.lean"
        solution.write_text("theorem calibrate : True := by trivial\n")
        weak = formal.verify(self.store, "lab", self.target, toolchain=toolchain, solution=solution)
        self.assertEqual(weak["status"], "rejected")
        self.assertIn("compare_statements", weak["issue"]["message"])
        self.assertEqual(self.use()["status"], "unknown")
        proof = formal.verify(self.store, "lab", self.target, toolchain=toolchain)
        self.assertEqual(proof["status"], "accepted", proof)
        with patch.object(comparator, "verify") as build:
            before = Evaluator(View(self.store))
            saved = before.save(self.target)
            self.assertEqual(saved["assessment"]["status"], "supported")
            self.assertIn(proof["id"], before.view.walk(self.target)["records"])
            change = self.audit()
            after = Evaluator(View(self.store))
            self.assertIn(self.target, after.impact(change)["records"])
            answer = after.use(self.target)
            self.assertEqual(answer["deduction"], "verified")
            self.assertEqual(answer["status"], "unknown")
            self.assertEqual([a["status"] for a in answer["applications"]], ["unknown", "matched"])
            historical = Evaluator(View(self.store, saved["id"]))
            self.assertEqual(historical.use(self.target)["status"], "supported")
            path = self.store.path / "blobs" / proof["solution"]
            path.unlink()
            path.write_bytes(b"edited")
            self.assertEqual(
                Evaluator(View(self.store, saved["id"])).use(self.target)["deduction"], "unverified"
            )
            self.assertEqual(self.store.get(saved["id"])["assessment"]["status"], "supported")
            build.assert_not_called()

"""Integration controls. Every proof in this module is submitted to the real comparator."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import comparator
from praxic_evidence.poisson import poisson_trial
from praxic_evidence.science import Science, fact, readout
from praxic_evidence.store import METADATA, Error, digest

DEMO = Path(__file__).resolve().parents[1] / "examples" / "science" / "manifest.json"


@unittest.skipUnless(os.environ.get("PRAXIC_LEAN_TOOLCHAIN"), "optional Lean 4.37.0 controls")
class RealScienceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.graph = Science(self.root)
        self.toolchain = Path(os.environ["PRAXIC_LEAN_TOOLCHAIN"])

    def test_poisson_proof_chain_alternate_and_real_rejection(self):
        report = poisson_trial(self.root, DEMO, toolchain=self.toolchain)
        self.assertEqual(report["manifest_sha256"], digest(DEMO.read_bytes()))
        self.assertEqual(report["stages"]["proposed"], "Hypothesis")
        both = {"statement": "supported", "downstream": "supported"}
        self.assertEqual(report["stages"]["checked"], both)
        self.assertEqual(report["stages"]["restored"], both)
        self.assertEqual(
            report["stages"]["withdrawn"], {"statement": "unsupported", "downstream": "unsupported"}
        )
        self.assertEqual(report["stages"]["false_threshold"], "Hypothesis")
        self.assertEqual(report["false_limit_ppb"], 931024)
        g = Science(self.root)
        rejected = g[report["proofs"]["false_threshold"]["id"]]
        step = rejected["comparator"]["report"]["report"]["build_solution"]
        self.assertEqual(step["judgement"], "failure")
        self.assertIn("931024 < 931024", step["output"]["proc"]["stdout"])
        self.assertIn("is false", step["output"]["proc"]["stdout"])
        with patch("subprocess.run", side_effect=AssertionError("inspection executed a program")):
            first, second = report["statement"], report["downstream"]
            self.assertEqual(g.status(first)["role"], "Conclusion")
            self.assertEqual(g.status(second)["role"], "Conclusion")
            self.assertEqual(g.status(second)["proofs"][0]["using"][0], first)
            self.assertEqual(len(g.status(first)["proofs"]), 2)
            self.assertEqual(g.status(first)["supports"], [report["proofs"]["alternative"]["id"]])
            self.assertEqual(g.status(report["assumptions"]["upper"])["deduction"], "unchecked")
            self.assertIn(second, g.impact(report["change"])["records"])
            self.assertIn(first, g.trace(second)["objects"])
            self.assertEqual(len({case["error_result"] for case in report["cases"]}), 5)
            bound = g.inputs(report["proofs"]["first"]["binding"])
            for index, case in enumerate(report["cases"], start=1):
                key = case["error_result"]
                self.assertIn(key, report["trace"]["objects"])
                self.assertIn(case["degree_result"], report["trace"]["objects"])
                self.assertEqual(bound["using"][index]["id"], key)
                self.assertIn(str(int(key, 16)), bound["challenge"])
                self.assertIn(f"= {case['l2_rel_ceil_ppb']}", bound["challenge"])
            self.assertIn(report["experiment"], report["trace"]["objects"])
            g.retract(report["cases"][0]["degree_result"], reason="Audit the recorded degree")
            self.assertEqual(g.status(first)["status"], "supported")
            self.assertEqual(g.status(second)["status"], "unsupported")
            (g.store.path / "blobs" / report["manifest_sha256"]).unlink()
            self.assertEqual(g.status(first)["status"], "unsupported")
            self.assertEqual(g.status(first)["deduction"], "verified")
            self.assertEqual(g.status(second)["deduction"], "verified")

    def test_general_theorem_cli_and_unavailable_source(self):
        g = self.graph
        key = g.hypothesis("Addition commutes", "∀ (m n : Nat), m + n = n + m", scope="math")
        binding = g.bind(key, using=[])
        proof = self.root / "proof.lean"
        proof.write_text("by intro m n; exact Nat.add_comm m n\n")
        invocation = [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            str(self.root),
            "--json",
            "science",
            "check",
            binding,
            "--proof",
            str(proof),
            "--toolchain",
            str(self.toolchain),
        ]
        checked = json.loads(subprocess.run(invocation, check=True, capture_output=True).stdout)
        self.assertTrue(comparator.valid_result(checked["comparator"]))
        self.assertEqual(g.status(key)["id"], key)
        self.assertEqual(g.status(key)["role"], "Conclusion")
        self.assertEqual(g.status(key)["status"], "supported")
        (g.store.path / "blobs" / checked["solution"]).unlink()
        self.assertEqual(g.status(key)["role"], "Hypothesis")
        self.assertEqual(g.status(key)["proofs"][0]["status"], "unknown")

    def test_quantified_propositional_logic(self):
        g = self.graph
        key = g.hypothesis("Conjunction commutes", "∀ (P Q : Prop), P ∧ Q → Q ∧ P", scope="logic")
        result = g.prove(
            key, "by intro P Q h; exact ⟨h.2, h.1⟩", using=[], toolchain=self.toolchain
        )
        self.assertTrue(comparator.valid_result(result["comparator"]))
        self.assertEqual(g.status(key)["role"], "Conclusion")

    def test_conditional_deduction_cycles_lose_support(self):
        g = self.graph
        a, b = fact("calibrated"), fact("usable")
        paper = self.root / "reference.txt"
        paper.write_text("Simulated reference for the sensor")
        ab = g.assume(
            "Calibration and usability",
            f"{a} ∧ {b}",
            scope="sensor",
            source=paper,
            locator="Section 2",
            explanation="Assume the same instrument was used",
        )
        a_key = g.hypothesis("Calibrated", a, scope="sensor")
        b_key = g.hypothesis("Both", f"{b} ∧ {a}", scope="sensor")
        g.prove(a_key, "h0.1", using=[ab], toolchain=self.toolchain)
        # Supply a fresh, separate unchecked B. A has a path through B ∧ A
        # and a path from the initial conjunction independent of that cycle.
        other = g.assume("Usable", b, scope="sensor")
        g.prove(b_key, "⟨h1, h0⟩", using=[a_key, other], toolchain=self.toolchain)
        g.prove(a_key, "h0.2", using=[b_key], toolchain=self.toolchain)
        self.assertEqual(len(g.status(a_key)["supports"]), 2)
        self.assertIn(g[ab]["citation"]["artifact"], g.trace(b_key)["records"])
        preview = g.what_if(digests=[digest(paper.read_bytes())])
        self.assertEqual(set(preview["lost_objects"]), {ab, a_key, b_key})
        self.assertTrue(all(x["outcome"] == "lost" for x in preview["conclusions"]))
        self.assertTrue(g.status(a_key)["usable"])
        g.retract(ab, reason="Calibration withdrawn")
        for key in (a_key, b_key):
            self.assertEqual(g.status(key)["role"], "Conclusion")
            self.assertEqual(g.status(key)["status"], "unsupported")
            self.assertEqual(g.status(key)["supports"], [])
        self.assertIn(ab, g.trace(b_key)["records"])
        self.assertIn(b_key, g.impact(ab)["records"])
        with self.assertRaisesRegex(Error, "unavailable premise"):
            g.bind(a_key, using=[b_key])

    def test_equal_value_wrong_result_and_candidate_substitution(self):
        g = self.graph
        source = self.root / "metrics.json"
        source.write_text(
            json.dumps(
                {
                    "provenance": {"engine": "test"},
                    "metrics": [{"case_id": "left", "q": -17}, {"case_id": "right", "q": -17}],
                }
            )
        )
        exp = g.experiment(source, text="Identical numbers", scope="data")
        left, right = [g.result(exp, case, "q") for case in ("left", "right")]
        key = g.hypothesis("Left equals -17", f"{readout(left)} = -17", scope="data")
        wrong = g.prove(key, "h0", using=[right], toolchain=self.toolchain)
        self.assertEqual(wrong["status"], "rejected")
        self.assertEqual(g.status(key)["role"], "Hypothesis")
        accepted = g.prove(key, "h0", using=[left], toolchain=self.toolchain)
        self.assertEqual(accepted["status"], "accepted")
        challenge = g.inputs(wrong["binding"])["challenge"]
        alternate = g.store.blob(accepted["solution"]).decode()
        replay = comparator.verify(self.toolchain, challenge, alternate)
        self.assertFalse(comparator.valid_result(replay))
        self.assertIn("compare_statements", replay["diagnostic"])
        copied = {k: v for k, v in accepted.items() if k not in METADATA}
        copied["binding"] = wrong["binding"]
        forged = g.store.add("science_proof", "science", copied, parents=[wrong["binding"]])
        states = {p["id"]: p["status"] for p in g.status(key)["proofs"]}
        self.assertEqual(states[forged["id"]], "unknown")
        self.assertEqual(g.status(key)["supports"], [accepted["id"]])
        # A reissued record with the same integer cannot borrow a check.
        replacement = g.experiment(source, text="New ingestion", scope="data")
        new_left = g.result(replacement, "left", "q")
        g.retract(left, replacement=new_left, reason="Reissued measurement")
        self.assertEqual(g.status(key)["status"], "unsupported")
        self.assertEqual(g.status(key)["deduction"], "verified")

    def test_sorry_additional_axioms_and_simpler_target_are_rejected(self):
        g = self.graph
        h = g.hypothesis("Impossible", "False", scope="negative")
        goal = g.bind(h, using=[])
        sorry = g.check(goal, "by sorry", toolchain=self.toolchain)
        self.assertEqual(sorry["status"], "rejected")
        self.assertIn("check_axioms", sorry["diagnostic"])
        challenge = g.inputs(goal)["challenge"]
        for candidate, reason in (
            ("axiom fake : False\n" + challenge.replace("by sorry", "⟨rfl, fake⟩"), "check_axioms"),
            ("theorem calibrate : True := by trivial", "compare_statements"),
        ):
            with self.subTest(candidate=candidate):
                result = comparator.verify(self.toolchain, challenge, candidate)
                self.assertFalse(comparator.valid_result(result))
                self.assertIn(reason, result["diagnostic"])
        self.assertEqual(g.status(h)["role"], "Hypothesis")

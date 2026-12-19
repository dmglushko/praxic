"""Integration controls. Every proof in this module is checked by a real Lean toolchain."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import lean_graph
from praxic_evidence.graph import View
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

    def test_incomplete_release_fails_before_export_or_attempt(self):
        release = self.root / "no-headers"
        release.mkdir()
        for name in ("bin", "lib"):
            (release / name).symlink_to(self.toolchain.resolve() / name)
        goal = self.graph.hypothesis("A tautology", "True", scope="math")
        before = self.graph.store.ids()
        with self.assertRaisesRegex(Error, "Cannot build") as caught:
            self.graph.prove(goal, "by trivial", using=[], toolchain=release)
        self.assertEqual(caught.exception.code, "lean_unavailable")
        self.assertEqual(self.graph.store.ids(), before)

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
        self.assertEqual(rejected["kind"], "lean_attempt")
        self.assertEqual(rejected["code"], "lean_import")
        self.assertIn("931024 < 931024", rejected["message"])
        self.assertIn("is false", rejected["message"])
        with patch("subprocess.run", side_effect=AssertionError("inspection executed a program")):
            first, second = report["statement"], report["downstream"]
            self.assertEqual(g.status(first)["role"], "Conclusion")
            self.assertEqual(g.status(second)["role"], "Conclusion")
            self.assertIn(first, g.status(second)["proofs"][0]["using"])
            self.assertEqual(len(g.status(first)["proofs"]), 2)
            self.assertEqual(g.status(first)["supports"], [report["proofs"]["alternative"]["id"]])
            self.assertEqual(g.status(report["assumptions"]["upper"])["deduction"], "unchecked")
            self.assertIn(second, g.impact(report["change"])["records"])
            self.assertIn(first, g.trace(second)["objects"])
            self.assertEqual(len({case["error_result"] for case in report["cases"]}), 5)
            used = lean_graph.usage(View(g.store), report["proofs"]["first"]["id"])
            self.assertEqual(used["source"], "elaborated_dependencies")
            self.assertEqual(list(used["assumptions"]), [report["assumptions"]["exact"]])
            for case in report["cases"]:
                key = case["error_result"]
                self.assertIn(key, report["trace"]["objects"])
                self.assertIn(case["degree_result"], report["trace"]["objects"])
                self.assertEqual(used["readings"][key]["usage"], "value")
                self.assertEqual(g[key]["value"], case["l2_rel_ceil_ppb"])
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
            "prove",
            key,
            "--proof",
            str(proof),
            "--toolchain",
            str(self.toolchain),
        ]
        checked = json.loads(subprocess.run(invocation, check=True, capture_output=True).stdout)
        self.assertEqual(checked["status"], "accepted")
        self.assertEqual(g.status(key)["id"], key)
        self.assertEqual(g.status(key)["role"], "Conclusion")
        self.assertEqual(g.status(key)["status"], "supported")
        files = g[checked["project"]]["files"]
        module = next(path for path in files if path.startswith("PraxicProof_"))
        (g.store.path / "blobs" / files[module]).unlink()
        self.assertEqual(g.status(key)["role"], "Hypothesis")
        self.assertEqual(g.status(key)["proofs"][0]["status"], "unknown")

    def test_cli_prove_with_ordered_premises_and_rejection(self):
        g = self.graph
        a = g.assume("First", "True", scope="logic")
        b = g.assume("Second", "1 = 1", scope="logic")
        key = g.hypothesis("Both", "True ∧ 1 = 1", scope="logic")
        proof = self.root / "proof.lean"

        def prove(term):
            proof.write_text(term)
            command = [sys.executable, "-B", "-m", "praxic_evidence", "--root", str(self.root)]
            command += ["--json", "science", "prove", key, "--using", a, "--using", b]
            command += ["--proof", str(proof), "--toolchain", str(self.toolchain)]
            done = subprocess.run(command, capture_output=True, text=True, check=False)
            return done.returncode, json.loads(done.stdout)

        # The order of --using decides which premise is h0.
        code, refused = prove("⟨h1, h0⟩")
        self.assertEqual((code, refused["status"]), (1, "rejected"))
        self.assertEqual(g[refused["id"]]["kind"], "lean_attempt")
        self.assertEqual(g.status(key)["role"], "Hypothesis")
        code, checked = prove("⟨h0, h1⟩")
        self.assertEqual((code, checked["status"]), (0, "accepted"))
        self.assertEqual(g.status(key)["status"], "supported")

    def test_ascii_inequality_means_proposition_inequality(self):
        g = self.graph
        key = g.hypothesis("Two differs from three", "(2 : Nat) != 3", scope="math")
        result = g.prove(key, "by decide", using=[], toolchain=self.toolchain)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(g.status(key)["status"], "supported")
        files = g[result["project"]]["files"]
        goal = next(path for path in files if path.startswith("PraxicGoal_"))
        text = g.store.blob(files[goal]).decode()
        self.assertIn("(2 : Nat) ≠ 3", text)
        self.assertNotIn("!=", text)

    def test_reproving_after_a_premise_changes_proof_uses_a_new_module(self):
        g = self.graph
        a1 = g.assume("First source", "True", scope="logic")
        a2 = g.assume("Second source", "True", scope="logic")
        h1, h2, h3, h4 = (g.hypothesis(f"H{i}", "True", scope="logic") for i in range(1, 5))

        def prove(key, using):
            result = g.prove(key, "h0", using=using, toolchain=self.toolchain)
            self.assertEqual(result["status"], "accepted")
            return result

        prove(h1, [a1])
        old = prove(h2, [h1])
        prove(h3, [h1, h2])
        g.retract(a1, reason="replace the source")
        prove(h1, [a2])
        new = prove(h2, [h1])
        self.assertNotEqual(new["project"], old["project"])
        # h4 imports the new h2 project and, through h3, the old one. Each goal
        # module needs its own name or the combined project has two versions.
        prove(h4, [h2, h3])
        self.assertEqual(g.status(h4)["status"], "supported")

    def test_quantified_propositional_logic(self):
        g = self.graph
        key = g.hypothesis("Conjunction commutes", "∀ (P Q : Prop), P ∧ Q → Q ∧ P", scope="logic")
        result = g.prove(
            key, "by intro P Q h; exact ⟨h.2, h.1⟩", using=[], toolchain=self.toolchain
        )
        self.assertEqual(result["status"], "accepted")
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
        lost = {k for k in preview["lost_objects"] if g[k]["kind"] != "science_justification"}
        self.assertEqual(lost, {ab, a_key, b_key})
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
            g.proof_source(a_key, "h0.2", using=[b_key])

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
        self.assertEqual(g.status(key)["supports"], [accepted["id"]])
        # Applying the proof about the left reading to the right one is not a check.
        other = g.hypothesis("Right equals -17", f"{readout(right)} = -17", scope="data")
        original = g[accepted["justification"]]
        copied = {k: v for k, v in original.items() if k not in METADATA}
        copied["target"] = other
        parents = sorted({other, *(p for p in original["parents"] if p != key)})
        g.store.add("science_justification", "science", copied, parents=parents)
        self.assertEqual([p["status"] for p in g.status(other)["proofs"]], ["unknown"])
        self.assertEqual(g.status(other)["role"], "Hypothesis")
        # A reissued record with the same integer cannot borrow a check.
        replacement = g.experiment(source, text="New ingestion", scope="data")
        new_left = g.result(replacement, "left", "q")
        g.retract(left, replacement=new_left, reason="Reissued measurement")
        self.assertEqual(g.status(key)["status"], "unsupported")
        self.assertEqual(g.status(key)["deduction"], "verified")

    def test_sorry_additional_axioms_and_simpler_target_are_rejected(self):
        g = self.graph
        h = g.hypothesis("Impossible", "False", scope="negative")
        ids = g.store.ids()
        for term in ("by sorry", "sorryAx False", "by trivial)\naxiom fake : False\n#check (1"):
            with self.subTest(term=term), self.assertRaises(Error):
                g.prove(h, term, using=[], toolchain=self.toolchain)
        self.assertEqual(g.store.ids(), ids)
        # An axiom introduced by a tactic stays an unchecked premise of the proof.
        small = g.hypothesis("Small", "2 + 2 = 4", scope="negative")
        native = g.prove(small, "by native_decide", using=[], toolchain=self.toolchain)
        self.assertEqual(native["status"], "accepted")
        self.assertEqual(g.status(small)["supports"], [])
        self.assertFalse(g.status(small)["usable"])
        self.assertEqual(g.status(h)["role"], "Hypothesis")

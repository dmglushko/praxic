"""Public behavior of ordinary Lean imports and the linked scientific records."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import lean_project
from praxic_evidence.science import Science, quantity, readout
from praxic_evidence.store import METADATA, Error, digest, parse

TOOLCHAIN = os.environ.get("PRAXIC_LEAN_TOOLCHAIN")
SCOPE = {"batch": "A", "unit": "ticks"}


def reading(graph, path, case):
    path.write_text(
        json.dumps({"provenance": {"sensor": case}, "metrics": [{"case_id": case, "ticks": 25}]})
    )
    experiment = graph.experiment(path, text=f"Read sensor {case}", scope=SCOPE)
    return graph.result(experiment, case, "ticks")


def cli(root, *args):
    return parse(
        subprocess.check_output(
            [
                sys.executable,
                "-B",
                "-m",
                "praxic_evidence",
                "--root",
                str(root),
                "--json",
                "science",
                *map(str, args),
            ]
        )
    )


class SourceFiles(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.home / "study")
        self.left = reading(self.g, self.home / "a", "left")
        self.right = reading(self.g, self.home / "b", "right")
        self.dir = self.home / "lean"

    def test_exact_exports_and_reject_edits_before_execution(self):
        g = self.g
        names = {"east": self.left, "west": self.right}
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            spec = g.export_lean(self.dir, names)
            self.assertEqual(g.export_lean(self.dir, names), spec)
            self.assertEqual(spec["bindings"]["Praxic.east_eq"]["object"], self.left)
            self.assertEqual(spec["bindings"]["Praxic.west_eq"]["object"], self.right)
            target = self.dir / "Praxic.lean"
            generated = target.read_text()
            self.assertIn(readout(self.left), generated)
            self.assertIn(readout(self.right), generated)
            self.assertIn("opaque readout", (self.dir / "PraxicData.lean").read_text())
            self.assertNotIn("sorry", generated)
            with self.assertRaisesRegex(Error, "scopes"):
                g.import_lean(self.dir, toolchain="/unused", scope="different")
            target.write_text(generated.replace("25 : Int", "24 : Int"))
            with self.assertRaisesRegex(Error, "overwrite"):
                g.export_lean(self.dir, names)
            with self.assertRaises(Error) as err:
                g.import_lean(self.dir, toolchain="/unused")
            self.assertEqual(err.exception.code, "lean_binding_mismatch")
            target.write_text(generated)
            (self.dir / "PraxicData.lean").write_text("def readout (_ : Nat) := (25 : Int)")
            with self.assertRaisesRegex(Error, "differ"):
                g.import_lean(self.dir, toolchain="/unused")

    def test_replay_paths_and_file_versions(self):
        for name in (
            "../../Test.lean",
            "/etc/Test.lean",
            "T/../Test.lean",
            ".inspector/Other.lean",
        ):
            with self.subTest(name=name), self.assertRaises(Error):
                lean_project.modules({name: b""})
        g = self.g
        source = self.home / "table"
        source.write_text("test data")
        paper = g.reference("Calibration", scope=SCOPE, source=source, locator="Table 1")
        self.assertEqual(g.status(paper)["role"], "Reference")
        file = g[paper]["result"]
        self.assertIn(paper, g.impact(file)["records"])
        g.retract(file, reason="Revised table")
        self.assertEqual(g.status(paper)["status"], "unavailable")
        with self.assertRaises(Error):
            g.reference("Wrong scope", scope="B", result=file, locator="Table 1")
        self.dir.mkdir()
        (self.dir / "Praxic.lean").symlink_to(self.home / "outside.lean")
        with self.assertRaisesRegex(Error, "overwrite"):
            g.export_lean(self.dir, {"s": self.left})
        self.assertFalse((self.home / "outside.lean").exists())

    def test_explicit_support_controls_an_authored_assumption(self):
        g = self.g
        assumption = g.assume("An interpretation", "True", scope=SCOPE)
        self.assertTrue(g.status(assumption)["usable"])
        ref = g.reference("Second study", locator="§3", scope=SCOPE)
        g.support(assumption, evidence=[ref], reasoning="Matches the measured batch")
        self.assertTrue(g.status(assumption)["usable"])
        g.retract(ref, reason="Wrong batch")
        self.assertFalse(g.status(assumption)["usable"])
        g.accept(assumption, reasoning="Accept this on trust anyway")
        self.assertTrue(g.status(assumption)["usable"])

    def test_formal_paths_are_separate(self):
        g = self.g
        h = g.hypothesis("Map", "∀ xs : List Nat, xs.reverse.reverse = xs", scope=SCOPE, lean=True)
        self.assertEqual(g.status(h)["role"], "Hypothesis")
        with self.assertRaisesRegex(Error, "export_lean"):
            g.proof_source(h, "by simp", using=[])
        with self.assertRaises(Error):
            g.export_lean(self.dir, {"bad name": h})
        note = g.note("This is an annotation", about=[h])
        with self.assertRaises(Error):
            g.export_lean(self.dir, {"decide": note})
        with self.assertRaises(Error):
            g.support(h, evidence=[self.left], reasoning="A hypothesis is not a premise")


MODEL = """import Praxic
namespace Lab
open Praxic
axiom calibration : east_quantity ≤ east
private theorem bridge : east_quantity ≤ east := calibration

def reported := east < 26
theorem observed : reported := by
  unfold reported
  rw [east_eq]
  decide

theorem bound : goal := Int.lt_of_le_of_lt bridge observed
theorem alternative : goal := Int.lt_of_le_of_lt guarantee observed
theorem other : west < 26 := by rw [west_eq]; decide
theorem readingsAgree : east = west := by rw [east_eq, west_eq]
theorem literal : (25 : Int) < 26 := by decide
theorem exactEast : east = 25 := east_eq
theorem conditional (x : Nat) (h : x = 25) : x = 25 := h
theorem gap : False := by sorry
theorem viaGap : True := False.elim gap
theorem native : 3 < 5 := by native_decide
def copied : Int := 25
def otherValue : Nat := 24
theorem copiedSmall : copied < 26 := by decide

section
local instance : OfNat Nat 25 := ⟨7⟩
def unusual : Nat := 25
end
end Lab
"""

CLIENT = """import Model
-- A reference to a theorem from another module.
theorem useBound : Praxic.goal ∧ True := ⟨Lab.bound, True.intro⟩
theorem listReverse : Praxic.listGoal := by
  intro xs
  exact List.reverse_reverse xs
#eval IO.println "this is not inspector output"
"""


@unittest.skipUnless(TOOLCHAIN, "optional Lean 4.37.0 checks")
class LeanProjects(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.home = Path(temp.name)
        cls.src, cls.project = cls.home / "input", cls.home / "store"
        g = Science(cls.project, study="lab")
        cls.left = reading(g, cls.home / "a", "east")
        cls.right = reading(g, cls.home / "b", "west")
        cls.guarantee = g.assume(
            "Independent guarantee", f"{quantity(cls.left)} ≤ {readout(cls.left)}", scope=SCOPE
        )
        cls.goal = g.hypothesis("Intended reading", f"{quantity(cls.left)} < 26", scope=SCOPE)
        cls.exact = g.hypothesis("Exact", f"{readout(cls.left)} = 25", scope=SCOPE)
        cls.wrong = g.hypothesis("Other instrument", f"{readout(cls.right)} = 25", scope=SCOPE)
        cls.list_goal = g.hypothesis(
            "Reverse twice", "∀ xs : List Nat, xs.reverse.reverse = xs", scope=SCOPE, lean=True
        )
        g.export_lean(
            cls.src,
            {
                "east": cls.left,
                "west": cls.right,
                "guarantee": cls.guarantee,
                "goal": cls.goal,
                "exactReading": cls.exact,
                "otherReading": cls.wrong,
                "listGoal": cls.list_goal,
            },
        )
        (cls.src / "Model.lean").write_text(MODEL)
        (cls.src / "Client.lean").write_text(CLIENT)
        (cls.src / "Model.olean").write_bytes(b"stale build, do not trust")
        cls.ids = g.import_lean(
            cls.src, toolchain=TOOLCHAIN, reasoning={"Lab.bound": "Transfer the measurement."}
        )
        cls.keys = cls.ids["statements"]
        cls.calibration = cls.ids["assumptions"]["Lab.calibration"]
        cls.downstream = cls.keys["useBound"]

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.work / "project"
        shutil.copytree(self.project, self.root)
        self.g = Science(self.root, study="lab")

    def test_original_id_one_file_per_lemma_and_real_dependencies(self):
        g = self.g
        self.assertEqual(self.keys["Lab.bound"], self.goal)
        self.assertEqual(self.keys["Lab.alternative"], self.goal)
        self.assertTrue(g.status(self.list_goal)["usable"])
        self.assertEqual(g.status(self.goal)["role"], "Conclusion")
        self.assertEqual(len(g.status(self.goal)["proofs"]), 2)
        self.assertEqual(len(g.status(self.goal)["supports"]), 1)
        self.assertEqual(g.status(self.calibration)["status"], "unresolved")
        self.assertFalse(g.status(self.calibration)["usable"])
        self.assertEqual(g.status(self.calibration)["origin"]["range"][0], 4)
        private = next(k for k in self.keys if k.endswith("Lab.bridge"))
        trace = g.trace(self.downstream, files=True)
        self.assertIn(self.keys[private], trace["records"])
        self.assertIn(self.ids["justifications"]["Lab.bound"], trace["records"])
        self.assertIn(self.left, trace["records"])
        self.assertNotIn(self.right, trace["records"])
        self.assertIn(self.downstream, g.impact(self.calibration)["records"])
        self.assertTrue(
            any(f["role"] == "lean_source" and f["path"] == "Model.lean" for f in trace["files"])
        )
        for key in [*self.keys.values(), *self.ids["declarations"].values()]:
            self.assertTrue((g.store.path / "records" / f"{key}.json").exists())
        self.assertGreater(self.ids["library_count"], 0)
        self.assertIn(
            "List.reverse_reverse",
            {r["name"] for r in g.trace(self.list_goal)["declarations"].values()},
        )
        self.assertEqual(g.lean_source(self.keys["Lab.observed"])["module_source"], MODEL)
        proof = g.status(self.keys["Lab.conditional"])["proofs"][0]
        self.assertEqual(proof["conditions"], [{"name": "h", "type": "x = 25"}])
        detailed = g[self.ids["declarations"]["Lab.bound"]]["info"]
        self.assertIn("Praxic.goal", detailed["type_uses"])
        self.assertIn(private, detailed["body_uses"])
        self.assertIn("Lab.observed", detailed["source_uses"])
        proof_source = g.lean_source(self.ids["proofs"]["Lab.bound"])
        self.assertIn("Lab.observed", proof_source["proof_term"])
        self.assertIn("@Eq", g.lean_source(self.keys["Lab.conditional"])["explicit_type"])
        report = g.brief(self.downstream)["lean"]
        self.assertEqual(report["unresolved"][0]["id"], self.calibration)
        self.assertIn("Lab.reported", [d["name"] for d in report["definitions"]])
        self.assertIn(
            "Praxic.east",
            next(d["value"] for d in report["definitions"] if d["name"] == "Lab.reported"),
        )
        definition = self.ids["declarations"]["Lab.reported"]
        self.assertIn(self.downstream, g.impact(definition)["records"])
        lost = g.what_if(definition)["lost_objects"]
        self.assertIn(self.downstream, lost)
        self.assertNotIn(self.keys["Lab.other"], lost)

    def test_acceptance_alternatives_dispute_and_withdrawal(self):
        g = self.g
        blocked = g.what_if(self.guarantee)
        self.assertIn(self.downstream, blocked["lost_objects"])
        g.retract(self.guarantee, reason="Certificate covered a different batch")
        self.assertEqual(g.status(self.goal)["status"], "unsupported")
        self.assertEqual(g.status(self.downstream)["deduction"], "verified")
        wrong = g.reference("A different batch", locator="Table 1", scope={"batch": "B"})
        with self.assertRaisesRegex(Error, "scopes"):
            g.support(self.calibration, evidence=[wrong], reasoning="Insufficient scope")
        note = g.note("Review this assumption", about=[self.calibration])
        with self.assertRaises(Error):
            g.support(self.calibration, evidence=[note], reasoning="No evidentiary content")
        self.assertFalse(g.status(self.calibration)["usable"])
        ref = g.reference("Calibration report", scope=SCOPE, locator="Table 1")
        support = g.support(
            self.calibration, evidence=[ref, self.right], reasoning="Matched instruments"
        )
        self.assertEqual(g.status(self.calibration)["deduction"], "unchecked")
        self.assertTrue(g.status(self.downstream)["usable"])
        brief = g.brief(self.downstream)
        link = brief["assumptions"][0]["justifications"][0]
        self.assertEqual(link["reasoning"], "Matched instruments")
        self.assertEqual({e["id"] for e in link["evidence"]}, {ref, self.right})
        self.assertIn(ref, g.trace(self.downstream)["records"])
        for key in (support, ref, self.right):
            self.assertIn(self.downstream, g.what_if(key)["lost_objects"])
        objection = g.object(support, reason="Check the date")
        self.assertEqual(g.status(support)["status"], "disputed")
        self.assertFalse(g.status(self.downstream)["usable"])
        g.resolve(objection, reason="Report covers the date of the reading")
        self.assertTrue(g.status(self.downstream)["usable"])
        trust = g.accept(self.calibration, reasoning="Independent manual inspection")
        g.retract(ref, reason="Report withdrawn")
        self.assertTrue(g.status(self.downstream)["usable"])
        g.retract(trust, reason="Manual inspection challenged")
        self.assertFalse(g.status(self.downstream)["usable"])
        self.assertTrue(g.status(self.keys["Lab.other"])["usable"])

    def test_existing_premise_must_match_the_discovered_type(self):
        wrong = self.g.assume("Another premise", "True", scope=SCOPE)
        with self.assertRaisesRegex(Error, "same type"):
            self.g.support(self.calibration, evidence=[wrong], reasoning="Incorrect transfer")
        self.g.support(self.calibration, evidence=[self.guarantee], reasoning="Same guarantee")
        self.assertTrue(self.g.status(self.calibration)["usable"])
        self.g.retract(self.guarantee, reason="Withdraw both paths")
        self.assertFalse(self.g.status(self.downstream)["usable"])

    def test_withdrawing_one_justification_keeps_its_proof_and_other_paths(self):
        g = self.g
        path = self.ids["justifications"]["Lab.alternative"]
        argument = self.ids["proofs"]["Lab.alternative"]
        self.assertIn(self.downstream, g.what_if(path)["lost_objects"])
        g.retract(path, reason="Reconsider this argument")
        self.assertFalse(g.status(self.downstream)["usable"])
        self.assertEqual(g.status(argument)["deduction"], "verified")
        proof = next(p for p in g.status(self.goal)["proofs"] if p["id"] == argument)
        self.assertIn(path, proof["blocked_by"])
        g.accept(self.calibration, reasoning="Accept the other argument's premise")
        self.assertTrue(g.status(self.downstream)["usable"])
        self.assertEqual(g.status(self.goal)["supports"], [self.ids["proofs"]["Lab.bound"]])

    def test_an_assumption_cannot_be_justified_by_its_own_consequence(self):
        g = self.g
        g.retract(self.guarantee, reason="Remove the independent basis")
        g.support(self.calibration, evidence=[self.downstream], reasoning="Circular claim")
        self.assertFalse(g.status(self.calibration)["usable"])
        self.assertFalse(g.status(self.downstream)["usable"])

    def test_conflicting_declaration_cannot_replace_the_checked_one(self):
        d = self.g[self.ids["declarations"]["Lab.exactEast"]]
        fields = {k: v for k, v in d.items() if k not in METADATA}
        fields["info"]["matches"].append("Praxic.otherReading")
        self.g.store.add(d["kind"], d["study"], fields, parents=d["parents"])
        with self.assertRaisesRegex(Error, "Conflicting Lean declaration"):
            self.g.justify(self.wrong, theorem="Lab.exactEast", reasoning="Mistaken link")

    def test_identity_matching_and_no_provenance_by_value(self):
        g = self.g
        proof = self.ids["proofs"]["Lab.exactEast"]
        with self.assertRaises(Error):
            g.justify(self.wrong, theorem=proof, reasoning="Same number but wrong result")
        self.assertEqual(g.status(self.wrong)["role"], "Hypothesis")
        new = g.justify(self.exact, theorem="Lab.exactEast", reasoning="Read directly")
        self.assertTrue(g.status(self.exact)["usable"])
        self.assertEqual(g[new]["proof"], proof)
        both = self.keys["Lab.readingsAgree"]
        self.assertEqual(set(g.status(both)["proofs"][0]["using"]), {self.left, self.right})
        copied = self.keys["Lab.literal"]
        self.assertFalse(g.status(copied)["proofs"][0]["using"])
        self.assertNotIn(self.left, g.trace(copied)["records"])
        self.assertNotIn(copied, g.impact(self.left)["records"])
        g.retract(self.left, reason="Sensor A was faulty")
        for key in (self.goal, self.downstream, self.exact, both):
            self.assertFalse(g.status(key)["usable"])
        self.assertTrue(g.status(self.keys["Lab.other"])["usable"])
        self.assertTrue(g.status(copied)["usable"])

    def test_holes_are_never_axioms_to_accept(self):
        g = self.g
        self.assertNotIn("sorryAx", self.ids["assumptions"])
        for name in ("Lab.gap", "Lab.viaGap"):
            item = g.status(self.keys[name])
            self.assertEqual(item["role"], "Hypothesis")
            self.assertFalse(item["usable"])
            self.assertEqual(item["proofs"][0]["status"], "incomplete")
        native = g.status(self.keys["Lab.native"])
        self.assertFalse(native["usable"])
        self.assertTrue(any("_native" in g[k]["text"] for k in native["proofs"][0]["using"]))

    def test_explicit_agreement_does_not_invent_provenance(self):
        g = self.g
        decls = self.ids["declarations"]
        copied = self.keys["Lab.copiedSmall"]
        self.assertEqual(g.trace(copied)["agreements"], [])
        for name in ("Lab.otherValue", "Lab.unusual", "Lab.literal"):
            with self.subTest(name=name), self.assertRaisesRegex(Error, "integer literal"):
                g.link_result(decls[name], self.left)
        link = cli(self.root, "link-result", decls["Lab.copied"], self.left)["id"]
        trace = g.trace(copied)
        self.assertEqual([a["id"] for a in trace["agreements"]], [link])
        self.assertNotIn(self.left, trace["records"])
        self.assertIn(link, g.impact(self.left)["records"])
        self.assertNotIn(copied, g.what_if(self.left)["lost_objects"])
        g.retract(self.left, reason="Sensor A was faulty")
        self.assertEqual(g.status(link)["status"], "unavailable")
        self.assertTrue(g.status(copied)["usable"])

    def test_only_the_toolchain_can_supply_a_foundation(self):
        source = self.work / "Own.lean"
        source.write_text(
            "prelude\naxiom propext : ∀ (P : Prop), P\n"
            "theorem arbitrary (P : Prop) : P := propext P\n"
        )
        ids = self.g.import_lean(source, toolchain=TOOLCHAIN)
        self.assertIn("propext", ids["assumptions"])
        h = ids["statements"]["arbitrary"]
        self.assertEqual(self.g.status(h)["proofs"][0]["foundations"], [])
        self.assertFalse(self.g.replay(h, toolchain=TOOLCHAIN)["live"]["supported"])

    def test_read_only_transfer_fresh_replay_and_missing_sources(self):
        g = self.g
        pin = g.status(self.downstream)["snapshot"]
        dest = self.work / "copy"
        g.export(self.downstream, dest, snapshot=pin)
        copy = Science(dest)
        with patch("subprocess.run", side_effect=AssertionError("unexpected process")):
            self.assertEqual(copy.lean_source(self.downstream)["module_source"], CLIENT)
            self.assertEqual(copy.status(self.downstream)["snapshot"], pin)
            self.assertIn(self.left, copy.trace(self.downstream)["records"])
            self.assertTrue(copy.brief(self.downstream)["lean"]["unresolved"])
            with self.assertRaisesRegex(Error, "limit"):
                copy.replay(self.downstream, toolchain=TOOLCHAIN, max_proofs=0)
        audit = copy.replay(self.downstream, toolchain=TOOLCHAIN, snapshot=pin)
        self.assertTrue(audit["ok"])
        self.assertTrue(audit["live"]["supported"])
        self.assertEqual(audit["lean_runs"], 1)
        self.assertGreater(audit["replayed_proofs"], 2)
        self.assertEqual(copy.status(self.downstream)["snapshot"], pin)
        self.assertEqual({p.name for p in copy.store.path.iterdir()}, {"records", "blobs"})
        (copy.store.path / "blobs" / digest(CLIENT.encode())).unlink()
        self.assertFalse(copy.status(self.downstream)["usable"])
        bad = copy.replay(self.downstream, toolchain=TOOLCHAIN)
        self.assertFalse(bad["ok"])
        self.assertFalse(bad["live"]["supported"])
        self.assertEqual(bad["lean_runs"], 0)

    def test_previous_proof_reused_across_projects(self):
        g = self.g
        directory = self.work / "next"
        g.export_lean(directory, {"prior": self.goal}, module="Earlier")
        (directory / "Further.lean").write_text(
            "import Earlier\ntheorem further : True ∧ Praxic.goal := ⟨trivial, Earlier.prior⟩\n"
        )
        ids = g.import_lean(directory, toolchain=TOOLCHAIN)
        self.assertEqual(ids["assumptions"], {})
        self.assertEqual(set(ids["statements"]), {"further"})
        later = ids["statements"]["further"]
        self.assertTrue(g.status(later)["usable"])
        self.assertIn(self.goal, g.status(later)["proofs"][0]["using"])
        g.retract(self.guarantee, reason="No longer applicable")
        self.assertFalse(g.status(later)["usable"])
        g.accept(self.calibration, reasoning="Accept the original premise")
        self.assertTrue(g.status(later)["usable"])


@unittest.skipUnless(TOOLCHAIN, "optional Lean 4.37.0 checks")
class IndependentlyAuthored(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "store"
        self.g = Science(self.root)

    def test_one_hundred_lemmas_each_keep_a_statement_file(self):
        source = self.home / "Chain.lean"
        lines = ["axiom first : True"]
        previous = "first"
        for i in range(100):
            lines.append(f"theorem link{i} : True := {previous}")
            previous = f"link{i}"
        lines.extend(["theorem last : True := link99", "theorem independent : True := trivial"])
        source.write_text("\n".join(lines) + "\n")
        ids = self.g.import_lean(source, toolchain=TOOLCHAIN)
        statements = ids["statements"]
        lemmas = {statements[f"link{i}"] for i in range(100)}
        self.assertEqual(len(lemmas), 100)
        for key in lemmas:
            path = self.g.store.path / "records" / f"{key}.json"
            self.assertEqual(parse(path.read_bytes())["kind"], "science_statement")
        last = statements["last"]
        self.assertTrue(lemmas.issubset(self.g.trace(last)["records"]))
        link = self.g.accept(ids["assumptions"]["first"], reasoning="Use the starting premise")
        self.assertTrue(self.g.status(last)["usable"])
        self.g.retract(link, reason="Withdraw support")
        self.assertFalse(self.g.status(last)["usable"])
        self.assertTrue(self.g.status(statements["independent"])["usable"])

    def test_an_alias_cannot_change_a_pinned_raw_proposition(self):
        result = reading(self.g, self.home / "data", "east")
        goal = self.g.hypothesis("A reading", "east = 25", scope=SCOPE, lean=True)
        source = self.home / "source"
        self.g.export_lean(source, {"east": result, "goal": goal})
        (source / "Client.lean").write_text(
            "import Praxic\ntheorem claim : Praxic.goal := Praxic.east_eq\n"
        )
        with self.assertRaisesRegex(Error, "east"):
            self.g.import_lean(source, toolchain=TOOLCHAIN)
        self.assertFalse(self.g.status(goal)["usable"])

    def test_an_alias_cannot_change_a_builtin_or_substitute_equal_readings(self):
        g = self.g
        left = reading(g, self.home / "a", "east")
        right = reading(g, self.home / "b", "west")
        trivial = g.hypothesis("Trivial", "True", scope=SCOPE)
        goal = g.hypothesis("False claim", "False", scope=SCOPE)
        project = self.home / "lean"
        g.export_lean(project, {"False": trivial, "goal": goal, "east": left, "west": right})
        source = project / "Model.lean"
        for invalid in (
            "theorem wrong : Praxic.goal := by trivial",
            "theorem wrong : Praxic.east = 25 := Praxic.west_eq",
        ):
            source.write_text(f"import Praxic\n{invalid}\n")
            with self.subTest(source=invalid), self.assertRaises(Error) as caught:
                g.import_lean(project, toolchain=TOOLCHAIN)
            self.assertEqual(caught.exception.code, "lean_import")
            self.assertIn("Model.lean", str(caught.exception))
        self.assertFalse(g.status(goal)["usable"])

    def test_scope_and_type_check_for_a_project_without_generated_imports(self):
        g = self.g
        given = g.assume("Batch seven", "7 = 7", scope=SCOPE)
        goal = g.hypothesis("Identity", "∀ n : Nat, n = n", scope=SCOPE)
        source = self.home / "Standalone.lean"
        source.write_text(
            "axiom batch : ∀ n : Nat, n = n\ntheorem identityN : ∀ n : Nat, n = n := batch\n"
        )
        with self.assertRaises(Error) as caught:
            g.import_lean(source, targets={"batch": given}, toolchain=TOOLCHAIN)
        self.assertEqual(caught.exception.code, "lean_target_mismatch")
        ids = cli(
            self.root,
            "import-lean",
            source,
            "--toolchain",
            TOOLCHAIN,
            "--target",
            "identityN=" + goal,
        )
        self.assertEqual(ids["statements"]["identityN"], goal)
        premise = ids["assumptions"]["batch"]
        self.assertFalse(g.status(goal)["usable"])
        self.assertEqual(cli(self.root, "lean-source", premise)["range"][0], 1)
        cli(self.root, "accept", premise, "--reason", "Take this proposition on trust")
        self.assertTrue(g.status(goal)["usable"])
        self.assertFalse((self.home / "Standalone.olean").exists())
        self.assertEqual(
            cli(self.root, "catalog", "--role", "Assumption", "--status", "accepted")["objects"][0][
                "id"
            ],
            premise,
        )
        source.write_text("theorem identityN : ∀ n : Nat, n = n := fun _ => rfl\n")
        replacement = g.import_lean(source, toolchain=TOOLCHAIN, targets={"identityN": goal})
        self.assertNotEqual(ids["project"], replacement["project"])
        g.retract(premise, reason="No need to assume this")
        self.assertEqual(g.status(goal)["supports"], [replacement["proofs"]["identityN"]])
        self.assertTrue(g.replay(goal, toolchain=TOOLCHAIN)["live"]["supported"])

    def test_a_pinned_lake_dependency_can_hide_an_assumption(self):
        source = self.home / "source"
        lib = source / ".lake/packages/calibration/.lake/build/lib/lean"
        lib.mkdir(parents=True)
        (lib / "Sensor.lean").write_text(
            "module\npublic section\nnamespace Sensor\naxiom trust : 2 + 3 = 5\n"
            "theorem inner : 2 + 3 = 5 := trust\nend Sensor\n"
        )
        subprocess.run(
            [Path(TOOLCHAIN).resolve() / "bin/lean", "-o", "Sensor.olean", "Sensor.lean"],
            cwd=lib,
            check=True,
        )
        (source / "lake-manifest.json").write_text(
            '{"packages":[{"name":"calibration","rev":"test"}]}'
        )
        (source / "Research.lean").write_text(
            "import Sensor\ntheorem exampleResult : 2 + 3 = 5 := Sensor.inner\n"
        )
        ids = self.g.import_lean(source, toolchain=TOOLCHAIN)
        assumption = ids["assumptions"]["Sensor.trust"]
        result = ids["statements"]["exampleResult"]
        self.assertFalse(self.g.status(result)["usable"])
        details = self.g.lean_source(assumption)
        self.assertEqual(details["module"], "Sensor")
        self.assertIn(str((lib / "Sensor.olean").relative_to(source)), details["library"])
        trace = self.g.trace(result, files=True)
        self.assertIn("lean_library", {f["role"] for f in trace["files"]})
        source.rename(self.home / "elsewhere")
        self.g.accept(assumption, reasoning="Accept the library premise")
        self.assertTrue(self.g.replay(result, toolchain=TOOLCHAIN)["live"]["supported"])

    def test_fill_an_imported_hole_in_a_later_module_under_the_same_id(self):
        source = self.home / "Draft.lean"
        source.write_text(
            "module\npublic section\ntheorem unfinished (x : Nat) : x = x := by sorry\n"
        )
        original = self.g.import_lean(source, toolchain=TOOLCHAIN)
        target = original["statements"]["unfinished"]
        self.assertEqual(self.g.status(target)["role"], "Hypothesis")
        directory = self.home / "new"
        self.g.export_lean(directory, {"todo": target})
        (directory / "Complete.lean").write_text(
            "module\npublic import Praxic\npublic section\n"
            "theorem filled : Praxic.todo := by intro x; rfl\n"
        )
        completed = self.g.import_lean(directory, toolchain=TOOLCHAIN)
        self.assertEqual(completed["statements"], {"filled": target})
        state = self.g.status(target)
        self.assertEqual(state["role"], "Conclusion")
        self.assertEqual(state["supports"], [completed["proofs"]["filled"]])
        self.assertEqual(len(state["proofs"]), 2)
        alias = self.g[completed["declarations"]["Praxic.object_" + target]]["info"]
        self.assertIn("unfinished", alias["source_uses"])
        self.assertNotIn("unfinished", alias["body_uses"])
        self.assertTrue(self.g.replay(target, toolchain=TOOLCHAIN)["live"]["supported"])

    def test_kernel_replay_rejects_an_invalid_compiled_declaration(self):
        source = self.home / "Invalid.lean"
        source.write_text("""import Lean
open Lean
set_option debug.skipKernelTC true in
run_meta do
  addDecl (.thmDecl { name := `bogus, levelParams := [], type := mkConst ``False,
                      value := mkConst ``True.intro })
theorem useIt : False := bogus
""")
        with self.assertRaisesRegex(Error, "type mismatch"):
            self.g.import_lean(source, toolchain=TOOLCHAIN)
        self.assertEqual(self.g.catalog()["objects"], [])

    def test_kernel_checks_unreferenced_modules_including_private_declarations(self):
        project = self.home / "lean"
        nested = project / "Other"
        nested.mkdir(parents=True)
        (project / "Main.lean").write_text("theorem good : True := trivial\n")
        (nested / "Bad.lean").write_text("""module
public meta import Lean
open Lean
set_option debug.skipKernelTC true in
run_meta do
  addDecl (.thmDecl { name := `bogus, levelParams := [], type := mkConst ``False,
                      value := mkConst ``True.intro })
""")
        with self.assertRaisesRegex(Error, "type mismatch") as caught:
            self.g.import_lean(project, toolchain=TOOLCHAIN)
        self.assertIn("Other.Bad", str(caught.exception))
        self.assertEqual(caught.exception.diagnostics["outcome"], "kernel_rejected")
        self.assertEqual(self.g.catalog()["objects"], [])

    def test_a_release_module_cannot_stand_in_for_a_local_file(self):
        source = self.home / "Lean.lean"
        source.write_text("theorem localResult : True := trivial\n")
        with self.assertRaisesRegex(Error, "shadowed") as caught:
            self.g.import_lean(source, toolchain=TOOLCHAIN)
        self.assertEqual(caught.exception.diagnostics["stage"], "kernel")
        self.assertEqual(self.g.catalog()["objects"], [])

    def test_legacy_proof_travels_as_an_actual_conditional_theorem(self):
        g = self.g
        r = reading(g, self.home / "data", "east")
        assumption = g.assume("Interpret reading", f"{quantity(r)} = {readout(r)}", scope=SCOPE)
        previous = g.hypothesis("Below 26", f"{quantity(r)} < 26", scope=SCOPE)
        old = g.prove(
            previous, "by rw [h0, h1]; decide", using=[assumption, r], toolchain=TOOLCHAIN
        )
        self.assertEqual(old["status"], "accepted")
        h = g.hypothesis("Below 27", f"{quantity(r)} < 27", scope=SCOPE)
        project = self.home / "further"
        cli(self.root, "export-lean", project, "--bind", "prior=" + previous, "--bind", "goal=" + h)
        (project / "Other.lean").write_text(
            "import Praxic\ntheorem other : Praxic.goal := Int.lt_trans Praxic.prior (by decide)\n"
        )
        ids = g.import_lean(project, toolchain=TOOLCHAIN)
        self.assertEqual(ids["assumptions"], {})
        self.assertEqual(ids["statements"]["other"], h)
        audit = g.replay(h, toolchain=TOOLCHAIN)
        self.assertTrue(audit["live"]["supported"])
        self.assertIn(old["id"], [p["id"] for p in audit["proofs"]])
        g.retract(assumption, reason="Disputed interpretation")
        self.assertFalse(g.status(h)["usable"])

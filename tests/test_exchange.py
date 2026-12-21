"""Reversible Lean exchange: targets, groups, alias lemmas, safe files and diagnostics."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client, lean_exchange, lean_graph, lean_project, protocol
from praxic_evidence.graph import View
from praxic_evidence.science import Science, quantity, readout
from praxic_evidence.store import Error

TOOLCHAIN = os.environ.get("PRAXIC_LEAN_TOOLCHAIN")
SCOPE = {"batch": "A", "unit": "ticks"}


def readings(graph, home, values, scope=SCOPE, name="values.json"):
    """One file, one Result per key. Equal values still get distinct Results."""
    path = home / name
    path.write_text(json.dumps(values))
    file = graph.file_result(source=path, text=f"Readings in {name}", scope=scope)
    return {
        key: graph.measure(file, case=key, metric="ticks", pointer="/" + key, unit="ticks")
        for key in values
    }


def attempts(graph):
    return View(graph.store).by_kind[lean_graph.ATTEMPT]


def stored(graph):
    """The snapshot pin and every file under the store, to show a call changed nothing."""
    files = sorted(str(p.relative_to(graph.store.path)) for p in graph.store.path.rglob("*"))
    return View(graph.store).snapshot, files


class Exports(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.home / "store")
        self.r = readings(self.g, self.home, {"a": 25, "b": -3, "c": 7})
        self.dir = self.home / "lean"

    def test_target_alone_without_proofs_or_support(self):
        g, r = self.g, self.r
        goal = g.hypothesis("Below 26", f"{quantity(r['a'])} < 26", scope=SCOPE)
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            spec = g.export_lean(self.dir, {}, targets={"goal": goal})
        self.assertEqual(g[spec["id"]]["proofs"], {})
        self.assertEqual(g[spec["id"]]["targets"], {"goal": goal})
        text = (self.dir / "Praxic.lean").read_text()
        self.assertIn(f"def target_{goal} : Prop :=", text)
        self.assertIn(f"abbrev goal := @target_{goal}", text)
        self.assertNotIn("axiom", text)
        self.assertEqual(spec["bindings"]["Praxic.goal"], {"object": goal, "role": "hypothesis"})
        # The proposition uses an unexported reading, so the restatement names it directly.
        self.assertIn("theorem goal_spec : goal ↔ ((_root_.PraxicData.quantity", text)
        files = lean_project.sources(self.dir)
        self.assertEqual(lean_exchange.infer_scope(View(g.store), files), SCOPE)
        self.assertEqual(lean_exchange.recognize(View(g.store), files, SCOPE)[0], [spec["id"]])
        with self.assertRaisesRegex(Error, "only a statement"):
            g.export_lean(self.home / "x", {}, targets={"goal": r["a"]})
        other = g.hypothesis("Elsewhere", "True", scope="batch B")
        with self.assertRaises(Error) as caught:
            g.export_lean(self.home / "y", {"a": r["a"]}, targets={"goal": other})
        self.assertEqual(caught.exception.code, "scope_mismatch")
        g.retract(goal, reason="Replaced by a stricter bound")
        with self.assertRaisesRegex(Error, "withdrawn"):
            g.export_lean(self.home / "z", {}, targets={"goal": goal})
        with self.assertRaisesRegex(Error, "names"):
            g.export_lean(self.home / "w", {})

    def test_ordered_groups_follow_their_members(self):
        g, r = self.g, self.r
        names = {"a": r["a"], "b": r["b"], "c": r["c"]}
        spec = g.export_lean(
            self.dir,
            names,
            groups={"xs": ["c", "a", "b", "a"], "ts": [("a", "b", "c"), ["c", "b", "a"]]},
        )
        text = (self.dir / "Praxic.lean").read_text()
        self.assertIn("def xs : List Int := [c, a, b, a]", text)
        self.assertIn("theorem xs_eq : xs = ([7, 25, -3, 25] : List Int) := by", text)
        self.assertIn("simp only [c_eq, a_eq, b_eq]", text)
        self.assertIn("def ts : List (Int × Int × Int) := [(a, b, c), (c, b, a)]", text)
        self.assertIn("([(25, -3, 7), (7, -3, 25)] : List (Int × Int × Int))", text)
        self.assertNotIn("axiom xs", text)
        self.assertEqual(
            spec["bindings"]["Praxic.xs"],
            {"objects": [r["c"], r["a"], r["b"], r["a"]], "role": "group", "shape": "list"},
        )
        self.assertEqual(spec["bindings"]["Praxic.ts_eq"]["role"], "group_equality")
        self.assertEqual(g[spec["id"]]["groups"]["ts"], [["a", "b", "c"], ["c", "b", "a"]])
        goal = g.hypothesis("A statement", "True", scope=SCOPE)
        invalid = [
            ({"xs": ["a", "missing"]}, names, "not an exported name"),
            ({"xs": []}, names, "ordered list"),
            ({"xs": [["a", "b"]]}, names, "three"),
            ({"xs": ["a", ["a", "b", "c"]]}, names, "aliases or triples"),
            ({"xs": ["a", "goal"]}, {**names, "goal": goal}, "integer Result"),
            ({"a": ["b"]}, names, "collide"),
            ({"at": ["a"]}, names, "keywords"),
            ({}, {**names, "a_eq": r["b"]}, "collide"),
            ({}, {"PraxicData": r["a"]}, "keywords"),
            ({}, {f"object_{r['a']}": r["a"]}, "generated names"),
        ]
        for groups, chosen, message in invalid:
            with (
                self.subTest(groups=groups, names=list(chosen)),
                self.assertRaisesRegex(Error, message),
            ):
                g.export_lean(self.home / "bad", chosen, groups=groups)
        self.assertFalse((self.home / "bad").exists())

    def test_restated_premise_uses_the_aliases_unless_a_name_is_captured(self):
        g, r = self.g, self.r
        interp = g.assume(
            "Recorded totals are the intended ones",
            f"{quantity(r['a'])} = {readout(r['a'])} ∧ {quantity(r['b'])} = {readout(r['b'])}",
            scope=SCOPE,
        )
        spec = g.export_lean(self.dir, {"base": r["a"], "trial": r["b"], "scoring": interp})
        text = (self.dir / "Praxic.lean").read_text()
        self.assertIn(
            "theorem scoring_spec : (base_quantity = base ∧ trial_quantity = trial) := scoring",
            text,
        )
        self.assertEqual(spec["bindings"]["Praxic.scoring_spec"]["object"], interp)
        self.assertEqual(spec["bindings"]["Praxic.scoring_spec"]["role"], "assumption")
        bounded = g.assume("Bounded", f"min {readout(r['a'])} 3 = 3", scope=SCOPE)
        g.export_lean(self.home / "captured", {"min": r["a"], "bound": bounded})
        captured = (self.home / "captured" / "Praxic.lean").read_text()
        self.assertNotIn("bound_spec", captured)

    def test_legacy_export_record_renders_unchanged(self):
        g, key = self.g, self.r["a"]
        spec = g.store.add(
            "lean_export",
            g.study,
            {"names": {"a": key}, "module": "Praxic", "proofs": {}},
            parents=[key],
        )
        files, _ = lean_exchange._module(View(g.store), spec)
        number = int(key, 16)
        expected = f"""-- Praxic export {spec["id"]}
module
public import PraxicData
public section
@[expose] section
set_option autoImplicit false

namespace Praxic
abbrev readout_{key} := PraxicData.readout {number}
abbrev quantity_{key} := PraxicData.quantity {number}
axiom object_{key} : readout_{key} = (25 : Int)
abbrev a := readout_{key}
abbrev a_quantity := quantity_{key}
theorem a_eq : a = (25 : Int) := object_{key}
end Praxic
"""
        self.assertEqual(files["Praxic.lean"].decode(), expected)
        self.assertEqual(set(files), {"Praxic.lean", "PraxicData.lean"})
        self.assertEqual(lean_exchange.recognize(View(g.store), files, SCOPE)[0], [spec["id"]])

    def test_generated_files_are_never_replaced(self):
        g, r = self.g, self.r
        names = {"east": r["a"]}
        spec = g.export_lean(self.dir, names)
        self.assertEqual(g.export_lean(self.dir, names), spec)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), spec["files"])
        target = self.dir / "Praxic.lean"
        generated = target.read_bytes()
        target.write_bytes(generated.replace(b"25 : Int", b"24 : Int"))
        with self.assertRaisesRegex(Error, "overwrite"):
            g.export_lean(self.dir, names)
        with self.assertRaises(Error) as caught:
            lean_exchange.recognize(View(g.store), lean_project.sources(self.dir), SCOPE)
        self.assertEqual(caught.exception.code, "lean_binding_mismatch")
        self.assertEqual(caught.exception.diagnostics["changed"], ["Praxic.lean"])
        self.assertEqual(caught.exception.diagnostics["export"], spec["id"])
        target.write_bytes(generated)
        # A different export to the same module checks every file before writing any.
        other = self.home / "other"
        other.mkdir()
        (other / "Praxic.lean").write_text("-- hand written\n")
        with self.assertRaisesRegex(Error, "overwrite"):
            g.export_lean(other, {"west": r["b"]})
        self.assertEqual([p.name for p in other.iterdir()], ["Praxic.lean"])
        linked = self.home / "linked"
        linked.mkdir()
        (linked / "PraxicData.lean").symlink_to(self.home / "outside.lean")
        with self.assertRaisesRegex(Error, "overwrite"):
            g.export_lean(linked, names)
        self.assertFalse((self.home / "outside.lean").exists())

    def test_refused_exports_leave_the_store_and_pin_unchanged(self):
        g, r = self.g, self.r
        names = {"east": r["a"]}
        edited = self.home / "edited"
        edited.mkdir()
        (edited / "Praxic.lean").write_text("-- hand written\n")
        linked = self.home / "linked"
        linked.mkdir()
        (linked / "PraxicData.lean").symlink_to(self.home / "outside.lean")
        (self.home / "plain").write_text("not a directory\n")
        refusals = [
            (edited, names, {}, "overwrite"),
            (linked, names, {}, "overwrite"),
            (self.home / "plain", names, {}, "overwrite"),
            (self.home / "plain" / "below", names, {}, "overwrite"),
            (self.home / "bad", {"at": r["a"]}, {}, "keywords"),
            (self.home / "bad", {"east": r["a"], "east_eq": r["b"]}, {}, "collide"),
            (self.home / "bad", names, {"module": "PraxicData"}, "module name"),
        ]
        before = stored(g)
        for directory, chosen, options, message in refusals:
            with self.subTest(directory=directory.name, names=list(chosen), **options):
                with self.assertRaisesRegex(Error, message):
                    g.export_lean(directory, chosen, **options)
                self.assertEqual(stored(g), before)
        self.assertEqual((edited / "Praxic.lean").read_text(), "-- hand written\n")
        self.assertFalse((self.home / "bad").exists())
        self.assertFalse((self.home / "outside.lean").exists())

        # A file that appears after the checks still stops the export. Praxic removes
        # what it had already created and keeps the other writer's file.
        work = self.home / "race" / "lean"
        write = lean_exchange._write

        def racing(root, files, created):
            (root / "Praxic.lean").parent.mkdir(parents=True)
            (root / "Praxic.lean").write_text("-- written meanwhile\n")
            write(root, files, created)

        with (
            patch.object(lean_exchange, "_write", racing),
            self.assertRaisesRegex(Error, "overwrite"),
        ):
            g.export_lean(work, names)
        self.assertEqual(stored(g), before)
        self.assertEqual([p.name for p in work.iterdir()], ["Praxic.lean"])

        # If publishing the record fails, the new files and directories go too.
        fresh = self.home / "fresh" / "lean"
        with (
            patch.object(g.store, "add", side_effect=Error("io", "disk full")),
            self.assertRaisesRegex(Error, "disk full"),
        ):
            g.export_lean(fresh, names)
        self.assertEqual(stored(g), before)
        self.assertFalse((self.home / "fresh").exists())

        # A concurrent edit must survive cleanup, even if it kept the same inode.
        def edit_then_fail(*args, **kwargs):
            (fresh / "Praxic.lean").write_text("-- edited during export")
            raise Error("io", "disk full")

        with (
            patch.object(g.store, "add", side_effect=edit_then_fail),
            self.assertRaisesRegex(Error, "disk full"),
        ):
            g.export_lean(fresh, names)
        self.assertEqual((fresh / "Praxic.lean").read_text(), "-- edited during export")
        self.assertEqual(stored(g), before)

        # The ID written into the module is the one the store assigns.
        spec = g.export_lean(self.dir, names)
        self.assertNotEqual(stored(g), before)
        self.assertEqual(g[spec["id"]]["kind"], "lean_export")
        first = (self.dir / "Praxic.lean").read_bytes().split(b"\n", 1)[0]
        self.assertEqual(first, b"-- Praxic export " + spec["id"].encode())
        after = stored(g)
        self.assertEqual(g.export_lean(self.dir, names), spec)
        self.assertEqual(stored(g), after)


DIAGNOSTIC_OUTPUT = """praxic-stage: lean Model.lean
Model.lean:3:37: error: Tactic `decide` proved that the proposition
  25 < 20
is false
Model.lean:4:30: error(lean.unknownIdentifier): Unknown identifier `b_eq`
Model.lean:4:23: error: unsolved goals
⊢ east < 26
Model.lean:5:2: error: Tactic `rewrite` failed: Did not find an occurrence of the pattern
  east
in the target expression
  c < 26

⊢ c < 26
Model.lean:7:8: warning: declaration uses `sorry`
"""

DIAGNOSTIC_SOURCE = b"""import Praxic
open Praxic
theorem small : east < 20 := by rw [east_eq]; decide
private theorem other : east < 26 := by rw [b_eq]
theorem third : c < 26 := by
  rw [east_eq]
theorem gap : False := by sorry
"""


class Diagnostics(unittest.TestCase):
    def test_lean_messages_are_described_not_judged(self):
        report = lean_project.diagnostics(DIAGNOSTIC_OUTPUT, {"Model.lean": DIAGNOSTIC_SOURCE})
        self.assertEqual(report["stage"], "lean")
        self.assertEqual(report["file"], "Model.lean")
        self.assertEqual(report["outcome"], "decide_reported_false")
        self.assertEqual(report["verdict_on_target"], "none")
        kinds = [(m["kind"], m["line"], m.get("near_declaration")) for m in report["messages"]]
        self.assertEqual(
            kinds,
            [
                ("decide_reported_false", 3, "small"),
                ("elaboration_error", 4, "other"),
                ("unsolved_goals", 4, "other"),
                ("tactic_failed", 5, "third"),
                ("sorry", 7, "gap"),
            ],
        )
        first, _, unsolved, rewrite, _ = report["messages"]
        self.assertEqual(first["goal"], "25 < 20")
        self.assertEqual(unsolved["goal"], "⊢ east < 26")
        self.assertEqual(rewrite["goal"], "⊢ c < 26")
        self.assertEqual(report["messages"][1]["name"], "lean.unknownIdentifier")
        kernel = lean_project.diagnostics(
            "praxic-stage: lean A.lean\npraxic-stage: kernel\n(kernel) declaration type mismatch"
        )
        self.assertEqual((kernel["stage"], kernel["outcome"]), ("kernel", "kernel_rejected"))
        self.assertEqual(kernel["messages"], [])
        self.assertIn("(kernel)", kernel["output"])

    def test_failure_history_is_opt_in_and_never_evidence(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        g = Science(home / "store")
        r = readings(g, home, {"a": 25})
        goal = g.hypothesis("Below 26", f"{readout(r['a'])} < 26", scope=SCOPE)
        g.export_lean(home / "lean", {"east": r["a"]}, targets={"goal": goal})
        (home / "lean" / "Model.lean").write_bytes(DIAGNOSTIC_SOURCE)
        before = g.status(goal)
        failure = Error("lean_import", "Model.lean:3:37: error: ...")
        failure.diagnostics = lean_project.diagnostics(
            DIAGNOSTIC_OUTPUT, {"Model.lean": DIAGNOSTIC_SOURCE}
        )
        with patch.object(lean_project, "inspect", side_effect=failure):
            with self.assertRaises(Error) as caught:
                g.import_lean(home / "lean", toolchain="/unused", targets={"small": goal})
            self.assertEqual(attempts(g), [])
            self.assertFalse(hasattr(caught.exception, "attempt"))
            with self.assertRaises(Error) as caught:
                g.import_lean(
                    home / "lean",
                    toolchain="/unused",
                    targets={"small": goal},
                    record_failure=True,
                )
        exc = caught.exception
        self.assertEqual(exc.code, "lean_import")
        self.assertEqual(protocol.failure(exc).exit_code, 4)
        self.assertEqual(exc.diagnostics["outcome"], "decide_reported_false")
        self.assertEqual(exc.diagnostics["attempt"], exc.attempt)
        row = g[exc.attempt]
        self.assertEqual(row["kind"], lean_graph.ATTEMPT)
        self.assertEqual(row["status"], "diagnostic")
        self.assertEqual(row["parents"], [goal])
        self.assertEqual(row["diagnostics"]["verdict_on_target"], "none")
        self.assertEqual(g.store.blob(row["files"]["Model.lean"]), DIAGNOSTIC_SOURCE)
        self.assertIn("Praxic.lean", row["files"])
        after = g.status(goal)
        self.assertEqual(
            {k: after[k] for k in ("role", "status", "deduction", "proofs")},
            {k: before[k] for k in ("role", "status", "deduction", "proofs")},
        )
        with self.assertRaisesRegex(Error, "scientific object"):
            g.status(exc.attempt)
        with self.assertRaises(Error):
            g.support(goal, evidence=[exc.attempt], reasoning="A failure is not evidence")
        operational = Error("lean_unavailable", "No sandbox")
        with (
            patch.object(lean_project, "inspect", side_effect=operational),
            self.assertRaises(Error),
        ):
            g.import_lean(home / "lean", toolchain="/unused", record_failure=True)
        self.assertEqual(len(attempts(g)), 1)


TARGET_PROJECT = """namespace Lab
open Praxic
axiom shaky : east_quantity = east
theorem bound : east_quantity < 26 := by rw [shaky, east_eq]; decide
end Lab
"""

REPAIR = """import Next
import Model
namespace Repair
open Next
axiom calibrated : east_quantity ≤ east
theorem reuse : goal := Lab.bound
theorem fixed : goal :=
  Int.lt_of_le_of_lt calibrated (by rw [east_eq]; decide)
end Repair
"""

BRIDGE = """import Praxic
open Praxic
theorem lower : goal := by
  rw [goal_spec, scoring_spec.1, scoring_spec.2, base_eq, trial_eq]
  decide
def total (xs : List Int) : Int := xs.foldl (· + ·) 0
def med (t : Int × Int × Int) : Int :=
  let (a, b, c) := t
  max (min a b) (min (max a b) c)
theorem parts_total : total parts = 29 := by rw [parts_eq]; decide
theorem medians : trials.map med = [7, 7] := by rw [trials_eq]; decide
theorem mentions : base = base := rfl
theorem literal : (25 : Int) < 26 := by decide
"""


@unittest.skipUnless(TOOLCHAIN, "optional Lean 4.37.0 checks")
class Exchange(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.home / "store", study="lab")

    def test_repair_an_unsupported_imported_target_without_its_old_proof(self):
        g = self.g
        east = readings(g, self.home, {"east": 25})["east"]
        first = self.home / "first"
        g.export_lean(first, {"east": east})
        (first / "Model.lean").write_text("import Praxic\n" + TARGET_PROJECT)
        ids = g.import_lean(first, toolchain=TOOLCHAIN)
        goal, shaky = ids["statements"]["Lab.bound"], ids["assumptions"]["Lab.shaky"]
        trust = g.accept(shaky, reasoning="Trust the scorer for now")
        self.assertTrue(g.status(goal)["usable"])
        g.retract(trust, reason="The scorer was questioned")
        state = g.status(goal)
        self.assertEqual((state["role"], state["status"]), ("Conclusion", "unsupported"))
        with self.assertRaisesRegex(Error, "unsupported conclusion"):
            g.export_lean(self.home / "names", {"prior": goal})
        work = self.home / "repair"
        before = stored(g)
        with self.assertRaisesRegex(Error, "another name"):
            g.export_lean(work, {"east": east}, targets={"goal": goal})
        self.assertFalse(work.exists())
        self.assertEqual(stored(g), before)
        spec = g.export_lean(work, {"east": east}, targets={"goal": goal}, module="Next")
        self.assertEqual(g[spec["id"]]["proofs"], {})
        self.assertEqual(set(spec["carried"]), {"Model.lean", "Praxic.lean", "PraxicData.lean"})
        generated = (work / "Next.lean").read_text()
        self.assertIn(f"def target_{goal} : Prop := (type_of% (@_root_.Lab.bound))", generated)
        self.assertNotIn("abbrev object_", generated)
        (work / "Repair.lean").write_text(REPAIR)
        repaired = g.import_lean(work, toolchain=TOOLCHAIN)
        self.assertEqual(repaired["statements"], {"Repair.reuse": goal, "Repair.fixed": goal})
        reuse, fixed = repaired["proofs"]["Repair.reuse"], repaired["proofs"]["Repair.fixed"]
        # Restating the old proof cites the target itself and can never support it.
        self.assertIn(goal, g[reuse]["using"])
        self.assertFalse(g.status(goal)["usable"])
        bench = g.accept(repaired["assumptions"]["Repair.calibrated"], reasoning="Bench check")
        state = g.status(goal)
        self.assertTrue(state["usable"])
        self.assertIn(fixed, state["supports"])
        old = next(p for p in state["proofs"] if p["id"] == ids["proofs"]["Lab.bound"])
        self.assertFalse(old["current"])
        audit = g.replay(fixed, toolchain=TOOLCHAIN, snapshot=state["snapshot"])
        self.assertTrue(audit["ok"] and audit["live"]["supported"])
        self.assertIn(goal, g.what_if(bench)["lost_objects"])
        usage = lean_graph.usage(View(g.store), fixed)
        self.assertEqual(usage["target"], goal)
        self.assertEqual(usage["readings"][east]["usage"], "value")
        self.assertEqual(list(usage["assumptions"]), [repaired["assumptions"]["Repair.calibrated"]])
        cited = lean_graph.usage(View(g.store), reuse)["statements"][goal]
        self.assertTrue(cited["in_body"])

    def test_alias_lemmas_groups_and_usage_roles(self):
        g = self.g
        r = readings(g, self.home, {"base": 30, "trial": 20, "x": 7, "y": -3, "z": 25})
        scoring = g.assume(
            "Recorded totals are the intended ones",
            f"{quantity(r['base'])} = {readout(r['base'])} ∧ "
            f"{quantity(r['trial'])} = {readout(r['trial'])}",
            scope=SCOPE,
        )
        # Reconstruct a historical record with the previous implicit trust rule.
        row = g[scoring]
        scoring = g.store.add(
            row["kind"], row["study"],
            {k: row[k] for k in ("text", "scope", "proposition")} | {"requires_decision": False},
            parents=row["parents"],
        )["id"]
        goal = g.hypothesis(
            "Lower loss", f"{quantity(r['trial'])} < {quantity(r['base'])}", scope=SCOPE
        )
        work = self.home / "bridge"
        g.export_lean(
            work,
            {"base": r["base"], "trial": r["trial"], "scoring": scoring} | {k: r[k] for k in "xyz"},
            targets={"goal": goal},
            groups={"parts": ["x", "y", "z"], "trials": [["x", "y", "z"], ["z", "x", "y"]]},
        )
        (work / "Bridge.lean").write_text(BRIDGE)
        ids = g.import_lean(work, toolchain=TOOLCHAIN)
        self.assertEqual(
            set(ids["statements"]),
            {"lower", "parts_total", "medians", "mentions", "literal"},
        )
        self.assertEqual(ids["statements"]["lower"], goal)
        # An authored premise without justifications keeps its historical meaning.
        self.assertEqual(g.status(scoring)["status"], "unchecked")
        self.assertTrue(g.status(goal)["usable"])
        view = View(g.store)
        lower = lean_graph.usage(view, ids["proofs"]["lower"])
        self.assertEqual(lower["source"], "elaborated_dependencies")
        for key in ("base", "trial"):
            reading = lower["readings"][r[key]]
            self.assertEqual(reading["usage"], "value")
            self.assertIn("equality", reading["roles"])
            self.assertTrue(reading["in_type"] and reading["in_body"])
        self.assertEqual(list(lower["assumptions"]), [scoring])
        self.assertNotIn(r["x"], lower["readings"])
        parts = lean_graph.usage(view, ids["proofs"]["parts_total"])
        self.assertEqual({k for k in parts["readings"]}, {r["x"], r["y"], r["z"]})
        for reading in parts["readings"].values():
            self.assertEqual(reading["usage"], "value")
            self.assertIn("Praxic.parts_eq", reading["groups"])
        self.assertEqual(parts["groups"]["Praxic.parts"]["objects"], [r["x"], r["y"], r["z"]])
        medians = lean_graph.usage(view, ids["proofs"]["medians"])
        self.assertEqual(
            medians["groups"]["Praxic.trials_eq"]["objects"],
            [r["x"], r["y"], r["z"], r["z"], r["x"], r["y"]],
        )
        p = client.open(g.store.root)
        p.note("Each trial is a triple", about=[ids["statements"]["medians"]])
        pin = p.snapshot()
        with self.assertWarns(UserWarning):
            p.pack(goal, self.home / "lower", snapshot=pin)
            p.pack(ids["proofs"]["medians"], self.home / "medians", snapshot=pin)
        self.assertIn("no acceptance recorded", (self.home / "lower/HANDOFF.md").read_text())
        self.assertFalse(p.review(goal).assumptions[0].requires_decision)
        text = (self.home / "medians/HANDOFF.md").read_text()
        self.assertIn("Each trial is a triple", text)
        self.assertIn("def med ", text)
        self.assertIn("Praxic.trials", text)
        self.assertEqual(text.count("* Triple "), 2)
        self.assertLess(text.index(r["x"]), text.index(r["z"]))
        groups = p.review(ids["proofs"]["medians"], include="legend").symbols.groups
        self.assertEqual(groups[0].objects, medians["groups"]["Praxic.trials"]["objects"])
        mention = lean_graph.usage(view, ids["proofs"]["mentions"])
        self.assertEqual(mention["readings"][r["base"]]["usage"], "mention")
        self.assertEqual(mention["readings"][r["base"]]["roles"], ["readout"])
        self.assertEqual(lean_graph.usage(view, ids["proofs"]["literal"])["readings"], {})
        self.assertEqual(json.loads(json.dumps(lower)), lower)
        total = ids["statements"]["parts_total"]
        self.assertIn(r["y"], g.trace(total)["records"])
        self.assertIn(total, g.impact(r["y"])["records"])
        self.assertEqual(
            set(g.what_if(r["y"])["lost_objects"]) & set(ids["statements"].values()),
            {total, ids["statements"]["medians"]},
        )
        self.assertIn("lean", g.brief(total))
        g.retract(r["y"], reason="One trial was misrecorded")
        for name in ("parts_total", "medians"):
            self.assertFalse(g.status(ids["statements"][name])["usable"])
        self.assertTrue(g.status(goal)["usable"])
        self.assertEqual(g.status(ids["statements"]["parts_total"])["deduction"], "verified")
        audit = g.replay(goal, toolchain=TOOLCHAIN)
        self.assertTrue(audit["ok"] and audit["live"]["supported"])
        g.retract(scoring, reason="The scorer was questioned")
        self.assertFalse(g.status(goal)["usable"])
        self.assertTrue(g.status(ids["statements"]["literal"])["usable"])

    def test_failed_attempts_report_what_lean_said(self):
        g = self.g
        r = readings(g, self.home, {"east": 25})
        goal = g.hypothesis("Below 20", f"{readout(r['east'])} < 20", scope=SCOPE)
        work = self.home / "attempt"
        g.export_lean(work, {"east": r["east"]}, targets={"goal": goal})
        (work / "Model.lean").write_text(
            "import Praxic\nopen Praxic\ntheorem small : goal := by\n"
            "  rw [goal_spec, east_eq]\n  decide\n"
        )
        with self.assertRaises(Error) as caught:
            g.import_lean(work, toolchain=TOOLCHAIN, record_failure=True)
        exc = caught.exception
        self.assertEqual(exc.code, "lean_import")
        self.assertEqual(protocol.failure(exc).exit_code, 4)
        self.assertIn("Model.lean", str(exc))
        self.assertNotIn("praxic-stage", str(exc))
        diagnostics = exc.diagnostics
        self.assertEqual(
            (diagnostics["stage"], diagnostics["file"], diagnostics["outcome"]),
            ("lean", "Model.lean", "decide_reported_false"),
        )
        message = diagnostics["messages"][0]
        self.assertEqual((message["line"], message["near_declaration"]), (5, "small"))
        self.assertEqual(message["goal"], "25 < 20")
        self.assertEqual(diagnostics["verdict_on_target"], "none")
        self.assertEqual(g[exc.attempt]["code"], "lean_import")
        self.assertEqual(g.status(goal)["role"], "Hypothesis")
        (work / "Model.lean").write_text(
            "import Praxic\nopen Praxic\ntheorem small : east < 26 := by rw [east_eq]; decide\n"
        )
        with self.assertRaises(Error) as caught:
            g.import_lean(work, toolchain=TOOLCHAIN, targets={"small": goal})
        exc = caught.exception
        self.assertEqual(exc.code, "lean_target_mismatch")
        self.assertEqual(exc.diagnostics["outcome"], "target_mismatch")
        self.assertEqual(exc.diagnostics["declaration"], "small")
        self.assertEqual(exc.diagnostics["target"], goal)
        self.assertEqual(exc.diagnostics["category"], "theorem")
        self.assertEqual(len(attempts(g)), 1)

    def test_unversioned_export_and_proof_shortcut_still_work(self):
        g = self.g
        east = readings(g, self.home, {"east": 25})["east"]
        interp = g.assume("Interpret", f"{quantity(east)} = {readout(east)}", scope=SCOPE)
        g.accept(interp, reasoning="Test premise")
        goal = g.hypothesis("Below 26", f"{quantity(east)} < 26", scope=SCOPE)
        old = g.prove(goal, "by rw [h0, h1]; decide", using=[interp, east], toolchain=TOOLCHAIN)
        self.assertEqual(old["status"], "accepted")
        used = lean_graph.usage(View(g.store), old["id"])
        # The shortcut is an ordinary Lean project, so usage comes from elaboration.
        self.assertEqual(used["source"], "elaborated_dependencies")
        self.assertEqual(used["readings"][east]["usage"], "value")
        self.assertEqual(list(used["assumptions"]), [interp])
        spec = g.store.add(
            "lean_export",
            g.study,
            {
                "names": {"east": east, "prior": goal},
                "module": "Praxic",
                "proofs": {goal: old["id"]},
            },
            parents=[east, goal, old["id"]],
        )
        files, _ = lean_exchange._module(View(g.store), spec)
        work = self.home / "legacy"
        for name, data in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_bytes(data)
        (work / "Later.lean").write_text(
            "import Praxic\ntheorem later : Praxic.east_quantity < 27 :=\n"
            "  Int.lt_trans Praxic.prior (by decide)\n"
        )
        ids = g.import_lean(work, toolchain=TOOLCHAIN)
        later = ids["statements"]["later"]
        self.assertIn(spec["id"], g[ids["project"]]["exports"])
        self.assertTrue(g.status(later)["usable"])
        self.assertIn(goal, lean_graph.usage(View(g.store), ids["proofs"]["later"])["statements"])
        self.assertTrue(g.replay(later, toolchain=TOOLCHAIN)["live"]["supported"])


if __name__ == "__main__":
    unittest.main()

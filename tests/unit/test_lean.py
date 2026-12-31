import os
import shutil
import unittest
from unittest import mock

from praxic import Error, lean
from tests.helpers import StudyCase

HAVE_LEAN = "PRAXIC_LEAN" in os.environ or shutil.which("lean")


class Exporting(StudyCase):
    def text(self, **names):
        self.study.lean_export("proof", names)
        return (self.root / "proof" / "Praxic.lean").read_text()

    def test_numbers_are_exact(self):
        self.study.value("a", 0.1)
        self.study.value("b", {"x/y": [3, -2]})
        text = self.text(a="a", b="b:/x~1y/1")
        self.assertIn("axiom a_eq : a = 10 / 100", text)
        self.assertIn("axiom b_eq : b = -2", text)

    def test_refuses_what_is_not_a_number_or_not_current(self):
        self.study.value("a", {"x": True})
        for source in ("a", "a:/x", "a:/missing"):
            with self.assertRaisesRegex(Error, "not a number"):
                self.text(a=source)
        self.solver()
        with self.assertRaisesRegex(Error, "not run"):
            self.text(a="solution4")

    def test_does_not_overwrite_your_file(self):
        self.study.value("a", 1)
        self.write("proof/Praxic.lean", "-- mine")
        with self.assertRaisesRegex(Error, "not written by Praxic"):
            self.text(a="a")


@unittest.skipUnless(HAVE_LEAN, "needs Lean, see praxic/guide.md")
class Proving(StudyCase):
    MAIN = """import Praxic
open Praxic
def bound : Rat := 1 / 50
axiom sensor : 0 < timing
theorem small : error < bound := by unfold bound; have := error_eq; grind
theorem quick : timing < 20 := by have := timing_eq; grind
theorem both : error < bound ∧ timing < 20 := ⟨small, quick⟩
theorem positive : 0 < timing ∧ fine := ⟨sensor, fine_holds⟩
theorem goal : accurate := by unfold accurate; have := error_eq; grind
"""

    def setUp(self):
        super().setUp()
        s = self.study
        s.value("error", 0.001)
        s.value("timing", 12)
        s.claim("fine", "The mesh is fine enough")
        s.claim("accurate", "The error is below one percent", lean="error < 1 / 100")
        s.lean_export("proof", {n: n for n in ("error", "timing", "fine", "accurate")})
        self.write("proof/Main.lean", self.MAIN)

    def test_every_theorem_gets_exactly_what_it_used(self):
        report = self.study.lean_check("proof")
        uses = {k: set(v["uses"]) for k, v in report["proved"].items()}
        self.assertEqual(uses, {
            "small": {"error"}, "quick": {"timing"}, "both": {"small", "quick"},
            "positive": {"sensor", "fine"}, "goal": {"error", "meaning:accurate"},
        })
        self.assertEqual(self.roots("both"), {"error", "timing", lean.CHECKER})
        self.assertEqual(
            self.roots("accurate"), {"error", "meaning:accurate", lean.CHECKER}
        )
        self.assertTrue(self.study.check()["current"])

        # A new value touches only the theorems that used it.
        self.study.value("timing", 13)
        self.assertEqual(self.state("small"), "current")
        self.assertEqual(self.state("quick"), "out of date")
        self.assertEqual(self.state("both"), "waiting")
        self.study.lean_check("proof")
        self.assertTrue(self.study.check()["current"])

        # A false one is refused, and the old proof stays out of date.
        self.study.value("timing", 40)
        with self.assertRaisesRegex(Error, "Main.lean"):
            self.study.lean_check("proof")
        self.assertEqual(self.state("quick"), "out of date")

        self.study.withdraw("fine", "It is coarse")
        self.assertEqual(self.state("positive"), "unsupported")

        # Theorems that disappear leave nothing behind, but your claim stays.
        self.study.value("timing", 12)
        self.write("proof/Main.lean", "import Praxic\ntheorem later : 1 = 2 := sorry\n")
        report = self.study.lean_check("proof")
        self.assertEqual(report["unfinished"], ["later"])
        names = {d["name"] for d in self.study.listing()["data"]}
        self.assertNotIn("small", names)
        self.assertNotIn("sensor", names)
        self.assertEqual(self.roots("accurate"), {"accurate"})

    def test_an_input_that_changes_during_the_check(self):
        compile, s = lean._compile, self.study

        def slow(*args):
            found = compile(*args)
            s.value("error", 999)
            return found

        with mock.patch.object(lean, "_compile", slow), self.assertRaisesRegex(Error, "changed during the check"):
            s.lean_check("proof")
        self.assertEqual(s.show("accurate")["state"], "assumed")

    def test_a_theorem_that_is_gone_can_still_be_a_reason(self):
        s = self.study
        s.lean_check("proof")
        s.template("t", "cp {x:path} {o}", outputs=["o"])
        s.ignore("x", because="quick", given={}, template="t")
        self.write("proof/Main.lean", self.MAIN.replace("theorem quick", "theorem fast").replace("⟨small, quick⟩", "⟨small, fast⟩"))
        self.assertIn("quick", s.lean_check("proof")["gone"])
        self.assertEqual(s.show("quick")["state"], "assumed")

    def test_a_proof_replaces_a_judgment(self):
        s = self.study
        s.judge("fine", reasoning="Looks fine", evidence=["error"], who="Ada")
        self.write("proof/Main.lean", "theorem t : 1 + 1 = 2 := rfl\n")
        s.lean_check("proof", proves={"t": "fine"})
        self.assertEqual(self.roots("fine"), {"meaning:fine", lean.CHECKER})
        s.lean_check("proof")  # still knows what t proves
        self.assertEqual(self.roots("fine"), {"meaning:fine", lean.CHECKER})

    def test_a_proof_counts_only_for_the_words_that_were_proved(self):
        s = self.study
        self.write("proof/Main.lean", "theorem t : 1 + 1 = 2 := rfl\n")
        s.lean_check("proof", proves={"t": "fine"})
        s.judge("meaning:fine", reasoning="Read both", evidence="error", who="Ada")
        s.lean_check("proof")
        self.assertEqual((s.show("fine")["state"], s.show("meaning:fine")["state"]), ("current", "current"))
        s.claim("fine", "The mesh is perfect")
        shown = s.show("fine")
        self.assertEqual((shown["state"], shown["reasons"][0]["changed"]), ("out of date", "the text of fine"))
        self.assertIn("praxic prove proof", s.status()["next"])
        s.lean_check("proof")
        self.assertIn("The mesh is perfect", s.show("meaning:fine")["contents"])
        self.assertEqual((s.show("meaning:fine")["state"], s.show("fine")["state"]), ("needs review", "waiting"))
        s.confirm("meaning:fine", who="Ada")
        self.assertEqual(s.show("fine")["state"], "current")
        self.write("proof/Main.lean", "theorem t : 1 + 2 = 3 := rfl\n")
        s.lean_check("proof")
        self.assertEqual(s.show("meaning:fine")["state"], "needs review")

    def test_the_meaning_shows_what_an_exported_name_stands_for(self):
        s = self.study
        s.claim("c", "One is positive", lean="1 > 0")
        s.claim("other", "Two is positive", lean="2 > 0")
        s.lean_export("proof", {"bound": "c", "other": "other"})
        self.write("proof/Main.lean", "import Praxic\ntheorem t : Praxic.bound := by unfold Praxic.bound; decide\n")
        s.lean_check("proof")
        s.judge("meaning:c", reasoning="Read both", evidence="error", who="Ada")
        s.lean_check("proof")
        self.assertEqual((self.state("meaning:c"), self.state("c")), ("current", "current"))
        self.assertIn("1 > 0", s.show("meaning:c")["contents"])
        s.claim("c", "One is positive", lean="1 = 1")
        s.lean_check("proof")
        self.assertEqual((self.state("meaning:c"), self.state("c")), ("needs review", "waiting"))
        s.confirm("meaning:c", who="Ada")
        # Another exported claim in the statement counts as well.
        self.write("proof/Main.lean", "import Praxic\ntheorem t : Praxic.bound ∧ Praxic.other := by unfold Praxic.bound Praxic.other; decide\n")
        s.lean_check("proof", proves={"t": "c"})
        s.confirm("meaning:c", who="Ada")
        s.claim("other", "Two is positive", lean="2 = 2")
        s.lean_check("proof")
        self.assertEqual(self.state("meaning:c"), "needs review")

    def test_meaning_follows_type_constants_even_when_lean_hides_them(self):
        s = self.study
        s.claim("c", "Impossible", lean="1 = 0")
        s.claim("other", "Also impossible", lean="2 = 0")
        s.lean_export("proof", {"cc": "c", "other": "other"})
        self.write("proof/Main.lean", """import Praxic
def Through {p : Prop} : Prop := ¬p
def Alias := Praxic.cc
theorem negated : ¬Praxic.cc := by unfold Praxic.cc; decide
theorem hidden : @Through Alias := by unfold Through Alias Praxic.cc; decide
theorem unrelated : True := by
  have h : ¬Praxic.other := by unfold Praxic.other; decide
  exact False.elim (h Praxic.other_holds)
""")
        targets = {"negated": "first", "hidden": "second", "unrelated": "third"}
        for claim in targets.values():
            s.claim(claim, "As stated")
        s.lean_check("proof", proves=targets)
        for claim in targets.values():
            s.judge(f"meaning:{claim}", reasoning="Read both", evidence="error", who="Ada")
        s.claim("c", "Impossible", lean="3 = 0")
        s.claim("other", "Also impossible", lean="4 = 0")
        s.lean_check("proof")
        for claim in ("first", "second"):
            with self.subTest(claim=claim):
                meaning = f"meaning:{claim}"
                self.assertEqual((self.state(meaning), self.state(claim)), ("needs review", "waiting"))
                self.assertIn("Praxic.cc stands for 3 = 0", s.show(meaning)["contents"])
        self.assertEqual(self.state("meaning:third"), "current")

    def test_hidden_arguments_change_what_a_theorem_or_axiom_says(self):
        s = self.study
        claims = ("meaning:fine", "a", "u", "instanceArg", "levelArg")
        for n in (1, 2):
            self.write("proof/Main.lean", f"""def Through {{n : Nat}} : Prop := n > 0
axiom a : @Through {n}
theorem t : @Through {n} := a
theorem u : @Through {n} := a
class Choice where value : Nat
def one : Choice := ⟨1⟩
def two : Choice := ⟨2⟩
def Positive [c : Choice] : Prop := c.value > 0
theorem instanceArg : @Positive {"one" if n == 1 else "two"} := by unfold Positive; decide
def InUniverse.{{u}} : Prop := Nonempty (Type u)
theorem levelArg : InUniverse.{{{n}}} := ⟨PUnit⟩
""")
            s.lean_check("proof", proves={"t": "fine"})
            if n == 1:
                for claim in claims:
                    s.judge(f"used-{claim}", "I agree", reasoning="Read it", evidence=claim, who="Ada")
        for claim in claims:
            with self.subTest(claim=claim):
                self.assertEqual(self.state(f"used-{claim}"), "needs review")

    def test_a_proof_notices_words_that_move_between_text_and_lean(self):
        s = self.study
        s.claim("c", "One\n1 = 1", lean="∧ True")
        self.write("proof/Main.lean", "theorem t : 1 = 1 ∧ True := by decide\n")
        s.lean_check("proof", proves={"t": "c"})
        before = s.show("c")["reasons"]
        s.claim("c", "One", lean="1 = 1\n∧ True")
        self.assertNotEqual(s.show("c")["reasons"], before)
        self.assertEqual((self.state("c"), s.show("c")["reasons"][0]["changed"]), ("out of date", "the text of c"))

    def test_a_claim_cannot_prove_itself(self):
        self.write("proof/Main.lean",
                   "import Praxic\ntheorem t : Praxic.accurate := Praxic.accurate_holds\n")
        with self.assertRaisesRegex(Error, "depend on itself"):
            self.study.lean_check("proof")
        self.assertEqual(self.roots("accurate"), {"accurate"})

    def test_native_code_is_an_assumption(self):
        self.write("proof/Main.lean", "theorem t : 10 < 20 := by native_decide\n")
        self.study.lean_check("proof")
        self.assertGreater(len(self.roots("t")), 1)

    def test_lake_projects(self):
        self.write("proof/lakefile.toml",
                   'name = "p"\ndefaultTargets = ["Main"]\n[[lean_lib]]\nname = "Main"\n'
                   '[[lean_lib]]\nname = "Praxic"\n')
        report = self.study.lean_check("proof")
        self.assertEqual(report["proved"]["small"]["uses"], ["error"])


if __name__ == "__main__":
    unittest.main()

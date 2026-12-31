"""Decisions that come back, compete, choose badly, or meet what a researcher declared."""

import json
from unittest import mock

from praxic import Error, irrelevant, view
from tests.helpers import StudyCase


def step(name, source=None, use="copy", port="o", **more):
    """A step that copies ``source``, or a value."""
    given = {"inputs": {"x": source}} if source else {"values": {"x": more.pop("x", 1)}}
    return {"use": use, "name": name, **given, "outputs": {port: more.pop("out", f"{name}.out")}, **more}


class DecisionCase(StudyCase):
    """A decision here only copies a value, so a test can say what it chooses."""

    def setUp(self):
        super().setUp()
        s = self.study
        s.template("copy", "cp {x:path} {o}", outputs=["o"])
        s.template("say", "cp {x:path} {next}", outputs=["next"], chooses="next")
        s.value("one", 1)

    def says(self, name, *steps):
        """Change what the decision called ``name`` chooses. Its output is ``name.next``."""
        self.study.value(f"{name}-steps", list(steps))

    def decide(self, name, *steps):
        self.says(name, *steps)
        self.study.use("say", name=name, inputs={"x": f"{name}-steps"}, outputs={"next": f"{name}.next"})

    def chooser(self, name, chooses):
        """A step that is a decision itself."""
        self.says(chooses[0], *chooses[1:])
        return {"use": "say", "name": name, "inputs": {"x": f"{chooses[0]}-steps"}, "outputs": {"next": f"{name}.next"}}

    def copy(self, name, source):
        self.study.use("copy", name=name, inputs={"x": source}, outputs={"o": f"{name}.out"})

    def consistent(self):
        """Every current step is named by exactly the decision that its trace shows."""
        s = self.study
        for op in s.operations():
            for name in op["outputs"].values():
                if self.state(name) != "current" or not s.is_decision(name):
                    continue
                for chosen in s.show(name)["chose"]:
                    for out in s._operation(chosen)["outputs"].values():
                        by = s.trace(out)["steps"][out].get("chosen_by", name)
                        self.assertEqual(by, name, f"{name} also claims {chosen}")


class Owners(DecisionCase):
    def test_a_decision_that_comes_back_does_not_share_its_step(self):
        s = self.study
        self.decide("root", self.chooser("a", ["a", step("go", "one")]))
        self.assertTrue(s.run()["succeeded"])
        self.says("root")
        self.decide("b", step("go", "one"))
        self.assertTrue(s.run()["succeeded"])  # b takes over what nobody wants any more
        self.assertEqual(s.show("go.out")["chosen_by"], "b.next")
        self.says("root", {"use": "say", "name": "a", "inputs": {"x": "a-steps"}, "outputs": {"next": "a.next"}})
        report = s.run()
        self.assertFalse(report["succeeded"])
        self.assertIn("already a step of b.next", report["not_followed"]["a"])
        self.assertEqual((self.state("a.next"), self.state("go.out")), ("not followed", "current"))
        self.consistent()
        self.says("b")
        self.assertTrue(s.run()["succeeded"])
        self.assertEqual((s.show("go.out")["chosen_by"], self.state("go.out")), ("a.next", "current"))
        self.consistent()

    def test_a_step_can_move_between_a_decision_and_the_one_above_it(self):
        s = self.study
        inner = self.chooser("inner", ["inner", step("go", "one")])
        self.decide("root", inner)
        for direct in (False, True, False, True):
            self.says("root", step("go", "one") if direct else inner)
            report = s.run()
            self.assertTrue(report["succeeded"], report)
            self.assertEqual(self.state("go.out"), "current")
            self.assertEqual(s.show("go.out")["chosen_by"], "root.next" if direct else "inner.next")
            self.consistent()
        self.says("root", inner, step("go", "one"))
        self.assertIn("inner", s.run()["not_followed"])
        self.consistent()

    def test_decisions_can_exchange_their_steps(self):
        s = self.study
        for turn in (("a", "b", "c"), ("b", "c", "a"), ("c", "a", "b"), ("a", "c", "b")):
            for name, one in zip(("d", "e", "f"), turn):
                (self.says if name in s.records.ops else self.decide)(name, step(one, "one"))
            report = s.run()
            self.assertTrue(report["succeeded"], report)
            self.assertEqual([s.show(f"{one}.out")["chosen_by"] for one in turn], ["d.next", "e.next", "f.next"])
            self.consistent()

    def test_a_withdrawn_result_does_not_keep_its_name_from_others(self):
        s = self.study
        self.decide("d", step("a", "one"))
        s.run()
        s.withdraw("a.out", "wrong")
        self.says("d")
        self.decide("e", step("a", "one"))
        report = s.run()
        self.assertEqual((report["current"], self.state("a.out")), (False, "withdrawn"))
        self.assertNotIn("not_followed", report)
        s.restore("a.out")
        self.assertTrue(s.run()["succeeded"])
        self.assertEqual(s.show("a.out")["chosen_by"], "e.next")
        s.withdraw("e.next", "wrong")
        self.decide("f", step("a", "one"))
        self.assertIn("e.next, which is withdrawn", s.run()["not_followed"]["f"])

    def test_steps_of_a_withdrawn_decision_do_not_run(self):
        s = self.study
        self.decide("d", step("a", "one"))
        s.run()
        s.withdraw("d-steps", "I was wrong")
        s.value("one", 2)
        self.copy("b", "a.out")
        for targets in ((), ("b",)):
            report = s.run(*targets)
            self.assertEqual((report["ran"], report["current"], report["succeeded"]), ([], False, not targets))
        s.restore("d-steps")
        self.assertEqual(s.run()["ran"], ["a", "b"])
        s.withdraw("d.next", "I was wrong")
        s.value("one", 3)
        self.assertEqual(s.run()["ran"], [])


    def test_a_claim_that_needs_review_only_stops_a_new_choice(self):
        """See R64."""
        s = self.study
        self.copy("seen", "one")
        s.run()
        s.judge("fine", "All is well", evidence=["seen.out"], who="Ada", reasoning="I looked")
        s.template("rule", ["sh", "-c", "cat {why:path} > /dev/null; cp {x:path} {next}"], outputs=["next"], chooses="next")
        self.says("d", step("a", "one"))
        s.use("rule", name="d", inputs={"x": "d-steps", "why": "fine"}, outputs={"next": "d.next"})
        self.assertTrue(s.run("d")["succeeded"])
        s.value("one", 2)
        self.assertEqual(s.run()["ran"], ["seen"])  # a is equal and shares that run
        self.assertEqual((self.state("fine"), self.state("a.out")), ("needs review", "waiting"))
        self.says("d", step("b", x=2))
        self.assertEqual(s.run()["ran"], ["d"])
        s.confirm("fine", who="Ada")
        self.assertEqual(s.run()["chosen"]["d"]["steps"], ["b"])
        self.assertEqual(self.state("b.out"), "current")


class Circles(DecisionCase):
    def test_a_rule_cannot_read_a_value_of_the_step_it_chooses(self):
        s = self.study
        s.value("steps", [step("a", x=1)])
        s.use("say", name="d", inputs={"x": "steps"}, outputs={"next": "d.next"})
        self.assertTrue(s.run()["succeeded"])
        with self.assertRaisesRegex(Error, "itself"):
            s.use("say", name="d", inputs={"x": "a.x"}, outputs={"next": "d.next"})
        self.assertTrue(s.check()["current"])

    def test_a_decision_cannot_choose_what_it_rests_on(self):
        s = self.study
        self.copy("first", "one")
        s.template("rule", ["sh", "-c", "cat {seen:path} > /dev/null; cp {x:path} {next}"], outputs=["next"], chooses="next")
        for name in ("first", "d"):
            with self.subTest(name):
                own = {"use": "rule", "name": "d", "inputs": {"x": "d-steps", "seen": "first.out"},
                       "outputs": {"next": "d.next"}}
                self.says("d", step("first", "one") if name == "first" else own)
                s.use("rule", name="d", inputs={"x": "d-steps", "seen": "first.out"}, outputs={"next": "d.next"})
                report = s.run()
                self.assertIn("rests on", report["not_followed"]["d"])
                self.assertFalse(report["succeeded"])


class Values(DecisionCase):
    def test_a_value_of_a_step_goes_with_the_choice(self):
        s = self.study
        self.decide("d", step("a", x=7))
        s.run()
        self.copy("b", "a.x")
        self.assertTrue(s.run()["current"])
        self.assertEqual(s.trace("b.out")["steps"]["a.x"]["chosen_by"], "d.next")
        self.assertEqual(self.roots("b.out"), {"d-steps"})
        self.assertIn("b.out", s.affects("d-steps")["loses_support"])
        self.assertIn({"from": "d.next", "to": "a.x", "kind": "chose"}, view.model(s)["edges"])
        self.says("d")
        self.assertEqual(self.state("b.out"), "waiting")
        self.assertEqual(s.plan("b")["run"], ["d"])
        report = s.run("b")
        self.assertEqual((report["not_chosen"], self.state("a.x"), self.state("b.out")),
                         (["b.out"], "no longer chosen", "unsupported"))
        self.assertIn("b.out", s.remove("a", cascade=True)["removed"])

    def test_a_step_can_switch_between_a_value_and_data(self):
        s = self.study
        self.decide("d", step("a", x=1))
        for made in (step("a", "one"), step("a", x=1), step("a", "one")):
            self.says("d", made)
            report = s.run()
            self.assertTrue(report["current"], report)
        self.assertNotIn("a.x", s.names())

    def test_a_step_cannot_turn_its_value_into_independent_data(self):
        s = self.study
        self.decide("d", step("a", x=7))
        s.run()
        self.copy("b", "a.x")
        s.run()
        self.says("d", step("a", "a.x"))
        self.assertIn("a.x", s.run()["not_followed"]["d"])
        self.says("d")
        s.run()
        self.assertEqual((self.state("a.x"), self.state("b.out")), ("no longer chosen", "unsupported"))
        self.assertEqual(s.trace("b.out")["steps"]["a.x"]["chosen_by"], "d.next")

    def test_a_value_as_the_target_asks_its_decision_again(self):
        s = self.study
        self.decide("d", step("a", x=1), step("c", "one"))
        s.run()
        self.says("d", step("a", x=2), step("c2", "one"))
        report = s.run("a.x")
        self.assertEqual((report["ran"], report["succeeded"]), (["d"], True))
        self.assertEqual(s.read("a.x"), b"2")
        self.says("d")
        self.assertEqual(s.run("a.x")["not_chosen"], ["a.x"])


    def test_a_step_that_a_person_takes_over_does_not_lose_where_its_value_came_from(self):
        s = self.study
        self.decide("d", step("a", x=7))
        s.run()
        self.copy("b", "a.x")
        s.run()
        self.says("d")
        s.run()
        self.assertEqual(self.state("b.out"), "unsupported")
        for source in ("one", "a.x"):
            with self.subTest(source), self.assertRaisesRegex(Error, "'a.x' was written in 'a'.* b would"):
                self.copy("a", source)
            self.assertEqual((self.state("a.x"), self.state("b.out")), ("no longer chosen", "unsupported"))
        s.use("copy", name="a", inputs={"x": 7}, outputs={"o": "a.out"})  # now it is this person's value
        self.assertEqual(self.state("b.out"), "current")

    def test_a_value_of_a_step_does_not_become_a_file(self):
        s = self.study
        self.decide("d", step("a", x=7))
        s.run()
        self.write("seven", "7")
        with self.assertRaisesRegex(Error, "'a.x' was written in 'a'"):
            s.file("a.x", "seven")
        self.assertEqual(s.trace("a.x")["steps"]["a.x"]["chosen_by"], "d.next")


class Declared(DecisionCase):
    def test_naming_a_step_of_the_researcher_changes_nothing_in_it(self):
        s = self.study
        s.claim("same", "x does not matter")
        s.template("two", "cp {x:path} {o}", inputs={"n": None}, outputs=["o"])
        s.use("two", name="mine", inputs={"x": "one", "n": irrelevant(4, because="same", given={})},
              outputs={"o": "mine.out"})
        s.run()
        before = s.map(operation="mine")
        self.decide("d", {"use": "two", "name": "mine", "inputs": {"x": "one"}, "values": {"n": 4},
                          "outputs": {"o": "mine.out"}})
        report = s.run()
        self.assertTrue(report["succeeded"], report)
        self.assertEqual(s.map(operation="mine"), before)
        self.assertNotIn("chosen_by", s.show("mine.out"))
        for wrong in ({"values": {"n": 5}}, {"values": {}, "inputs": {"x": "one"}}, {"outputs": {"o": "other"}}):
            self.says("d", {"use": "two", "name": "mine", "inputs": {"x": "one"}, "values": {"n": 4},
                            "outputs": {"o": "mine.out"}, **wrong})
            self.assertIn("by hand", s.run()["not_followed"]["d"])
        self.assertEqual(s.map(operation="mine"), before)


class Contents(DecisionCase):
    def test_going_back_after_the_decision_was_dropped_runs_the_rule_again(self):
        s = self.study
        # A stored copy of its own, so that dropping it does not touch the input.
        s.template("say", ["sh", "-c", "cat {x:path} > {next}; echo >> {next}"], outputs=["next"], chooses="next")
        self.decide("d", step("a", "one"))
        s.run()
        s.drop("d.next")
        self.says("d")
        s.run()
        self.says("d", step("a", "one"))
        report = s.run()
        self.assertTrue(report["succeeded"] and report["current"], report)
        self.assertEqual((report["ran"], self.state("a.out")), (["d"], "current"))

    def test_strange_contents_are_not_followed(self):
        s = self.study
        s.template("raw", "cp {x:path} {next}", outputs=["next"], chooses="next")
        s.file(self.write("bytes", ""))
        s.use("raw", name="r", inputs={"x": "bytes"}, outputs={"next": "r.next"})
        (self.root / "bytes").write_bytes(b'[{"use": "copy", "name": "a", "values": {"x": "\xff"}}]')
        self.assertIn("UTF-8", s.run()["not_followed"]["r"])
        self.assertNotIn("a", s.records.ops)
        for text in ('[{"use": "copy", "name": "a", "values": {"x": "\\ud800"}}]',
                     '[{"use": "copy", "name": "\\ud800", "values": {"x": 1}}]', "[" * 100_000,
                     '[{"use": "copy", "name": "a", "values": {"x": NaN}}]', '[{"use": "copy", "name": ""}]',
                     "[1]", '[{"use": "../x", "name": "a"}]',
                     '[{"use": "copy", "name": "a", "values": {"x": ' + "9" * 5000 + "}}]"):
            with self.subTest(text[:60]):
                self.write("bytes", text)
                report = s.run()
                self.assertEqual((report["succeeded"], list(report["not_followed"])), (False, ["r"]))
                self.assertNotIn("a", s.records.ops)

    def test_only_a_step_that_was_just_dropped_is_announced(self):
        s = self.study
        self.decide("d", step("a", "one"), step("b", "one"))
        s.run()
        self.says("d", step("b", "one"))
        self.assertEqual(s.run()["chosen"]["d"]["dropped"], ["a"])
        s.value("d-steps", " " + json.dumps([step("b", "one")]))
        self.assertEqual(s.run()["chosen"]["d"], {"steps": ["b"]})
        self.assertEqual(self.state("a.out"), "no longer chosen")

    def test_a_result_does_not_lose_its_name_to_a_new_choice(self):
        s = self.study
        self.decide("d", step("a", "one"))
        s.run()
        self.says("d", step("a", "one", out="renamed"))
        report = s.run()
        self.assertIn("a.out", report["not_followed"]["d"])
        self.assertEqual(s.read("a.out"), b"1")
        self.says("d", step("a2", "one", out="renamed"))
        self.assertTrue(s.run()["succeeded"])


    def test_a_name_that_a_dropped_step_still_holds_is_explained(self):
        s = self.study
        self.decide("d", step("a", "one"))
        s.run()
        self.says("d", step("a2", "one", out="a.out"))
        self.assertIn("already produced by 'a'", s.run()["not_followed"]["d"])
        self.says("d")
        s.run()
        self.says("d", step("a2", "one", out="a.out"))
        self.assertIn("no longer chosen. Choose another name, or remove that step with praxic remove a --cascade",
                      s.run()["not_followed"]["d"])
        s.remove("a", cascade=True)
        self.assertTrue(s.run()["succeeded"])


class Outcomes(DecisionCase):
    """What a script learns from ``run``."""

    def test_a_rule_above_the_target_that_writes_nonsense_is_not_hidden(self):
        s = self.study
        self.decide("root", self.chooser("d", ["d", step("a", "one")]))
        s.run()
        self.copy("b", "a.out")
        self.assertTrue(s.run("b")["current"])
        s.value("d-steps", "nonsense")
        for _ in range(2):  # also if nothing is left to run
            report = s.run("b")
            self.assertEqual((report["succeeded"], report["current"]), (False, False))
            self.assertIn("not JSON", report["not_followed"]["d"])

    def test_without_names_only_leftovers_do_not_count(self):
        s = self.study
        self.decide("d", step("a", "one"), step("c", "one"))
        s.run()
        self.says("d", step("c", "one"))
        report = s.run()
        self.assertTrue(report["succeeded"] and report["current"], report)
        self.says("d", step("a", "one"), step("c", "one"))
        s.run()
        self.copy("b", "a.out")
        s.run()
        self.says("d", step("c", "one"))
        report = s.run()
        self.assertEqual((report["succeeded"], report["current"], report["not_chosen"]), (False, False, ["b.out"]))
        self.assertEqual(list(report["problems"]), ["b.out"])

    def test_only_what_is_up_to_date_is_a_success(self):
        """The same answer as ``follow``, see ``Answers`` in its tests.

        Without names it is a success if ``run`` did all that it can do. It cannot review or prove.
        """
        s = self.study
        self.copy("b", "one")
        s.run()
        s.judge("fine", "All is well", evidence=["b.out"], who="Ada", reasoning="I looked")
        self.copy("c", "b.out")
        self.assertTrue(s.run()["succeeded"] and s.run("fine", "c")["succeeded"])
        s.value("one", 2)
        for targets, good, current in ((("fine",), False, False), (("c",), True, True), ((), True, False)):
            report = s.run(*targets)
            self.assertEqual((report["succeeded"], report["current"]), (good, current), targets)
        self.assertEqual(report["problems"]["fine"]["state"], "needs review")
        s.confirm("fine", who="Ada")
        self.assertTrue(s.run()["succeeded"])
        for name, target in (("fine", "fine"), ("one", "c"), ("b.out", "c")):
            s.withdraw(name, "wrong")
            for targets in ((target,), ()):
                report = s.run(*targets)
                self.assertEqual((report["succeeded"], report["current"]), (not targets, False), (name, targets))
                self.assertIn("fine" if target == "fine" else "c.out", report["problems"])
            s.restore(name)
        self.assertTrue(s.run()["succeeded"])

    def test_a_command_that_failed_is_not_tried_under_another_name(self):
        s = self.study
        s.template("bad", ["sh", "-c", f"echo x >> {self.root}/tries; cat {{x:path}} > {{o}}; exit 3"], outputs=["o"])
        self.decide("d", step("a", "one", use="bad"), self.chooser("e", ["e", step("b", "one", use="bad")]))
        report = s.run()
        self.assertEqual((self.root / "tries").read_text(), "x\n")
        self.assertEqual((list(report["failed"]), report["blocked"], report["succeeded"]), (["a"], ["b"], False))
        s.run("a")  # each call is a new try
        self.assertEqual((self.root / "tries").read_text(), "x\nx\n")

    def test_idle_seconds_that_do_nothing_are_mentioned(self):
        self.decide("d", step("a", "one"))
        report = self.study.run("d", idle_seconds=1)
        self.assertRegex(str(report["warnings"]), "idle")

    def test_without_names_a_failure_or_a_dropped_step_still_counts(self):
        s = self.study
        s.claim("open", "Nobody looked at this")
        s.withdraw("open", "a doubt")
        s.template("bad", ["sh", "-c", "cat {x:path} > {o}; exit 3"], outputs=["o"])
        self.decide("d", step("a", "one"))
        self.assertTrue(s.run()["succeeded"])
        self.copy("b", "a.out")
        self.assertTrue(s.run()["succeeded"])
        self.says("d")
        self.assertEqual(s.run()["not_chosen"], ["b.out"])
        s.remove("a", cascade=True)
        self.assertTrue(s.run()["succeeded"])
        s.use("bad", name="z", inputs={"x": "one"}, outputs={"o": "z.out"})
        self.copy("after", "z.out")
        report = s.run()
        self.assertEqual((report["succeeded"], list(report["failed"]), report["blocked"]), (False, ["z"], ["after"]))


class Deleted(DecisionCase):
    """The bytes of a result are gone and cannot be made again."""

    def setUp(self):
        super().setUp()
        # Planning in circles would hold the study lock for ever.
        plan, self.plans = type(self.study)._plan, 0

        def counted(study, *targets, **options):
            self.plans += 1
            self.assertLess(self.plans, 100, "It plans without end")
            return plan(study, *targets, **options)

        change = mock.patch.object(type(self.study), "_plan", counted)
        change.start()
        self.addCleanup(change.stop)

    def broken(self):
        """``k`` has a result without bytes, and its command fails now."""
        s = self.study
        s.template("once", ["sh", "-c", f"echo x >> {self.root}/tries; test ! -e {self.root}/broken && "
                                        "(cat {x:path}; echo k) > {o}"], outputs=["o"])
        s.use("once", name="k", inputs={"x": "one"}, outputs={"o": "k.out"})
        self.copy("user", "k.out")
        self.assertTrue(s.run()["succeeded"])
        s.drop("k.out", "user.out")
        self.write("broken", "")

    def tries(self):
        return len((self.root / "tries").read_text().split())

    def test_a_new_step_that_needs_them_is_blocked(self):
        s = self.study
        self.broken()
        self.copy("n", "k.out")
        self.copy("free", "one")
        self.decide("d", step("m", "k.out"), step("a", "one"))
        for tries in (2, 3):  # one more in each call
            report = s.run("n", "d", "free")
            self.assertEqual((list(report["failed"]), report["succeeded"], self.tries()), (["k"], False, tries))
            self.assertEqual([self.state(n) for n in ("a.out", "free.out", "k.out")], ["current"] * 3)
        (self.root / "broken").unlink()
        self.assertTrue(s.run("n", "d")["succeeded"])
        self.assertEqual(self.tries(), 4)

    def test_what_does_not_need_them_goes_on(self):
        self.broken()
        report = self.study.run()
        self.assertTrue(report["succeeded"] and report["current"], report)
        self.assertEqual(self.tries(), 1)


class Limits(DecisionCase):
    """Equal commands whose steps allow different time or memory."""

    def limited(self):
        for name, resources in (("short", {"seconds": 1}), ("long", {"seconds": 30}), ("small", {"seconds": 30, "memory": 50})):
            self.study.template(name, ["sh", "-c", f"echo x >> {self.root}/tries; sleep 1.5; cat {{x:path}} > {{o}}"],
                                outputs=["o"], resources=resources)

    def tries(self):
        return len((self.root / "tries").read_text().split())

    def test_the_larger_limit_holds_for_all_in_a_batch(self):
        self.limited()
        self.decide("d", step("a", "one", use="short"), step("b", "one", use="long"), step("c", "one", use="small"))
        report = self.study.run("d")
        self.assertTrue(report["succeeded"], report)
        self.assertEqual(self.tries(), 1)

    def test_a_failure_with_less_time_does_not_block_a_step_with_more(self):
        self.limited()
        self.decide("d", step("a", "one", use="short"), self.chooser("e", ["e", step("b", "one", use="long")]))
        report = self.study.run("d")
        self.assertEqual((list(report["failed"]), self.state("b.out")), (["a"], "current"))
        self.assertTrue(self.study.run("d")["succeeded"])  # a takes the result of b
        self.assertEqual(self.tries(), 2)

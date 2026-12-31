"""Go back to what the other study says without losing work of our own."""

import json
import os
from unittest.mock import patch

from praxic import Error, parts
from praxic.cli import main
from tests.helpers import stranded
from tests.scenarios.test_choices import Refinement
from tests.unit.test_parts import PartCase


class DiscardChanges(Refinement, PartCase):
    def setUp(self):
        super().setUp()
        self.mine = self.fresh()

    def bring(self, *, discard_changes=False):
        return self.mine.import_study(self.root, "up", discard_changes=discard_changes)

    def test_try_a_different_tolerance_then_go_back_to_their_choices(self):
        self.refinement()
        self.study.run()
        self.bring()
        mine = self.mine
        mine.value("up/tolerance", 0.01)
        mine.run("up/next-10")
        self.assertIn("--discard-changes", str(self.bring()["warnings"]))
        self.assertEqual(mine.show("up/solution-160")["state"], "current")
        report = self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/tolerance"), b"0.02")
        self.assertNotIn("up/solution-160", mine.names())
        self.assertIn("up/solution-160", report["removed"])
        self.assertIn("up/next-80", report["replaced"])
        self.assertIn("up/tolerance", report["replaced"])
        self.assertEqual(self.bring(discard_changes=True)["replaced"], [])

    def test_both_changed_and_an_addition_that_uses_the_import(self):
        s, mine = self.study, self.mine
        s.value("n", 1)
        s.value("unrelated", "old")
        self.bring()
        mine.value("up/n", 2, about="my try")
        mine.template("up/copy", "cp {x:path} {o}", outputs=["o"])
        mine.use("up/copy", inputs={"x": "up/n"}, outputs={"o": "up/mine"}, name="up/make")
        mine.run()
        s.value("n", 3, about="new")
        s.value("unrelated", "new")
        with self.assertRaisesRegex(Error, "--discard-changes"):
            self.bring()
        self.assertEqual(mine.read("up/unrelated"), b"old")
        report = self.bring(discard_changes=True)
        self.assertEqual(report["replaced"], ["up/n", "up/unrelated"])
        self.assertEqual(report["removed"], ["template up/copy", "up/make", "up/mine"])
        self.assertEqual(mine.read("up/n"), b"3")
        self.assertEqual(mine.data("up/n")["about"], "new")
        self.assertNotIn("up/mine", mine.names())
        self.assertNotIn("up/copy", mine.templates())

    def test_a_whole_extract_removes_what_disappeared_since_the_last_import(self):
        s, mine = self.study, self.mine
        s.value("a", 1)
        s.value("b", 2)
        self.bring()
        s.remove("b")
        whole = self.take()
        ordinary = mine.import_study(whole.root, "up")
        self.assertIn("--discard-changes", str(ordinary.get("warnings")))
        report = mine.import_study(whole.root, "up", discard_changes=True)
        fresh = self.fresh("fresh")
        fresh.import_study(whole.root, "up")
        self.assertEqual(mine.names(), fresh.names())
        self.assertEqual(report["removed"], ["up/b"])

    def test_a_selected_part_spares_tags_and_hiding_on_an_omitted_nested_import(self):
        s, mine, more = self.study, self.mine, self.fresh("more")
        s.value("a", 1)
        self.bring()
        more.value("b", 2)
        more.tag("tb", "b")
        mine.import_study(more.root, "up/more")
        mine.tag("up/more/tb", hide=True)
        mine.tag("up/local", "up/more/b", hide=True)
        tags = mine.tags()
        report = mine.import_study(self.take("a").root, "up", discard_changes=True)
        self.assertEqual(mine.read("up/more/b"), b"2")
        self.assertEqual(mine.tags(), tags)
        self.assertEqual(report["removed"], [])

    def import_steps(self, *, chooses="next", needs_input=False):
        s = self.study
        s.template("pick", "cp {x:path} {next}", outputs=["next"], chooses=chooses)
        source = {"inputs": {"x": "input"}} if needs_input else {"values": {"x": 1}}
        s.value("steps", [{"use": "copy", "name": "step", **source, "outputs": {"o": "out"}}])
        s.use("pick", name="decide", inputs={"x": "steps"}, outputs={"next": "decision"})
        s.run()
        self.bring()

    def follow_only_here(self, *, needs_input=False):
        mine = self.mine
        self.import_steps(needs_input=needs_input)
        self.assertEqual(self.state("decision"), "not followed")
        self.copy(mine, "up/copy")
        if needs_input:
            mine.value("up/input", 1)
        mine.run("up/decision")
        self.assertEqual(mine.show("up/decision")["state"], "current")

    def test_an_ordinary_import_keeps_the_local_following_until_the_decision_changes(self):
        self.follow_only_here()
        for _ in range(2):
            report = self.bring()
            self.assertEqual(self.mine.show("up/decision")["state"], "current")
            self.assertIn("up/decision", report["kept_from_here"])
            self.assertEqual(report["replaced_results"], [])
        self.study.value("steps", [])
        self.study.run("decision")
        report = self.bring()
        self.assertEqual(report["replaced_results"], ["up/decision"])
        self.assertEqual(self.mine.show("up/decision")["chose"], [])
        self.assertEqual(self.bring()["replaced_results"], [])

    def test_a_decision_first_followed_there_arrives_on_the_same_run(self):
        s = self.study
        self.import_steps(chooses=None)
        s.template("pick", "cp {x:path} {next}", outputs=["next"], chooses="next")
        self.copy(s)
        self.assertEqual(s.run()["ran"], ["step"])
        self.assertEqual(self.bring()["kept_from_here"], [])
        self.assertEqual(self.mine.show("up/decision")["state"], "current")
        self.assertEqual(self.mine.read("up/out"), b"1")

    def test_an_older_import_did_not_record_why_the_decision_was_not_followed(self):
        s = self.study
        self.import_steps()
        with self.mine.edit():
            rows = self.mine.records.imported()
            del rows["up/decision"]["was"]["followed"]
            self.mine.records.put_imported(rows)
        self.copy(s)
        s.run()
        self.assertEqual(self.bring()["kept_from_here"], [])
        self.assertEqual(self.mine.show("up/decision")["state"], "current")

    def test_their_following_can_change_without_a_new_run(self):
        self.follow_only_here(needs_input=True)
        self.copy(self.study)
        report = self.study.run("decision")
        self.assertEqual(report["ran"], [])
        self.assertIn("input", report["not_followed"]["decide"])
        self.assertEqual(self.bring()["replaced_results"], ["up/decision"])
        self.assertEqual(self.mine.show("up/decision")["state"], "not followed")
        self.assertEqual(self.bring()["replaced_results"], [])

    def test_the_same_decision_followed_only_here_is_replaced(self):
        self.follow_only_here()
        mine = self.mine
        report = self.bring(discard_changes=True)
        self.assertEqual(mine.show("up/decision")["state"], "not followed")
        self.assertEqual(report["replaced"], ["up/decision"])
        self.assertEqual(self.bring(discard_changes=True)["replaced"], [])

    def test_an_already_removed_template_goes_with_its_last_local_step(self):
        mine = self.mine
        self.study.value("n", 1)
        self.bring()
        self.copy(mine)
        mine.use("copy", name="up/try", inputs={"x": "up/n"}, outputs={"o": "up/out"})
        mine.remove_template("copy")
        self.assertIn("copy", mine.templates())
        self.bring(discard_changes=True)
        self.assertNotIn("copy", mine.templates())

    def test_no_hint_when_the_tag_difference_is_outside_the_prefix(self):
        s, mine = self.study, self.mine
        s.value("x", 1)
        s.tag("t", "x")
        self.bring()
        mine.tag("up/t", mine.value("outside", 2))
        mine.value("up/extra", 3)
        report = self.bring()
        self.assertEqual(report["kept_tags"], ["up/t"])
        self.assertNotIn("--discard-changes", str(report))
        mine.untag("up/t", "up/x")
        self.assertIn("--discard-changes", str(self.bring()))

    def test_an_outside_user_prevents_removal_but_an_input_may_change(self):
        s, mine = self.study, self.mine
        s.value("n", 1)
        self.bring()
        mine.value("up/n", 2)
        mine.value("up/extra", 3)
        self.copy(mine)
        mine.use("copy", inputs={"x": "up/extra"}, outputs={"o": "outside"}, name="local")
        mine.run()
        with self.assertRaisesRegex(Error, "up/extra.*local"):
            self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/n"), b"2")
        self.assertEqual(mine.read("up/extra"), b"3")
        mine.use("copy", inputs={"x": "up/n"}, outputs={"o": "outside"}, name="local")
        mine.run()
        self.bring(discard_changes=True)
        self.assertNotIn("up/extra", mine.names())
        self.assertEqual(mine.show("outside")["state"], "out of date")
        self.assertEqual(mine.read("outside"), b"2")

    def copy(self, study, name="copy", program="cp {x:path} {o}"):
        study.template(name, program, outputs=["o"])

    def declare(self):
        self.copy(self.study)
        self.study.use("copy", inputs={"x": self.study.value("x", 1)}, outputs={"o": "y"}, name="make")

    def test_their_template_and_result_even_when_mine_fits_and_remains_in_history(self):
        self.declare()
        self.study.run()
        self.bring()
        mine = self.mine
        mine.run("up/y", fresh=True)
        run = mine.run_of("up/y")
        self.assertIn("up/y", self.bring()["kept_from_here"])
        self.assertEqual(self.bring(discard_changes=True)["replaced"], ["up/y"])
        self.assertNotEqual(run["id"], mine.run_of("up/y")["id"])
        self.assertEqual(mine.records.run(run["id"])["finished"], run["finished"])
        self.copy(mine, "up/copy", "cat {x:path} {o}")
        mine.use("up/copy", inputs={"x": mine.value("up/extra", 3)}, outputs={"o": "up/y"}, name="up/make")
        report = self.bring(discard_changes=True)
        self.assertEqual(set(report["replaced"]), {"up/make", "template up/copy"})
        self.assertEqual(mine.show("up/y")["state"], "current")
        self.assertNotIn("up/extra", mine.names())

    def test_a_local_run_gives_way_even_if_they_never_ran_it(self):
        self.declare()
        self.bring()
        self.mine.run()
        self.assertEqual(self.bring(discard_changes=True)["replaced"], ["up/y"])
        self.assertIsNone(self.mine.run_of("up/y"))

    def test_theirs_does_not_confirm_a_judgment_or_keep_one_for_a_different_claim(self):
        s, mine = self.study, self.mine
        s.value("n", 1)
        s.claim("c", "one")
        s.judge("c", evidence="n", who="Ada", reasoning="I checked")
        self.bring()
        mine.confirm("up/c", who="Bob")
        s.value("n", 2)
        self.bring(discard_changes=True)
        self.assertEqual(mine.show("judge:up/c")["who"], "Ada")
        self.assertEqual(mine.show("up/c")["state"], s.show("c")["state"])
        self.assertNotEqual(mine.show("up/c")["state"], "current")
        s.remove("judge:c")
        s.claim("c", "two")
        self.bring(discard_changes=True)
        self.assertIsNone(mine.producer("up/c"))

    def test_a_part_restores_files_withdrawals_and_hiding_only_on_the_names_it_brings(self):
        s, mine = self.study, self.mine
        s.file(self.write("input", "theirs"))
        s.value("omit", 1)
        s.tag("hide", "input", "omit", hide=True, about="obsolete")
        self.bring()
        mine.value("up/input", 2)
        mine.withdraw("up/input", "try without it")
        mine.untag("up/hide", "up/input")
        mine.tag("up/hide", hide=False, about="mine")
        mine.tag("personal", "up/input", "up/omit", hide=True)
        mine.value("up/omit", 3)
        mine.value("up/only", 4)
        part = self.take("input")
        report = mine.import_study(part.root, "up", discard_changes=True)
        self.assertEqual(mine.read("up/input"), b"theirs")
        self.assertEqual(mine.read("up/omit"), b"3")
        self.assertEqual(report["removed"], ["up/only"])
        self.assertEqual(mine.records.tags_of("up/input"), ["up/hide"])
        self.assertEqual(mine.records.tags_of("up/omit"), ["personal", "up/hide"])
        self.assertEqual(mine.tags()["up/hide"], {"items": 2, "hides": True, "about": "obsolete"})
        self.assertIsNone(mine.data("up/input")["withdrawn"])
        self.assertEqual(report["replaced"], ["tag up/hide", "up/input"])

    def test_do_not_suggest_theirs_when_their_new_claim_would_change_a_local_rule(self):
        s, mine = self.study, self.mine
        s.claim("c", "one")
        s.value("n", 1)
        self.bring()
        mine.value("up/n", 2)
        self.copy(mine)
        mine.use("copy", inputs={"x": "up/n"}, outputs={"o": "x"}, name="local")
        mine.ignore("x", because="up/c", operation="local", given={})
        s.claim("c", "two")
        s.value("n", 3)
        for discard_changes in (False, True):
            with self.assertRaises(Error) as caught:
                self.bring(discard_changes=discard_changes)
            self.assertNotIn("--discard-changes", str(caught.exception))
            self.assertEqual(mine.read("up/n"), b"2")

    def test_an_active_step_prevents_replacement(self):
        self.declare()
        self.bring()
        self.mine.value("up/x", 2)
        stranded(self.mine, "up/y")
        with self.assertRaisesRegex(Error, "still working.*up/make"):
            self.bring(discard_changes=True)
        self.assertEqual(self.mine.read("up/x"), b"2")

    def test_an_interruption_after_rebinding_keeps_local_work_and_import_history(self):
        self.declare()
        self.bring()
        mine = self.mine
        mine.value("up/x", 2)
        mine.run()
        run, brought = mine.run_of("up/y"), mine.records.imported()
        self.study.value("x", 3)
        self.study.run()
        before = set(mine.blobs.directory.iterdir())
        with patch.object(parts._Copy, "_remember", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/x"), b"2")
        self.assertEqual(mine.run_of("up/y"), run)
        self.assertEqual(mine.records.imported(), brought)
        self.assertEqual(set(mine.blobs.directory.iterdir()), before)
        self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/y"), b"3")

    def test_the_command_names_local_changes_and_additions(self):
        self.study.value("n", 1)
        self.bring()
        self.mine.value("up/n", 2)
        self.mine.value("up/other", 3)
        args = ["--root", str(self.mine.root)]
        for json_mode in (True, False):
            self.mine.value("up/n", 2)
            self.mine.value("up/other", 3)
            with patch("builtins.print") as out:
                self.assertEqual(main([*args, *(["--json"] if json_mode else []), "import",
                                       str(self.root), "up", "--discard-changes"]), 0)
            result = out.call_args.args[0]
            if json_mode:
                self.assertEqual(json.loads(result)["removed"], ["up/other"])
            else:
                self.assertIn("up/other", result)
                self.assertIn("up/n", result)
            self.assertEqual(self.mine.read("up/n"), b"1")

    def test_a_whole_study_removes_names_that_are_no_longer_there(self):
        s, mine = self.study, self.mine
        self.declare()
        s.run()
        s.tag("hide", "y", hide=True)
        s.claim("c", "one")
        s.judge("c", evidence="y", who="Ada", reasoning="I checked")
        self.bring()
        s.remove("c", cascade=True)
        s.remove("make", cascade=True)
        s.remove_template("copy")
        s.remove_tag("hide")
        mine.value("up/local", "a")
        mine.tag("up/local-tag", "up/x")
        mine.value("upstream/other", "safe")
        report = self.bring(discard_changes=True)
        self.assertEqual(set(mine.names()), {"upstream/other", *("up/" + n for n in s.names())})
        self.assertEqual(mine.operations(), [])
        self.assertEqual(mine.templates(), [])
        self.assertEqual(mine.tags(), {})
        for removed in ("up/c", "up/y", "up/make", "template up/copy", "tag up/hide", "up/local", "tag up/local-tag"):
            self.assertIn(removed, report["removed"])
        self.assertEqual(self.bring(discard_changes=True)["removed"], [])

    def test_work_outside_the_prefix_can_use_its_templates_and_tags(self):
        s, mine = self.study, self.mine
        s.value("n", 1)
        self.bring()
        self.copy(mine, "up/extra")
        mine.use("up/extra", name="kept", inputs={"x": "up/n"}, outputs={"o": "outside"})
        mine.run()
        with self.assertRaisesRegex(Error, "kept.*up/extra"):
            self.bring(discard_changes=True)
        self.assertEqual(mine.read("outside"), b"1")
        s.template("extra", "cp {x:path} {o}", outputs=["o"])
        s.tag("hidden-there", "n", hide=True)
        mine.tag("up/hidden-there", "outside", hide=False)
        with self.assertRaisesRegex(Error, "up/hidden-there.*outside"):
            self.bring(discard_changes=True)
        self.assertFalse(mine.tags()["up/hidden-there"]["hides"])
        self.assertNotIn("--discard-changes", str(self.bring()))

    def test_an_active_local_addition_blocks_removal_and_no_hint_is_given(self):
        s, mine = self.study, self.mine
        s.value("n", 1)
        self.bring()
        mine.value("up/n", 3)
        self.copy(mine, "up/local")
        mine.use("up/local", inputs={"x": "up/n"}, outputs={"o": "up/tmp"}, name="up/try")
        stranded(mine, "up/tmp")
        self.assertNotIn("--discard-changes", str(self.bring()))
        with self.assertRaisesRegex(Error, "still working.*up/try"):
            self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/n"), b"3")

    def test_a_removed_claim_is_still_the_reason_for_an_outside_rule(self):
        self.study.value("n", 1)
        mine = self.mine
        self.bring()
        mine.claim("up/reason", "The output is constant")
        self.copy(mine)
        mine.use("copy", inputs={"x": "up/n"}, outputs={"o": "x"}, name="local")
        mine.ignore("x", because="up/reason", operation="local", given={})
        with self.assertRaisesRegex(Error, "up/reason.*local"):
            self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/reason"), b"The output is constant")

    def test_a_local_failure_does_not_count_after_discarding_it(self):
        self.declare()
        self.bring()
        self.mine.template("up/copy", "false {x:path} {o}", outputs=["o"])
        self.assertIn("up/make", self.mine.run()["failed"])
        self.bring(discard_changes=True)
        self.assertNotIn("last_failure", self.mine.show("up/y"))
        self.assertTrue(self.mine.run()["succeeded"])

    def test_discarding_a_withdrawal_and_taking_one_from_there(self):
        s, mine = self.study, self.mine
        s.value("a", 1)
        s.value("b", 2)
        s.withdraw("b", "not sure")
        self.bring()
        mine.withdraw("up/a", "mine")
        mine.restore("up/b")
        self.assertEqual(self.bring(discard_changes=True)["replaced"], ["up/a", "up/b"])
        self.assertEqual(mine.data("up/b")["withdrawn"], "not sure")
        self.assertIsNone(mine.data("up/a")["withdrawn"])
        s.restore("b")
        self.bring()
        self.assertIsNone(mine.data("up/b")["withdrawn"])

    def test_interrupted_publication_leaves_no_temporary_copy_or_removed_names(self):
        self.study.value("n", 1)
        self.bring()
        self.study.value("n", 2)
        mine = self.mine
        mine.value("up/new", 3)
        before = set(mine.blobs.directory.iterdir())
        rename = os.replace

        def interrupt(source, target):
            if getattr(target, "parent", None) == mine.blobs.directory:
                raise KeyboardInterrupt
            return rename(source, target)

        with patch("praxic.store.os.replace", interrupt), self.assertRaises(KeyboardInterrupt):
            self.bring(discard_changes=True)
        self.assertEqual(mine.read("up/n"), b"1")
        self.assertEqual(mine.read("up/new"), b"3")
        self.assertEqual(set(mine.blobs.directory.iterdir()), before)

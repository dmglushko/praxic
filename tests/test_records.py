"""The records in memory stay right when others write, and refer only to what is there."""

import os
import unittest
from unittest import mock

import praxic
from praxic import Error
from tests.helpers import StudyCase


class TwoAtOnce(StudyCase):
    def setUp(self):
        super().setUp()
        self.solver()
        self.other = praxic.open_study(self.root)
        self.addCleanup(self.other.close)

    def test_looking_never_undoes_what_another_process_wrote(self):
        for name in ("solver.py", "matrix.txt"):
            os.utime(self.root / name, (1, 1))
        real, wrote = praxic.store.hash_file, []

        def slowly(path):
            if not wrote:
                wrote.append(self.other.withdraw("matrix", "Wrong sample"))
            return real(path)

        later = praxic.store.time.time() + 60
        with mock.patch.object(praxic.store, "hash_file", slowly), \
                mock.patch.object(praxic.store.time, "time", lambda: later):
            self.assertEqual(self.study.check("matrix")["problems"], {})  # as it was when the look began
        self.assertTrue(wrote)
        for study in (self.study, self.other):
            self.assertEqual(study.show("matrix")["state"], "withdrawn")

    def test_restoring_keeps_other_changes(self):
        self.study.withdraw("matrix", "Wrong")
        self.other.show("matrix")
        self.study.file("matrix", "matrix.txt", about="The sample")
        self.other.restore("matrix")
        self.assertEqual(self.study.show("matrix")["about"], "The sample")
        self.assertEqual(self.study.show("matrix")["state"], "current")

    def test_a_preview_knows_the_latest_graph_and_leaves_nothing(self):
        self.study.check()
        self.other.claim("new", "Just now")
        self.other.use("solve", name="solve16", inputs={"code": "solver.py", "matrix": "matrix", "threads": 16})
        seen = self.study.ignore("threads", because="new", given={}, template="solve",
                                 outputs="solution", preview=True)
        self.assertIn("solve16.solution", seen["counts_for"])
        self.assertTrue(self.study.map("solve16")["map"]["solution"]["threads"]["depends"])
        self.assertTrue(self.other.map("solve16")["map"]["solution"]["threads"]["depends"])

    def test_cleaning_does_not_disturb_a_look(self):
        self.study.run()
        with self.study.looking():
            before = self.study.show("solution8")["digest"]
            self.other.run("solution4", "solution8", fresh=True)
            self.other.clean()
            self.assertEqual(self.study.show("solution8")["digest"], before)
            self.assertEqual(self.study.check()["problems"], {})

    def test_a_new_run_is_never_taken_for_a_cleaned_one(self):
        self.study.run()
        self.study.value("solve8.threads", 9)
        self.study.run()
        self.study.value("solve8.threads", 8)
        self.study.run()
        self.study.clean()
        self.study.value("solve8.threads", 10)
        self.study.run()
        self.assertEqual(self.study.read("solution8"), b"A by 10")
        self.assertEqual(self.study.show("solution8")["run"]["inputs"]["threads"], "10")
        self.assertEqual(self.study.show("solution8"), self.other.show("solution8"))

    def test_what_you_get_is_not_the_graph_itself(self):
        s = self.study
        with s.looking():
            made = s.use("solve", name="new", inputs={"code": "solver.py", "matrix": "matrix", "threads": 1})
            for inputs in (made["inputs"], s.show("new")["inputs"], s.listing()["operations"][-1]["inputs"],
                           s.template_spec("solve")["inputs"], s.producer("new.solution")["inputs"]):
                inputs["matrix"] = "solver.py"
            s.data("matrix")["path"] = "solver.py"
        self.assertEqual(s.listing(), self.other.listing())
        s.run("new.solution")
        self.assertEqual(s.read("new.solution"), b"A by 1")

    def after_planning(self, change, *targets):
        """Run, while another process changes something right after the first plan."""
        plan, made = self.study._plan, []

        def late(*args, **options):
            made.append(plan(*args, **options))
            if len(made) == 1:
                change()
            return made[-1]

        with mock.patch.object(self.study, "_plan", late):
            return self.study.run(*targets), made[0]

    def test_a_newer_run_is_not_replaced_by_the_planned_one(self):
        self.study.run()
        self.study.value("solve8.threads", 4)
        self.after_planning(lambda: self.other.run("solution8", fresh=True))
        newest = self.other.run_of("solution8")
        self.assertEqual(self.study.run_of("solution8")["id"], newest["id"])
        self.assertNotEqual(newest["id"], self.study.run_of("solution4")["id"])

    def test_no_reuse_under_a_claim_that_was_withdrawn_meanwhile(self):
        self.study.run("solution4")
        self.threads_claim()
        report, first = self.after_planning(lambda: self.other.withdraw("no-threads", "Wrong"), "solution8")
        self.assertIn("solution8", first["reused"])
        self.assertEqual((report["ran"], report["reused"]), (["solve8"], []))
        self.assertEqual(self.study.read("solution8"), b"A by 8")

    def test_an_output_that_moved_to_another_operation_meanwhile(self):
        self.study.run()
        self.study.value("solve8.threads", 4)

        def move():
            self.other.remove("solve8", cascade=True)
            self.other.use("solve", name="swapped", outputs={"timing": "solution8"},
                           inputs={"code": "solver.py", "matrix": "matrix", "threads": 8})

        _, first = self.after_planning(move)
        self.assertIn("solution8", first["reused"])
        self.assertEqual(self.study.read("solution8"), b"8")
        self.assertTrue(self.other.check()["current"])

    def test_a_run_without_work_reports_the_latest_state(self):
        self.study.run()
        reuse = self.study._plan_and_reuse

        def late(*args, **options):
            plan = reuse(*args, **options)
            self.other.withdraw("matrix", "Wrong")
            return plan

        with mock.patch.object(self.study, "_plan_and_reuse", late):
            self.assertFalse(self.study.run()["current"])

    def test_imported_runs_survive_a_clean_during_a_look(self):
        self.study.run()
        with praxic.open_study(self.root / "sub", create=True) as here, praxic.open_study(self.root / "sub") as there:
            here.import_study("..", "up")
            with here.looking():
                there.run("up/solution8", fresh=True)
                there.clean()
                self.assertEqual(here.show("up/solution8")["state"], "current")

    def test_cleaning_spares_a_copy_that_is_being_written(self):
        for name, age in ((".new-now", 0), (".new-old", 90000)):
            path = self.study.blobs.directory / name
            path.write_text("half")
            os.utime(path, (praxic.store.time.time() - age,) * 2)
        self.study.clean()
        self.assertTrue((self.study.blobs.directory / ".new-now").exists())
        self.assertFalse((self.study.blobs.directory / ".new-old").exists())

    def test_an_interrupted_load_is_repeated(self):
        self.other.value("more", 1)
        with mock.patch.object(self.study.records, "_add", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.study.check()
        self.assertEqual(self.study.listing(), self.other.listing())

    def test_a_run_reports_what_changed_meanwhile(self):
        self.write("solver.py", "raise SystemExit(1)")
        work = praxic.engine.work

        def slow(*args, **options):
            work(*args, **options)
            self.other.withdraw("matrix", "Wrong")

        with mock.patch.object(praxic.engine, "work", slow):
            self.assertEqual(self.study.run()["problems"]["solution8"]["state"], "unsupported")

    def test_a_change_decides_on_the_latest_graph(self):
        self.threads_claim()
        with self.study.looking(), self.other.looking():
            self.other.template("solve", "python3 -B {code:path} {matrix:path} {threads:value} {solution} {timing}",
                                outputs=["solution", "timing"])
            self.study.remove_template("solve")
            self.assertIn("-B", self.study.template_spec("solve")["argv"])
            self.other.remove("no-threads", cascade=True)
            for late in (lambda: self.study.confirm("no-threads"), lambda: self.study.restore("no-threads")):
                with self.assertRaisesRegex(Error, "no data named"):
                    late()

    def test_a_preview_inside_an_edit(self):
        with self.study.edit():
            self.study.claim("c", "Text")
            self.study.ignore("threads", because="c", given={}, template="solve", preview=True)
            self.assertEqual(self.study.records.rules, {})
        self.assertIn("c", self.other.names())

    def test_every_view_is_fresh(self):
        self.study.verify()
        self.other.template("late", "true {o}", outputs=["o"])
        self.other.value("lost", 1)
        self.other.blobs.path(self.other.data("lost")["content"]).unlink()
        self.assertIn("late", self.study.templates())
        self.assertEqual(self.study.verify()["deleted"], ["lost"])


class References(StudyCase):
    def test_a_name_that_is_not_there_is_refused_and_nothing_stays(self):
        self.solver()
        before = self.study.listing()
        for inputs in ({"code": "none", "matrix": "matrix", "threads": 1},
                       {"code": "solver.py", "matrix": "new.solution", "threads": 1}):
            with self.assertRaises(Error):
                self.study.use("solve", name="new", inputs=inputs)
        self.assertEqual(self.study.listing(), before)
        with praxic.open_study(self.root) as again:
            self.assertEqual(again.listing(), before)

    def test_a_template_needs_no_stored_copy(self):
        self.solver()
        self.study.run()
        for path in self.study.blobs.directory.iterdir():
            path.unlink()
        with praxic.open_study(self.root) as again:
            self.assertIn("{code:path}", again.template_spec("solve")["argv"])
            self.assertFalse([name for name in again.verify()["deleted"] if "template" in name])
            again.value("solve4.threads", 4)
            again.value("solve8.threads", 8)
            self.assertEqual(again.run("solution4", "solution8")["failed"], {})

    def test_what_you_pass_is_not_the_graph_itself(self):
        self.solver()
        self.study.run()
        because = {"threads": "c"}
        self.study.bind("solution8", self.study.run_of("solution8")["id"], because)
        because["threads"] = "d"
        self.assertEqual(self.study.data("solution8")["because"], {"threads": "c"})

    def test_templates_are_no_data_of_the_researcher(self):
        self.solver()
        for wrong in (lambda: self.study.data("template solve"), lambda: self.study.withdraw("template solve", "x"),
                      lambda: self.study.remove("template solve")):
            with self.assertRaises(Error):
                wrong()

    def test_a_rule_about_a_file_with_a_space_in_its_name(self):
        self.solver()
        s = self.study
        s.claim("c", "It does not matter")
        s.template("list", "ls {parts/:path} {o}", outputs=["o"])
        s.use("list", name="l", inputs={"parts/": {"part two.txt": "matrix"}})
        s.ignore("parts/part two.txt", because="c", given={}, operation="l")
        self.assertFalse(s.map("l")["map"]["o"]["parts/part two.txt"]["depends"])
        s.remove("l", cascade=True)
        self.assertEqual(s.records.rules, {})

    def test_what_a_claim_was_made_for_is_not_a_use_of_it(self):
        self.solver()
        s = self.study
        s.claim("c", "It does not matter")
        s.template("build", "cp {source:path} {program}", outputs=["program"])
        s.use("build", name="b", inputs={"source": "solver.py"}, outputs={"program": "tool"})
        s.run("tool")
        s.ignore("threads", because="c", given={"code": "tool"}, template="solve")
        self.assertEqual(s.show("tool")["used_by"], [])
        s.use("build", name="b", inputs={"source": "solver.py"}, outputs={"program": "tool2"})
        self.assertNotIn("tool", s.names())

    def test_one_of_two_reasons_is_removed(self):
        self.solver()
        s = self.study
        for claim in "cd":
            s.claim(claim, "It does not matter")
            s.ignore("threads", because=claim, given={}, operation="solve8")
        s.remove("c", cascade=True)
        self.assertEqual(s.map("solve8")["map"]["solution"]["threads"]["because"], [{"claim": "d"}])


if __name__ == "__main__":
    unittest.main()

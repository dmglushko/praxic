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
        real, wrote = praxic.graph.hash_file, []

        def slowly(path):
            if not wrote:
                wrote.append(self.other.withdraw("matrix", "Wrong sample"))
            return real(path)

        later = praxic.graph.time.time() + 60
        with mock.patch.object(praxic.graph, "hash_file", slowly), \
                mock.patch.object(praxic.graph.time, "time", lambda: later):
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

import unittest

from praxic import Error, open_study
from tests.helpers import StudyCase


class Declaring(StudyCase):
    def test_same_declaration_twice_changes_nothing(self):
        self.solver()
        before = self.study.listing()
        self.solver()
        self.assertEqual(before, self.study.listing())

    def test_one_template_many_operations(self):
        self.solver(threads=(1, 2, 3))
        listing = self.study.listing()
        self.assertEqual(len(listing["templates"]), 1)
        self.assertEqual(len(listing["operations"]), 3)

    def test_an_output_has_one_producer(self):
        self.solver()
        with self.assertRaisesRegex(Error, "already produced by 'solve4'"):
            self.study.use(
                "solve", name="other",
                inputs={"code": "solver.py", "matrix": "matrix", "threads": 1},
                outputs={"solution": "solution4"},
            )
        # The failed call left nothing behind.
        self.assertNotIn("other", [o["name"] for o in self.study.listing()["operations"]])

    def test_nothing_depends_on_itself(self):
        s = self.study
        s.template("copy", "cp {a:path} {b}", outputs=["b"])
        self.write("x.txt", "1")
        s.file("x.txt")
        s.use("copy", inputs={"a": "x.txt"}, outputs={"b": "y"}, name="one")
        s.use("copy", inputs={"a": "y"}, outputs={"b": "z"}, name="two")
        with self.assertRaisesRegex(Error, "depend on itself"):
            s.use("copy", inputs={"a": "z"}, outputs={"b": "y"}, name="one")
        self.assertEqual(s.show("one")["inputs"], {"a": "x.txt"})

    def test_wrong_ports_and_names(self):
        self.solver()
        s = self.study
        s.claim("c", "Some claim")
        for call in (
            lambda: s.use("solve", name="n", inputs={"code": "solver.py"}),
            lambda: s.use("solve", name="n", inputs={
                "code": "solver.py", "matrix": "matrix", "threads": 1, "extra": 2}),
            lambda: s.use("missing", name="n"),
            lambda: s.value("two words", 1),
            lambda: s.value("solve4", 1),
            lambda: s.file("nowhere.txt"),
            lambda: s.template("t", "run {a:path}", outputs=[]),
            lambda: s.template("t", "run {a:text} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path} {o:path}", outputs=["o"]),
            lambda: s.template("t", "run {a:path} {a:value} {o}", outputs=["o"]),
            lambda: s.template("t", "run {o:value}", outputs=["o"]),
            lambda: s.template("t", "run {a/:value} {o}", outputs=["o"]),
            lambda: s.template("t", "{a:value} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:value} {o}", outputs=["o"], inputs={"a": "a.txt"}),
            lambda: s.template("t", "run {a:path} {o}", outputs=["o"], inputs={"a": "a.txt"}),
            lambda: s.template("t", "run {a:path} {o}", outputs=["o"], inputs={"a": None}),
            lambda: s.template("t", "run {a:path=} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path=../a} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:value=a} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:own} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path:own=a} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path} {a:path=b} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path} {a:path:own} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a/:path:own} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path=c} {b:path=c} {o}", outputs=["o"]),
            lambda: s.template("t", "run {a:path}", outputs={"o": "../o"}),
            lambda: s.template("t", "run {a:path} {o}", outputs=["o"], resources={"cores": "b"}),
            lambda: s.template("t", "run {a:path} {o}", outputs=["o"], resources={"cores": 0}),
            lambda: s.template("solve", "other {a:path} {solution}", outputs=["solution"]),
            lambda: s.ignore("threads", because="matrix", given={}, template="solve"),
            lambda: s.ignore("nothing", because="c", given={}, template="solve"),
            lambda: s.ignore("threads", because="c", given={}, template="solve", outputs=["x"]),
            lambda: s.ignore("threads", because="c", given={}),
            lambda: s.ignore("threads", because="c", given=None, template="solve"),
            lambda: s.ignore("threads", because="c", given={"code": None}, template="solve"),
            lambda: s.ignore("threads", because="c", given={"threads": "matrix"}, template="solve"),
            lambda: s.depend("threads", given={}, template="solve"),
        ):
            with self.assertRaises(Error):
                call()

    def test_removal_needs_everything_that_uses_it(self):
        self.solver()
        self.upper()
        with self.assertRaisesRegex(Error, "plot"):
            self.study.remove("solution8")
        gone = self.study.remove("solution8", cascade=True)
        self.assertIn("plot", gone)
        self.assertIn("solve8", gone)
        self.assertNotIn("solution4", gone)

    def test_missing_study(self):
        with self.assertRaisesRegex(Error, "praxic init"):
            open_study(self.root / "elsewhere")


class Tracing(StudyCase):
    def test_goes_back_to_data_without_a_producer(self):
        self.solver()
        self.upper()
        self.assertEqual(self.roots("plot"), {"solver.py", "matrix", "solve8.threads"})

    def test_levels(self):
        self.solver()
        self.upper()
        trace = self.study.trace("plot", levels=1)
        self.assertEqual(trace["assumptions"], [])
        self.assertEqual(trace["stopped_at"], ["solution8"])

    def test_a_claim_stands_in_for_one_output_only(self):
        self.solver()
        self.threads_claim()
        self.assertEqual(self.roots("solution8"), {"solver.py", "matrix", "no-threads"})
        self.assertEqual(self.roots("timing8"), {"solver.py", "matrix", "solve8.threads"})

    def test_a_template_claim_reaches_later_operations(self):
        self.solver(threads=(4,))
        self.threads_claim()
        self.solve(16)
        self.assertIn("no-threads", self.roots("solution16"))

    def test_assumptions_of_the_whole_study(self):
        self.solver()
        names = {a["name"] for a in self.study.assumptions()}
        self.assertEqual(names, {"solver.py", "matrix", "solve4.threads", "solve8.threads"})
        self.study.claim("correct", "The solver is correct")
        self.study.depend("code", because="correct", given={"code": "solver.py"}, template="solve")
        names = {a["name"] for a in self.study.assumptions()}
        self.assertIn("correct", names)
        self.assertNotIn("solver.py", names)

    def test_affects(self):
        self.solver()
        self.upper()
        self.threads_claim()
        changes = self.study.affects("matrix")["may_change"]
        self.assertCountEqual(changes, ["solution4", "timing4", "solution8", "timing8", "plot"])
        self.assertLess(changes.index("solution8"), changes.index("plot"))
        threads = self.study.affects("solve8.threads")
        self.assertEqual(threads["may_change"], ["timing8"])
        self.assertEqual(threads["ignored_by"], [{"data": "solution8", "because": "no-threads"}])
        self.assertEqual(
            self.study.affects("no-threads")["loses_support"], ["solution4", "solution8", "plot"]
        )

    def test_deep_chains(self):
        s = self.study
        s.value("d0", 0)
        s.template("copy", "cp {a:path} {b}", outputs=["b"])
        with s.edit():
            for i in range(1500):
                s.use("copy", inputs={"a": f"d{i}"}, outputs={"b": f"d{i + 1}"}, name=f"op{i}")
        self.assertEqual(self.roots("d1500"), {"d0"})
        self.assertEqual(len(s.affects("d0")["may_change"]), 1500)


class States(StudyCase):
    def test_withdrawn_support(self):
        s = self.study
        s.value("a", 1)
        s.claim("fine", "It is fine")
        s.template("t", "sh -c {script:value}", outputs=["o"], inputs={"a": "a", "why": None})
        s.value("script", "cp a o")
        s.use("t", inputs={"a": "a", "why": "fine", "script": "script"}, outputs={"o": "out"})
        s.run()
        self.assertEqual(self.state("out"), "current")
        s.withdraw("fine", "I was wrong")
        self.assertEqual(self.state("out"), "unsupported")
        s.restore("fine")
        self.assertEqual(self.state("out"), "current")

    def test_undoing_an_edit_makes_a_result_current_again(self):
        self.solver()
        self.study.run()
        self.write("matrix.txt", "B")
        self.assertEqual(self.state("solution8"), "out of date")
        reasons = self.study.show("solution8")["reasons"]
        now = self.study.show("matrix")["digest"][:12]
        self.assertEqual(reasons, [{"changed": "matrix", "used": "A", "now": now}])
        self.write("matrix.txt", "A")
        self.assertEqual(self.state("solution8"), "current")

    def test_levels_of_a_check(self):
        self.solver()
        self.upper()
        self.study.run()
        self.write("matrix.txt", "B")
        self.assertTrue(self.study.check("plot", levels=1)["current"])
        self.assertFalse(self.study.check("plot", levels=2)["current"])
        self.assertEqual(self.state("plot"), "waiting")

    def test_a_missing_file(self):
        self.solver()
        self.study.run()
        (self.root / "matrix.txt").unlink()
        self.assertEqual(self.state("matrix"), "missing")
        self.assertEqual(self.state("solution8"), "out of date")

    def test_a_quick_edit_of_equal_size_is_noticed(self):
        self.write("x.txt", "1")
        self.study.file("x.txt")
        first = self.study.show("x.txt")["digest"]
        self.write("x.txt", "2")
        self.assertNotEqual(first, self.study.show("x.txt")["digest"])


if __name__ == "__main__":
    unittest.main()

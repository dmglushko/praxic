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
        gone = self.study.remove("solution8", cascade=True)["removed"]
        self.assertIn("plot", gone)
        self.assertIn("solve8", gone)
        self.assertNotIn("solution4", gone)

    def test_missing_study(self):
        with self.assertRaisesRegex(Error, "praxic init"):
            open_study(self.root / "elsewhere")


class Tracing(StudyCase):

    def test_trace_keeps_the_recorded_program_when_a_template_swaps_paths(self):
        s = self.study
        s.template("build", "cp {src:path} {bin}", outputs=["bin"])
        for name in ("a", "b"):
            s.value(name + ".src", '#!/bin/sh\necho first > "$1"\n')
            s.use("build", inputs={"src": name + ".src"}, outputs={"bin": name})
        s.template("measure", "{exe:path=tool} {out} {other:path=spare}", outputs=["out"])
        s.use("measure", inputs={"exe": "a", "other": "b"}, outputs={"out": "answer"})
        self.assertTrue(s.run("answer")["current"])
        used = s.show("answer")["run"]["program"]["digest"]
        self.assertEqual(used, s.show("b")["digest"])
        s.value("a.src", '#!/bin/sh\necho second > "$1"\n')
        s.run("a")
        self.assertIn("digest differs from a", "\n".join(s.trace("answer")["environment_not_declared"]))

        s.template("measure", "{exe:path=spare} {out} {other:path=tool}", outputs=["out"])
        for rebuild_spare in (False, True):
            with self.subTest(rebuild_spare=rebuild_spare):
                if rebuild_spare:
                    s.value("b.src", '#!/bin/sh\necho third > "$1"\n')
                    s.run("b")
                trace = s.trace("answer")
                self.assertEqual(trace["state"], "out of date")
                label, = (k for k, v in trace["environment_not_declared"].items() if "answer" in v)
                self.assertIn(f"tool ({used[:12]})", label)
                self.assertNotIn("digest differs", label)

    def test_equal_bytes_in_another_input_do_not_make_it_the_program(self):
        s = self.study
        s.file(self.write("external", '#!/bin/sh\necho ok > "$1"\n'))
        s.template("copy", "cp {src:path} {out}", outputs={"out": "tool.sh"})
        s.use("copy", inputs={"src": "external"}, outputs={"out": "copy-of-tool"})
        s.template("call", "{cmd:path=run.sh} {out} {other:path}", outputs=["out"])
        s.use("call", inputs={"cmd": "external", "other": "copy-of-tool"}, outputs={"out": "answer"})
        self.assertTrue(s.run()["current"])
        trace = s.trace("answer")
        self.assertIn("copy-of-tool", trace["steps"])
        self.assertIn("run.sh", "\n".join(trace["environment_not_declared"]))

    def test_trace_requires_a_visible_build_even_with_an_explicit_program_name(self):
        s = self.study
        s.value("source", '#!/bin/sh\necho ok > "$1"\n')
        s.template("build", "cp {src:path} {bin}", outputs={"bin": "tool.sh"})
        s.use("build", inputs={"src": "source"}, outputs={"bin": "tool"})
        for i, way in enumerate(("path=tool.sh", "path:own")):
            name = f"invoke{i}"
            s.template(name, f"{{cmd:{way}}} {{out}}", outputs=["out"])
            s.use(name, name=name, inputs={"cmd": "tool"})
            result = f"{name}.out"
            self.assertTrue(s.run(result)["current"])
            self.assertNotIn("tool.sh", "\n".join(s.trace(result)["environment_not_declared"]))
            s.claim(f"reason{i}", "Trust this build")
            s.depend("cmd", template=name, because=f"reason{i}", given={"cmd": "tool"})
            trace = s.trace(result)
            self.assertNotIn("tool", trace["steps"])
            self.assertIn("tool.sh", "\n".join(trace["environment_not_declared"]))

    def test_trace_remembers_the_name_a_rebuilt_executable_used_to_have(self):
        s = self.study
        s.value("source", '#!/bin/sh\necho first > "$1"\n')
        s.template("build", "cp {src:path} {bin}", outputs={"bin": "first.sh"})
        s.use("build", inputs={"src": "source"}, outputs={"bin": "tool"})
        s.template("call", "{cmd:path:own} {out}", outputs=["out"])
        s.use("call", inputs={"cmd": "tool"}, outputs={"out": "answer"})
        self.assertTrue(s.run()["current"])
        s.template("build", "cp {src:path} {bin}", outputs={"bin": "second.sh"})
        s.value("source", '#!/bin/sh\necho second > "$1"\n')
        self.assertTrue(s.run("tool")["current"])
        labels = "\n".join(s.trace("answer")["environment_not_declared"])
        self.assertIn("first.sh", labels)
        self.assertIn("digest differs from tool", labels)

    def test_levels(self):
        self.solver()
        self.upper()
        trace = self.study.trace("plot", levels=1)
        self.assertEqual(trace["assumptions"], [])
        self.assertEqual(trace["stopped_at"], ["solution8"])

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

    def test_deep_chains(self):
        s = self.study
        s.value("d0", 0)
        s.template("copy", "cp {a:path} {b}", outputs=["b"])
        with s.edit():
            for i in range(1500):
                s.use("copy", inputs={"a": f"d{i}"}, outputs={"b": f"d{i + 1}"}, name=f"op{i}")
        # Re-running the same script (or after a template change) must stay linear too.
        s.template("copy", "cp -p {a:path} {b}", outputs=["b"])
        with s.edit():
            for i in range(1500):
                s.use("copy", inputs={"a": f"d{i}"}, outputs={"b": f"d{i + 1}"}, name=f"op{i}")
        self.assertEqual(self.roots("d1500"), {"d0"})
        self.assertEqual(len(s.affects("d0")["may_change"]), 1500)

    def test_cycles_are_refused_in_every_shape(self):
        s = self.study
        s.value("x", 1)
        s.template("copy", "cp {a:path} {b}", outputs=["b"])
        s.use("copy", inputs={"a": "x"}, outputs={"b": "a"}, name="op1")
        with self.assertRaisesRegex(Error, "depend on itself"):
            s.use("copy", inputs={"a": "a"}, outputs={"b": "a"}, name="op1")
        s.use("copy", inputs={"a": "a"}, outputs={"b": "b"}, name="op2")
        s.use("copy", inputs={"a": "b"}, outputs={"b": "c"}, name="op3")
        with self.assertRaisesRegex(Error, "depend on itself"):
            s.use("copy", inputs={"a": "c"}, outputs={"b": "a"}, name="op1")
        self.assertEqual(self.roots("c"), {"x"})


class States(StudyCase):

    def test_levels_of_a_check(self):
        self.solver()
        self.upper()
        self.study.run()
        self.write("matrix.txt", "B")
        self.assertTrue(self.study.check("plot", levels=1)["current"])
        self.assertFalse(self.study.check("plot", levels=2)["current"])
        self.assertEqual(self.state("plot"), "waiting")

    def test_a_quick_edit_of_equal_size_is_noticed(self):
        self.write("x.txt", "1")
        self.study.file("x.txt")
        first = self.study.show("x.txt")["digest"]
        self.write("x.txt", "2")
        self.assertNotEqual(first, self.study.show("x.txt")["digest"])


if __name__ == "__main__":
    unittest.main()

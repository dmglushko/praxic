import json
import unittest

from praxic import Error
from tests.helpers import StudyCase


class Running(StudyCase):
    def test_runs_only_what_is_needed(self):
        self.solver()
        self.upper()
        first = self.study.run("solution4")
        self.assertEqual(first["ran"], ["solve4"])
        second = self.study.run()
        self.assertCountEqual(second["ran"], ["solve8", "make-plot"])
        self.assertTrue(second["current"])
        self.assertEqual(self.study.run()["ran"], [])
        self.assertEqual(self.study.read("plot"), b"A BY 8")

    def test_only_affected_work_runs_again(self):
        self.solver()
        self.write("other.txt", "x")
        self.study.file("other", "other.txt")
        self.upper("other", "side")
        self.study.run()
        self.write("other.txt", "y")
        self.assertEqual(self.study.run()["ran"], ["make-side"])

    def test_the_same_inputs_are_reused_for_another_operation(self):
        self.solver(threads=(4,))
        self.study.run()
        self.study.use(
            "solve", name="again", inputs={"code": "solver.py", "matrix": "matrix", "threads": 4},
            outputs={"solution": "solution-again"},
        )
        report = self.study.run()
        self.assertEqual(report["ran"], [])
        self.assertIn("solution-again", report["reused"])

    def test_repetitions_stay_separate(self):
        s = self.study
        s.template("roll", ["sh", "-c", "date +%N > {o}"], outputs=["o"], inputs={"repeat": None})
        for i in range(3):
            s.use("roll", inputs={"repeat": i}, outputs={"o": f"r{i}"})
        self.assertEqual(len(s.run()["ran"]), 3)
        self.assertEqual(len({s.read(f"r{i}") for i in range(3)}), 3)

    def test_unchanged_bytes_stop_the_rerun(self):
        s = self.study
        self.write("numbers.txt", "1 2 3")
        s.file("numbers.txt")
        s.template("sum", ["sh", "-c", "tr ' ' + < {x:path} | bc > {y}"], outputs=["y"])
        s.template("sum", ["python3", "-c",
                   "print(sum(map(int, open('{x:path}').read().split())), file=open('{y}', 'w'))"],
                   outputs=["y"])
        s.use("sum", inputs={"x": "numbers.txt"}, outputs={"y": "total"})
        self.upper("total", "plot")
        s.run()
        self.write("numbers.txt", "3 2 1")
        self.assertEqual(self.state("plot"), "waiting")
        self.assertEqual(s.run()["ran"], ["sum:total"])
        self.assertEqual(self.state("plot"), "current")
        # Also when an even older result fits the new bytes.
        self.write("numbers.txt", "1 1 1")
        s.run()
        self.write("numbers.txt", "6 0")
        self.assertEqual(s.run()["ran"], ["sum:total"])

    def test_changing_the_command(self):
        self.solver(threads=(4,))
        self.upper("solution4")
        self.study.run()
        self.study.template("upper", ["sh", "-c", "rev < {x:path} > {y}"], outputs=["y"])
        self.assertEqual(self.study.show("plot")["reasons"], [{"changed": "command"}])
        self.assertEqual(self.study.run()["ran"], ["make-plot"])

    def test_failure_blocks_only_what_needs_it(self):
        self.solver(threads=(4,))
        s = self.study
        s.template("bad", ["sh", "-c", "echo oh no; cat {x:path} > {y}; exit 3"], outputs=["y"])
        s.use("bad", inputs={"x": "solution4"}, outputs={"y": "broken"}, name="bad")
        self.upper("broken", "after")
        self.upper("solution4", "fine")
        report = s.run()
        self.assertEqual(report["failed"], {"bad": {"error": "Exit status 3", "log": "oh no\n"}})
        self.assertEqual(report["blocked"], ["make-after"])
        self.assertEqual(self.state("fine"), "current")
        self.assertEqual(self.state("broken"), "not run")

    def test_a_forgotten_input_or_output_fails(self):
        s = self.study
        self.write("helper.py", "x = 1")
        self.write("main.py", "import helper, sys; open(sys.argv[1], 'w').write(str(helper.x))")
        s.file("helper.py")
        s.file("main.py")
        s.template("t", "python3 {main:path} {o}", outputs=["o"])
        s.use("t", inputs={"main": "main.py"}, outputs={"o": "out"}, name="t1")
        self.assertIn("No module named 'helper'", s.run()["failed"]["t1"]["log"])
        s.template("t2", "python3 {main:path} {o}", outputs=["o"], inputs={"helper": "helper.py"})
        s.use("t2", inputs={"main": "main.py", "helper": "helper.py"}, outputs={"o": "out2"})
        self.assertEqual(s.run("out2")["failed"], {})
        s.template("t3", "true {o}", outputs=["o"])
        s.use("t3", outputs={"o": "out3"}, name="t3")
        self.assertEqual(s.run("out3")["failed"]["t3"]["error"], "It did not create o")

    def test_a_program_can_be_the_output_of_another_step(self):
        s = self.study
        s.value("source", "#!/bin/sh\necho built > $1\n")
        s.template("build", "cp {source:path} {program}", outputs=["program"])
        s.template("call", "{program:path} {o}", outputs=["o"])
        s.use("build", inputs={"source": "source"}, outputs={"program": "tool"})
        s.use("call", inputs={"program": "tool"}, outputs={"o": "answer"})
        self.assertEqual(s.run()["failed"], {})
        self.assertEqual(s.read("answer"), b"built\n")

    def test_deleted_bytes_come_back_when_needed(self):
        self.solver(threads=(4,))
        self.upper("solution4")
        self.study.run()
        self.study.drop("solution4")
        self.assertEqual(self.state("solution4"), "current")
        self.assertEqual(self.study.run()["ran"], [])
        with self.assertRaisesRegex(Error, "deleted"):
            self.study.read("solution4")
        self.upper("solution4", "second")
        self.study.template("upper", ["sh", "-c", "rev < {x:path} > {y}"], outputs=["y"])
        self.assertIn("solve4", self.study.run("second")["ran"])
        self.assertEqual(self.study.read("solution4"), b"A by 4")

    def test_fresh_runs_again(self):
        self.solver(threads=(4,))
        self.study.run()
        old = self.study.run_of(self.study.data("solution4")["id"])["id"]
        self.assertEqual(self.study.run("solution4", fresh=True)["ran"], ["solve4"])
        self.assertNotEqual(old, self.study.run_of(self.study.data("solution4")["id"])["id"])

    def test_clean_keeps_what_results_need(self):
        self.solver()
        self.study.run()
        self.write("matrix.txt", "B")
        self.study.run()
        self.assertEqual(self.study.clean()["runs"], 2)
        self.assertTrue(self.study.check()["current"])
        self.assertEqual(self.study.read("solution8"), b"B by 8")

    def test_the_run_used_the_saved_copy(self):
        self.solver(threads=(4,))
        self.study.run()
        old = self.study.run_of(self.study.data("solution4")["id"])["inputs"]["code"]
        source = (self.root / "solver.py").read_bytes()
        self.write("solver.py", "broken")
        self.assertEqual(self.study.blobs.read(old), source)


class Ignoring(StudyCase):
    """The case with four and eight threads."""

    def setUp(self):
        super().setUp()
        self.solver()
        self.upper()

    def test_a_claim_allows_reuse_and_withdrawing_it_is_noticed(self):
        self.threads_claim()
        self.study.run("solution4")
        report = self.study.run("solution8")
        self.assertEqual((report["ran"], report["reused"]), ([], ["solution8"]))
        self.assertEqual(self.study.read("solution8"), b"A by 4")
        self.assertEqual(self.study.show("solution8")["run"]["reused_despite"], [
            {"input": "solve8.threads", "used": "4", "asked": "8", "because": "no-threads"}])
        self.study.run("plot")
        self.study.withdraw("no-threads", "It does matter")
        self.assertEqual(self.state("solution4"), "current")
        self.assertEqual(self.state("solution8"), "out of date")
        self.assertEqual(self.state("plot"), "waiting")
        self.assertCountEqual(self.study.run("plot")["ran"], ["solve8", "make-plot"])
        self.assertEqual(self.study.read("plot"), b"A BY 8")

    def test_an_exact_result_survives_the_withdrawal(self):
        self.study.run()
        self.threads_claim()
        self.assertEqual(self.study.run()["reused"], [])
        self.study.withdraw("no-threads", "Never mind")
        self.assertTrue(self.study.check("solution8", "plot")["current"])

    def test_an_output_that_depends_forces_a_run_that_replaces_both(self):
        self.threads_claim()
        self.study.run("solution4", "plot")
        self.assertEqual(self.study.read("plot"), b"A BY 4")
        report = self.study.run()
        self.assertCountEqual(report["ran"], ["solve8", "make-plot"])
        self.assertEqual(self.study.read("solution8"), b"A by 8")
        self.assertTrue(report["current"])

    def test_one_batch_does_not_compute_the_same_twice(self):
        self.threads_claim()
        report = self.study.run("solution4", "plot")
        self.assertEqual(len([r for r in report["ran"] if r.startswith("solve")]), 1)
        self.assertTrue(report["current"])
        self.assertEqual(self.study.read("solution4"), self.study.read("solution8"))

    def test_a_result_after_one_that_was_not_computed_twice(self):
        self.threads_claim()
        self.study.run("solution4", "plot")
        self.write("matrix.txt", "B")
        report = self.study.run("solution4", "plot")
        self.assertIn("make-plot", report["ran"])
        self.assertTrue(report["current"])
        self.assertTrue(self.study.read("plot").startswith(b"B BY"))

    def test_a_correctness_claim_does_not_allow_reuse(self):
        self.study.claim("correct", "The solver is correct")
        self.study.depend("code", because="correct", given={"code": "solver.py"}, template="solve")
        self.study.run()
        self.write("solver.py", (self.root / "solver.py").read_text() + "# edited\n")
        self.assertEqual(self.state("solution8"), "out of date")
        self.assertIn("solve8", self.study.run()["ran"])


class Judging(StudyCase):
    def judge(self, **changes):
        return self.study.judge(**{
            "claim": "no-threads", "text": "Threads do not matter", "who": "Ada",
            "reasoning": "The difference is tiny", "evidence": ["difference"], **changes})

    def setUp(self):
        super().setUp()
        self.solver()
        s = self.study
        s.template("diff", ["sh", "-c", "cat {a:path} {b:path} > {o}"], outputs=["o"])
        s.use("diff", inputs={"a": "solution4", "b": "solution8"}, outputs={"o": "difference"})

    def test_the_reasoning_is_the_assumption(self):
        self.study.run()
        self.judge()
        self.assertEqual(self.state("no-threads"), "current")
        self.assertIn("no-threads.reasoning", self.roots("no-threads"))
        self.assertNotIn("no-threads", self.roots("no-threads"))

    def test_changed_evidence_needs_a_person(self):
        self.study.run()
        self.judge()
        self.write("matrix.txt", "B")
        self.assertEqual(self.state("no-threads"), "waiting")
        self.study.run()
        self.assertEqual(self.state("no-threads"), "needs review")
        self.judge()  # running the same script again is no review
        self.assertEqual(self.state("no-threads"), "needs review")
        self.study.confirm("no-threads", who="Bob")
        self.assertEqual(self.state("no-threads"), "current")
        self.assertEqual(self.study.show("no-threads")["run"]["who"], "Bob")

    def test_a_claim_does_not_support_itself(self):
        self.study.run()
        self.judge()
        kept = self.study.ignore("threads", because="no-threads", given={"code": "solver.py"},
                                 template="solve", outputs=["solution"])
        why = "this result is evidence for it"
        self.assertEqual((kept["counts_for"], kept["not_for"]), ([], {"solution4": why, "solution8": why}))
        self.assertEqual(self.study.judge("no-threads", reasoning="The difference is tiny", who="Ada",
                                          evidence=["difference"])["evidence_kept_exact"],
                         ["solution4", "solution8"])
        self.solve(16)
        self.assertEqual(self.study.run("solution16")["ran"], [])
        # Real threads stay visible, because the evidence rests on them.
        self.assertLessEqual({"solve4.threads", "solve8.threads"}, self.roots("solution16"))
        self.assertNotIn("solve16.threads", self.roots("solution16"))

    def test_evidence_that_was_reused_must_run_first(self):
        self.threads_claim()
        self.study.run("solution4")
        self.study.run("difference")
        self.assertEqual(self.study.read("difference"), b"A by 4A by 4")
        with self.assertRaisesRegex(Error, "now evidence for 'no-threads'.*judge again"):
            self.judge()
        self.study.run("difference")
        self.assertEqual(self.study.read("difference"), b"A by 4A by 8")
        self.judge()
        self.assertEqual(self.state("no-threads"), "current")

    def test_a_judgment_needs_reasons_and_results(self):
        with self.assertRaisesRegex(Error, "not run"):
            self.judge()
        with self.assertRaisesRegex(Error, "reasoning"):
            self.judge(reasoning=" ")

    def test_removing_a_judgment_leaves_an_assumption(self):
        self.study.run()
        self.judge()
        self.study.remove("judge:no-threads")
        self.assertEqual(self.roots("no-threads"), {"no-threads"})


class Values(StudyCase):
    def test_values_reach_the_command_or_a_file(self):
        s = self.study
        s.value("text", "two words")
        s.template("t", ["sh", "-c", "echo {a:value} {b:value} > {o}; cat config.json >> {o}"],
                   outputs=["o"], inputs={"config": "config.json"})
        s.use("t", inputs={"a": "text", "b": 1.5, "config": {"k": [1]}}, outputs={"o": "out"})
        s.run()
        first, second = s.read("out").decode().splitlines()
        self.assertEqual(first, "two words 1.5")
        self.assertEqual(json.loads(second), {"k": [1]})

    def echo(self, slot, *sources):
        """Pass data to a command that shows its argument, and say whether it ran."""
        self.study.template("echo", ["sh", "-c", "printf '<%s>' \"$1\" > {o}", "sh", slot],
                            outputs=["o"])
        found = []
        for source in sources:
            self.study.use("echo", name="e", inputs={"x": source}, outputs={"o": "shown"})
            ran = self.study.run("shown")["ran"]
            found.append((self.study.read("shown").decode(), bool(ran)))
        return found

    def four(self):
        s = self.study
        s.value("threads", 4)
        s.value("panels", 4)
        s.file(self.write("four.txt", "4"))
        s.file(self.write("line.txt", "4\n"))

    def test_a_value_is_the_contents_whoever_keeps_the_file(self):
        self.four()
        self.assertEqual(self.echo("{x:value}", "threads", "panels", "four.txt", "line.txt"),
                         [("<4>", True), ("<4>", False), ("<4>", False), ("<4>", True)])

    def test_a_path_is_a_file_name_whoever_keeps_the_file(self):
        self.four()
        s = self.study
        s.file("four.csv", self.write("four.csv", "4"))
        sources = "threads", "panels", "four.txt", "four.csv", "line.txt"
        ran = True, False, False, False, True
        self.assertEqual(self.echo("{x:path}", *sources), [("<x>", r) for r in ran])
        self.assertEqual(self.echo("{x:path=n.json}", *sources), [("<n.json>", r) for r in ran])

    def test_a_renamed_file_is_the_same_input(self):
        self.four()
        s = self.study
        s.file("n", "four.txt")
        self.echo("{x:path}", "n")
        s.file("n", self.write("four.csv", "4"))
        self.assertEqual(self.state("shown"), "current")

    def test_only_a_file_has_a_name_of_its_own(self):
        self.four()
        s = self.study
        s.claim("c", "Something")
        for source in ("threads", "c"):
            with self.assertRaisesRegex(Error, "has none"):
                self.echo("{x:path:own}", source)
        s.file("n", "four.txt")
        self.echo("{x:path:own}", "n")
        s.value("n", 4)
        self.assertEqual(self.state("shown"), "out of date")
        with self.assertRaisesRegex(Error, "has none"):
            s.run()

    def test_a_folder_can_have_another_name(self):
        self.four()
        s = self.study
        s.template("ls", ["sh", "-c", "ls {in/:path=data/raw} data > {o}"], outputs=["o"])
        s.use("ls", name="l", inputs={"in/": {"a.csv": "four.txt"}}, outputs={"o": "listed"})
        self.assertEqual(s.run()["failed"], {})
        self.assertEqual(s.read("listed").decode().split(), ["data:", "raw", "data/raw:", "a.csv"])

    def test_a_renamed_file_is_another_input_if_it_keeps_its_name(self):
        self.four()
        s = self.study
        s.file("n", "four.txt")
        self.echo("{x:path:own}", "n")
        s.file("n", self.write("other/four.txt", "4"))  # only its folder changed
        self.assertEqual(self.state("shown"), "current")
        s.file("n", self.write("four.csv", "4"))
        self.assertEqual(s.show("shown")["reasons"], [
            {"changed": "the file name of n", "used": "four.txt", "now": "four.csv"}])
        self.assertEqual(self.echo("{x:path:own}", "n"), [("<four.csv>", True)])
        s.file("n", "four.txt")
        self.assertEqual(self.echo("{x:path:own}", "n"), [("<four.txt>", False)])

    def test_an_ignored_input_may_have_another_name(self):
        self.four()
        s = self.study
        s.file("a", "four.txt")
        s.file("b", self.write("four.csv", "4"))
        s.template("t", "cp {x:path:own} {o}", outputs=["o"])
        s.use("t", name="t1", inputs={"x": "a"}, outputs={"o": "one"})
        s.use("t", name="t2", inputs={"x": "b"}, outputs={"o": "two"})
        s.claim("same", "It does not matter")
        s.ignore("x", because="same", given={}, template="t")
        self.assertEqual(len(s.run()["ran"]), 1)
        self.assertEqual(self.state("two"), "current")
        self.assertEqual(s.show("two")["run"]["reused_despite"], [
            {"input": "the file name of b", "used": "four.txt", "asked": "four.csv", "because": "same"}])

    def test_compare_shows_different_names(self):
        self.four()
        s = self.study
        s.file("four.csv", self.write("four.csv", "4"))
        s.template("t", "cp {x:path:own} {o}", outputs=["o"])
        s.use("t", name="t1", inputs={"x": "four.txt"}, outputs={"o": "one"})
        s.use("t", name="t2", inputs={"x": "four.csv"}, outputs={"o": "two"})
        s.run()
        self.assertEqual(s.compare("one", "two")["differences"],
                         [{"at": "x > name", "a": "four.txt", "b": "four.csv"}])

    def test_a_new_name_only_matters_after_the_step_above_ran(self):
        s = self.study
        s.template("make", "touch {o}", outputs={"o": "a.txt"})
        s.use("make", name="m", outputs={"o": "made"})
        self.assertEqual(self.echo("{x:path:own}", "made"), [("<a.txt>", True)])
        s.template("make", "touch {o}", outputs={"o": "a.csv"})
        self.assertEqual(self.echo("{x:path:own}", "made"), [("<a.csv>", True)])

    def test_a_strange_file_name_needs_one_in_the_template(self):
        s = self.study
        s.template("t", "cp {x:path:own} {o}", outputs=["o"])
        for i, name in enumerate(("two words", "-f", "a;b")):
            s.file(f"f{i}", self.write(name, "4"))
            with self.assertRaisesRegex(Error, "in the template"):
                s.use("t", name="t1", inputs={"x": f"f{i}"})
        s.template("t", "cp {x:path} {o}", outputs=["o"])
        s.use("t", name="t1", inputs={"x": "f0"}, outputs={"o": "out"})
        self.assertEqual(s.run()["failed"], {})

    def test_path_and_value_never_share_a_result(self):
        self.four()
        self.assertEqual(self.echo("{x:value}", "threads"), [("<4>", True)])
        self.assertEqual(self.echo("{x:path}", "threads"), [("<x>", True)])

    def test_a_fixed_file_name_makes_the_origin_irrelevant(self):
        self.four()
        s = self.study
        s.template("copy", "cp n.txt {o}", outputs=["o"], inputs={"n": "n.txt"})
        for source, ran in (("threads", True), ("four.txt", False)):
            s.use("copy", name="c", inputs={"n": source}, outputs={"o": "out"})
            self.assertEqual(bool(s.run("out")["ran"]), ran)

    def test_a_result_can_be_a_value(self):
        s = self.study
        s.value("n", 3)
        s.template("twice", ["sh", "-c", "echo $((2 * {n:value})) > {o}"], outputs=["o"])
        s.use("twice", name="a", inputs={"n": "n"}, outputs={"o": "six"})
        s.use("twice", name="b", inputs={"n": "six"}, outputs={"o": "twelve"})
        self.assertEqual(s.run()["failed"], {})
        self.assertEqual(s.read("twelve"), b"12\n")
        s.value("n", 5)
        self.assertCountEqual(s.run()["ran"], ["a", "b"])
        self.assertEqual(s.read("twelve"), b"20\n")

    def test_what_cannot_be_a_value_is_refused(self):
        s = self.study
        s.template("t", "echo {x:value} {o}", outputs=["o"])
        for name, data in (("binary", b"\xff\xfe"), ("zero", b"a\0b"), ("large", b"a" * 200_000)):
            (self.root / name).write_bytes(data)
            s.file(name)
            with self.assertRaisesRegex(Error, f"'{name}' .*Pass it as a path"):
                s.use("t", name="t1", inputs={"x": name})
        # A result is only known later.
        s.template("make", ["sh", "-c", "printf '\\377' > {o}"], outputs=["o"])
        s.use("make", name="m", outputs={"o": "made"})
        s.use("t", name="t1", inputs={"x": "made"})
        self.assertIn("'made' is not text", s.run()["failed"]["t1"]["error"])

    def test_data_can_move_between_your_file_and_a_kept_one(self):
        self.four()
        self.assertEqual(self.echo("{x:value}", "threads"), [("<4>", True)])
        self.study.file("threads", "four.txt")
        self.assertEqual(self.state("shown"), "current")
        self.study.value("threads", 8)
        self.assertEqual(self.state("shown"), "out of date")
        self.assertEqual(self.echo("{x:value}", "threads"), [("<8>", True)])

    def test_contents_survive_cleaning_and_their_loss_is_noticed(self):
        s = self.study
        s.value("unused", "keep me")
        s.claim("c", "Something holds")
        s.clean()
        self.assertEqual(s.read("unused"), b"keep me")
        self.assertEqual(s.read("c"), b"Something holds")
        s.blobs.path(s.data("unused")["content"]).unlink()
        self.assertEqual(self.state("unused"), "missing")
        self.assertEqual(s.verify()["deleted"], ["unused"])
        self.assertTrue(s.listing())
        with self.assertRaisesRegex(Error, "Declare it again"):
            s.read("unused")
        s.value("unused", "keep me")
        self.assertEqual(self.state("unused"), "current")

    def test_cores_from_an_input(self):
        s = self.study
        s.template("t", ["sh", "-c", "echo $OMP_NUM_THREADS {n:value} > {o}; nproc >> {o}"],
                   outputs=["o"], resources={"cores": "n"})
        s.use("t", inputs={"n": 2}, outputs={"o": "out"})
        s.run()
        self.assertEqual(s.read("out").split(), [b"2", b"2", b"2"])
        with self.assertRaisesRegex(Error, "whole number"):
            s.use("t", inputs={"n": 1.5}, outputs={"o": "out2"})
        s.file("two", self.write("two.txt", "2\n"))
        s.use("t", inputs={"n": "two"}, outputs={"o": "out3"})
        s.run("out3")
        self.assertEqual(s.read("out3").split(), [b"2", b"2", b"2"])
        self.write("two.txt", "many")
        with self.assertRaisesRegex(Error, "cores must be a whole number.*'many'"):
            s.run("out3")
        with self.assertRaisesRegex(Error, "cannot wait for a result"):
            s.use("t", inputs={"n": "out"}, outputs={"o": "out4"})


if __name__ == "__main__":
    unittest.main()

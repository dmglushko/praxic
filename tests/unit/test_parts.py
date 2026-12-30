"""Taking parts out of a study, and bringing them into others."""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import praxic
from praxic import Error
from praxic.cli import main
from tests.graph.helpers import MapCase
from tests.helpers import StudyCase, downgrade, stranded
from tests.scenarios.test_histories import Histories
from tests.unit.test_lean import HAVE_LEAN
from tests.workflow.helpers import SlurmCase


class PartCase(StudyCase):
    def setUp(self):
        super().setUp()
        self.away = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def take(self, *names, to="part", study=None):
        self.report = (study or self.study).extract(self.away / to, list(names) or None)
        part = praxic.open_study(self.away / to)
        self.addCleanup(part.close)
        return part

    def fresh(self, name="mine"):
        study = praxic.open_study(self.away / name, create=True)
        self.addCleanup(study.close)
        return study

    def same(self, part, study=None):
        study = study or self.study
        for name in part.names():
            self.assertEqual(part.show(name)["state"], study.show(name)["state"], name)
            traces = part.trace(name), study.trace(name)
            for trace in traces:  # a log has another path in the part, but there are as many
                if "last_failure" in trace:
                    trace["last_failure"]["logs"] = len(trace["last_failure"]["logs"])
            self.assertEqual(*traces, name)


class Selecting(PartCase, MapCase):
    def test_what_it_holds(self):
        self.upper("solution4")
        self.solve(16)
        self.study.run()
        part = self.take("plot")
        self.assertEqual({op["name"] for op in part.operations()}, {"solve4", "make-plot"})
        self.assertCountEqual(part.names(), ["solver.py", "matrix", "solve4.threads", "solution4", "timing4", "plot"])
        self.assertEqual(part.read("timing4"), b"4")
        self.same(part)

    def test_an_operation_brings_all_its_results_and_unknown_names_are_refused(self):
        self.study.run()
        self.assertEqual(self.take("solve8").read("timing8"), b"8")
        self.assertEqual(self.report["results"], ["solution8", "timing8"])
        with self.assertRaisesRegex(Error, "Did you mean"):
            self.study.extract(self.away / "other", ["solutoin8"])
        with self.assertRaisesRegex(Error, "Name the results"):
            self.study.extract(self.away / "other", [])
        self.assertEqual(os.listdir(self.away), ["part"])

    def test_claims_that_do_not_count_or_were_withdrawn_come_along(self):
        self.judged()
        self.threads_claim()
        self.study.run()
        self.edit_solver()
        self.study.withdraw("no-threads", "They do")
        part = self.take("solution8")
        self.same(part)
        self.assertEqual(part.map("solve8"), self.study.map("solve8"))
        self.assertEqual(part.status()["next"], self.study.status()["next"])

    def test_the_claim_behind_a_reused_run_after_its_rule_is_gone(self):
        self.threads_claim()
        self.study.run("solution4")
        self.study.run("solution8")
        self.study.depend("threads", template="solve")
        part = self.take("solution8")
        self.assertIn("no-threads", part.names())
        self.assertEqual(part.show("solution8")["run"]["reused_despite"],
                         self.study.show("solution8")["run"]["reused_despite"])
        self.study.remove("no-threads")
        self.same(self.take("solution8", to="again"))

    def test_the_whole_study_with_what_nothing_uses(self):
        self.study.template("unused", "cp {a:path} {b}", outputs=["b"])
        self.study.run()
        part = self.take()
        self.assertEqual(part.listing(), self.study.listing())
        self.assertEqual(part.check(), self.study.check())
        self.assertNotIn("results", part.verify()["part"])

    def test_a_part_of_a_part_and_of_an_import(self):
        self.upper()
        self.study.run()
        part = self.take("plot")
        again = self.take("solution8", to="again", study=part)
        self.same(again)
        self.assertEqual(again.verify()["missing_logs"], [])
        self.assertEqual(again.verify()["part"]["earlier"]["from"], str(self.root))
        mine = self.fresh()
        mine.import_study(self.root, "up")
        third = self.take("up/plot", to="third", study=mine)
        for path in (self.root, self.away / "part", self.away / "again"):
            shutil.rmtree(path)
        self.assertTrue(third.check()["current"], third.check())
        self.assertTrue(third.verify()["complete"])
        self.assertEqual(third.verify()["missing_logs"], [])
        self.assertEqual(third.read("up/plot"), b"A BY 8")
        (third.root / third.data("up/matrix")["path"]).write_text("B")
        self.assertCountEqual(third.run("up/plot")["ran"], ["up/solve8", "up/make-plot"])


class Files(PartCase):
    def test_files_outside_the_study_keep_their_names(self):
        s = self.study
        outside = self.away / "elsewhere"
        for name in ("a/data.txt", "b/data.txt"):
            (outside / name).parent.mkdir(parents=True)
            (outside / name).write_text(name)
        s.file("a", outside / "a/data.txt")
        s.file("b", os.path.relpath(outside / "b/data.txt", self.root))
        s.template("t", ["sh", "-c", "basename {a:path:own} > {o}; cat {b:path} >> {o}"], outputs=["o"])
        s.use("t", inputs={"a": "a", "b": "b"}, outputs={"o": "out"})
        s.run()
        part = self.take("out")
        shutil.rmtree(outside)
        self.assertTrue(part.check()["current"], part.check())
        self.assertTrue(part.verify()["complete"])
        part.run("out", fresh=True)
        self.assertEqual(part.read("out"), b"data.txt\nb/data.txt")
        self.assertNotEqual(self.state("out"), "current")

    def test_a_file_that_changed_after_the_run(self):
        self.solver(threads=(4,))
        self.study.run()
        self.write("matrix.txt", "B")
        part = self.take("solution4")
        self.assertEqual(self.report["not_current"], {"solution4": "out of date"})
        self.same(part)
        self.assertEqual((part.root / "matrix.txt").read_text(), "B")
        used = part.show("solution4")["run"]["input_digests"]["matrix"]
        self.assertEqual(part.blobs.read(used), b"A")

    def test_an_occupied_folder_is_refused_and_a_failed_attempt_leaves_nothing(self):
        self.solver(threads=(4,))
        self.study.run()
        self.write("mine/notes.txt", "keep")
        for folder in ("mine", ".", "matrix.txt", ".praxic/part"):
            with self.subTest(folder), self.assertRaises(Error):
                self.study.extract(folder, ["solution4"])
        (self.away / "empty").mkdir()
        self.assertTrue(self.take("solution4", to="empty").check()["current"])
        before = sorted(os.listdir(self.root))
        with mock.patch("praxic.parts._write", side_effect=OSError("disk full")), \
                self.assertRaisesRegex(Error, "disk full"):
            self.study.extract("part", ["solution4"])
        self.assertEqual(sorted(os.listdir(self.root)), before)
        self.study.extract("part", ["solution4"])  # a relative folder starts at the study, as in save
        self.assertTrue((self.root / "part/.praxic/study.db").is_file())

    def test_a_file_edited_meanwhile(self):
        self.solver(threads=(4,))
        self.study.run()
        copy = shutil.copy

        def edited(source, target):
            copy(source, target)
            Path(source).write_text("changed meanwhile")

        with mock.patch("praxic.parts.shutil.copy", edited), self.assertRaisesRegex(Error, "Try again"):
            self.study.extract(self.away / "part", ["solution4"])
        self.assertEqual(os.listdir(self.away), [])

    def test_the_original_does_not_change(self):
        self.solver()
        self.study.run("solution4")
        self.study.close()

        def snapshot():
            return {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.rglob("*") if p.is_file()}

        before = snapshot()
        self.assertEqual(main(["--root", str(self.root), "extract", str(self.away / "part"), "solve4"]), 0)
        self.assertEqual(snapshot(), before)

    def test_a_study_of_an_earlier_format(self):
        self.solver()
        self.study.run()
        downgrade(self.study, 10)
        self.same(self.take("solution8"))
        self.assertEqual(self.study.records.version, 10)


class Missing(PartCase):
    def test_damaged_bytes_are_left_out_and_named(self):
        self.solver(threads=(4,))
        self.study.run()
        path = self.study.blobs.path(self.study.show("solution4")["digest"])
        path.chmod(0o644)
        path.write_text("damaged")
        part = self.take("solution4")
        self.assertFalse(self.report["complete"])
        self.assertEqual(self.report["deleted"], ["solution4"])
        self.assertEqual(part.verify()["part"]["damaged"], ["solution4"])
        self.assertFalse([p for p in part.blobs.directory.iterdir() if p.read_text() == "damaged"])
        part.run("solution4")
        self.assertEqual(part.read("solution4"), b"A by 4")

    def test_logs_stay_through_clean_and_their_loss_is_named(self):
        self.solver(threads=(4,))
        self.study.run()
        part = self.take("solution4")
        part.clean()
        self.assertEqual(part.verify()["missing_logs"], [])
        shutil.rmtree(part.root / ".praxic/logs")
        self.assertEqual(part.verify()["missing_logs"], ["solution4", "timing4"])
        self.assertTrue(part.show("solution4")["run"]["log_unavailable"])

    def test_the_text_names_what_is_missing(self):
        self.solver(threads=(4,))
        self.study.run()
        self.study.drop("solution4")
        shutil.rmtree(self.root / ".praxic/history")
        with mock.patch("builtins.print") as out:
            main(["--root", str(self.root), "extract", str(self.away / "part"), "solution4"])
            main(["--root", str(self.away / "part"), "status"])
        text = "\n".join(str(c.args[0]) for c in out.call_args_list if c.args)
        for expected in ("No bytes kept for solution4", "No log is kept for solution4", "installed on the machine",
                         f"Taken from {self.root}"):
            self.assertIn(expected, text)


class Unfinished(PartCase, SlurmCase):
    def test_failed_and_blocked_steps_with_their_logs(self):
        self.commands("echo oh no >&2; test {n:value} = 0 && echo 0 > {o}", 2)
        self.upper("o1", "plot")
        s = self.study
        s.use("work", inputs={"n": 1}, outputs={"o": "twin"}, name="shares-command")
        s.run()
        for name in ("plot", "o1", "twin"):
            with self.subTest(name):
                part = self.take(name, to=name)
                self.same(part)
                self.assertEqual(self.report["not_current"], {name: self.state(name)})
                self.assertEqual(part.check()["current"], False)
        failure = part.show("twin").get("last_failure") or part.show("o1")["last_failure"]
        self.assertEqual((part.root / failure["logs"][0]).read_text(), "oh no\n")
        part.clean()
        self.assertTrue((part.root / failure["logs"][0]).is_file())
        mine = self.fresh()
        mine.import_study(self.away / "plot", "p")
        self.assertEqual(mine.show("p/plot")["state"], "blocked")
        failure = mine.show("p/o1")["last_failure"]
        self.assertEqual((mine.root / failure["logs"][0]).read_text(), "oh no\n")
        self.assertNotIn("log_unavailable", failure)
        # Once it works here, the failure there says nothing about the result here.
        mine.template("p/work", ["sh", "-c", "echo {n:value} > {o}"], outputs=["o"])
        mine.run("p/o1")
        mine.import_study(self.away / "plot", "p")
        self.assertNotIn("last_failure", mine.show("p/o1"))

    def test_work_that_is_still_running(self):
        self.commands("echo {n:value} > {o}", 2)
        self.upper("o0", "plot")
        self.study.run("plot")
        batch = stranded(self.study, "o0", fresh=True, host="elsewhere")
        part = self.take("plot")
        self.assertEqual(part.verify()["part"]["unfinished"]["w0"]["batch"], batch.name)
        self.assertEqual((part.status()["running"], part.show("plot")["state"]), ([], "current"))
        self.assertEqual(part.run()["ran"], [])
        self.assertNotIn("unfinished", self.take("o1", to="other").verify()["part"])
        self.assertEqual(part.run("o0", fresh=True)["ran"], ["w0"])

    def test_an_earlier_run_that_a_plan_would_reuse(self):
        self.commands("echo {n:value} > {o}", 1)
        self.study.run()
        self.study.value("w0.n", 7)
        self.study.run()
        self.study.value("w0.n", 0)
        part = self.take("o0")
        self.assertEqual(part.show("o0")["state"], "out of date")
        self.assertEqual(part.run()["ran"], [])
        self.assertEqual(part.read("o0"), b"0\n")


class ComingBack(PartCase):
    """Newer versions of a part, in a study that has an older one."""

    def setUp(self):
        super().setUp()
        self.solver()
        self.study.run()
        self.study.judge("good", "It is fine", evidence="solution8", who="Ada", reasoning="I looked")
        self.mine = self.fresh()
        self.versions = 0

    def bring(self, *names):
        self.versions += 1
        part = self.take(*names, to=f"v{self.versions}")
        report = self.mine.import_study(part.root, "p")
        for name in part.names():
            self.assertEqual(self.mine.show(f"p/{name}")["state"], self.state(name), name)
        return report

    def runs(self):
        return self.mine.records.db.execute("SELECT COUNT(*) FROM operation WHERE happened IS NOT NULL").fetchone()[0]

    def test_equal_data_is_shared_and_equal_work_reused(self):
        self.mine.import_study(self.root, "all")
        copies, runs = len(os.listdir(self.mine.blobs.directory)), self.runs()
        self.bring("good")
        self.assertEqual((len(os.listdir(self.mine.blobs.directory)), self.runs()), (copies, runs))
        self.mine.clone("p/solve8", "again", outputs={"solution": "s", "timing": "t"})
        self.assertEqual(self.mine.run("s")["ran"], [])

    def test_a_judgment_that_was_taken_back(self):
        self.bring("good")
        self.mine.judge("all", "Together", evidence="p/good", who="Bob", reasoning="It adds up")
        self.study.remove("judge:good")
        self.bring("good")
        self.assertEqual(self.mine.show("p/good")["state"], "assumed")
        self.assertIsNone(self.mine.producer("p/good"))

    def test_what_was_judged_here_stays(self):
        self.study.claim("open", "Nobody looked yet")
        self.study.ignore("threads", because="open", given={}, operation="solve8", outputs=["solution"])
        self.bring("solution8")
        self.mine.judge("p/open", evidence="p/timing8", who="Bob", reasoning="I looked")
        self.mine.import_study(self.away / "v1", "p")
        self.assertEqual(self.mine.producer("p/open")["name"], "judge:p/open")
        self.assertEqual(self.mine.show("p/open")["state"], "current")

    def test_a_result_from_another_operation_and_a_file_in_its_place(self):
        self.upper()
        self.study.run()
        self.bring("plot")
        self.study.remove("make-plot", cascade=True)
        self.study.template("lower", ["sh", "-c", "tr A-Z a-z < {x:path} > {y}"], outputs=["y"])
        self.study.use("lower", inputs={"x": "solution8"}, outputs={"y": "plot"}, name="other-way")
        self.study.run()
        self.bring("plot")
        self.assertEqual(self.mine.read("p/plot"), b"a by 8")
        self.study.remove("plot", cascade=True)
        self.study.file("plot", self.write("plot.txt", "by hand"))
        self.bring("plot")
        self.assertEqual(self.mine.read("p/plot"), b"by hand")
        self.study.remove("plot")
        self.upper()
        self.study.run()
        self.bring("plot")
        self.assertEqual(self.mine.read("p/plot"), b"A BY 8")
        self.assertTrue(self.mine.check()["current"])

    def test_one_of_two_results_moves_to_another_operation(self):
        self.bring("solution8")
        self.mine.template("copy", "cp {x:path} {y}", outputs=["y"])
        self.mine.use("copy", inputs={"x": "p/timing8"}, outputs={"y": "kept"}, name="copy")
        self.mine.run()
        self.study.remove("solve8", cascade=True)
        self.upper("solution4", "solution8")
        self.study.run()
        self.bring("solution8")
        self.assertEqual(self.mine.read("p/solution8"), b"A BY 4")
        self.assertEqual(self.mine.show("kept")["state"], "current")

    def test_a_changed_template_that_no_longer_fits_is_refused_as_a_whole(self):
        self.bring("solution4", "solution8")
        self.study.remove("solve4", cascade=True)
        self.study.remove("solve8", cascade=True)
        self.study.template("solve", "cp {matrix:path} {solution}", outputs=["solution"])
        self.study.use("solve", name="solve8", inputs={"matrix": "matrix"}, outputs={"solution": "solution8"})
        part = self.take("solution8", to="changed")
        before = self.mine.listing()
        with self.assertRaisesRegex(Error, "p/solve4.*no longer there"):
            self.mine.import_study(part.root, "p")
        self.assertEqual(self.mine.listing(), before)
        for name in ("solution4", "timing4"):
            if f"p/{name}" in self.mine.names():
                self.mine.remove(f"p/{name}", cascade=True)
        self.mine.import_study(part.root, "p")
        self.mine.run()
        self.assertEqual(self.mine.read("p/solution8"), b"A")


@unittest.skipUnless(HAVE_LEAN, "needs Lean")
class Proofs(PartCase):
    def setUp(self):
        super().setUp()
        s = self.study
        for name, value in (("x", 1), ("y", 5), ("z", 9)):
            s.value(name, value)
        s.claim("small", "x is small", lean="x < 2")

    def prove(self, folder):
        self.study.lean_export(folder, {"x": "x", "y": "y", "small": "small"})
        folder = self.root / folder
        (folder / "Main.lean").write_text(
            "import Praxic\nopen Praxic\ntheorem t : small := by\n  unfold small\n  have := x_eq\n  grind\n"
            "theorem other : y < 6 := by\n  have := y_eq\n  grind\n")
        self.study.lean_check(folder)

    def test_a_proof_can_be_checked_again_in_the_part(self):
        for folder in (self.root / "proof", self.away / "beside"):
            with self.subTest(folder):
                self.prove(folder)
                part = self.take("small", to=f"from-{folder.name}")
                self.assertEqual({n: part.show(n)["state"] for n in part.names()},
                                 {n: self.state(n) for n in part.names()})
                self.assertEqual(part.verify()["unchecked_proofs"], {})
                self.assertNotIn("z", part.names())
                self.assertRegex(str(part.verify()["installed_programs"]), r"Lean \d")
                shutil.rmtree(folder)
                project = part.show("small")["run"]["project"]
                self.assertFalse(os.path.isabs(project))
                (part.root / project / "Main.lean").open("a").write("\n")
                self.assertEqual(part.status()["next"], [f"praxic prove {project}"])
                part.lean_check(project)
                self.assertTrue(part.check()["current"])
                part.value("x", 3)
                self.assertFalse(part.check("small")["current"])
                self.study.remove("lean:t")
                self.study.remove("lean:other")

    def test_a_proof_that_cannot_be_checked_there_is_named(self):
        self.prove("proof")
        (self.root / "proof/Praxic.lean").unlink()
        part = self.take("small")
        self.assertIn("Praxic.lean is missing", part.verify()["unchecked_proofs"]["small"])
        mine = self.fresh()
        mine.import_study(self.root, "up")
        part = self.take("up/small", to="again", study=mine)
        self.assertTrue(part.check()["current"])
        self.assertIn(str(self.root), part.verify()["unchecked_proofs"]["up/small"])


class RandomHistories(PartCase):
    """After any history, a part agrees with the study, and so does an import that is brought up to date."""

    def follow(self, seed):
        case = Histories()
        case.root, case.study = self.root, self.study
        case.start(seed)
        mine = self.fresh()
        for turn in range(5):
            for _ in range(3):
                change = case.random.choice([case.edit_file, case.edit_template, case.wire, case.switch_claim,
                                             case.run_all, case.run_one, case.delete, case.clean])
                case.history.append(change.__name__)
                change()
            name = case.random.choice(case.results())
            part = self.take(name, to=f"part{turn}")
            self.same(part)
            for key in ("run", "reused"):
                self.assertEqual(part.plan(name)[key], self.study.plan(name)[key], case.history)
            mine.import_study(part.root, "p")
            for data in part.names():
                # A withdrawal stays until someone restores it here.
                if any(case.claimed.values()) and "withdrawn" in str(mine.trace(f"p/{data}")):
                    for claim in ("p/claimT", "p/claimU"):
                        if claim in mine.names() and case.claimed[claim[-1]]:
                            mine.restore(claim)
                self.assertEqual(mine.show(f"p/{data}")["state"], self.state(data), (data, case.history))


for number in range(6):
    setattr(RandomHistories, f"test_history_{number}", lambda self, seed=number: self.follow(seed))


class Interface(PartCase):
    def test_the_command_line_reports_as_json_and_the_part_is_an_ordinary_study(self):
        self.solver(threads=(4,))
        self.study.run()
        with mock.patch("builtins.print") as out:
            self.assertEqual(main(["--root", str(self.root), "--json", "extract", str(self.away / "p"), "solution4"]), 0)
        report = json.loads(out.call_args.args[0])
        self.assertEqual((report["folder"], report["results"], report["complete"]),
                         (str(self.away / "p"), ["solution4"], True))
        with sqlite3.connect(self.away / "p/.praxic/study.db") as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        db.close()
        for argv in (["check"], ["verify"], ["run"], ["view", str(self.away / "graph.html")]):
            with mock.patch("builtins.print"):
                self.assertEqual(main(["--root", str(self.away / "p"), *argv]), 0, argv)


if __name__ == "__main__":
    unittest.main()

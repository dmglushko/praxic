"""Taking parts out of a study, and bringing them into others."""

import json
import os
import shutil
import tempfile
import time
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
        self.assertTrue(third.verify()["data_complete"])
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
        self.assertTrue(part.verify()["data_complete"])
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
        with mock.patch("praxic.parts._Copy.write", side_effect=OSError("disk full")), \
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

    def test_a_folder_that_would_change_the_original_is_refused(self):
        self.solver(threads=(4,))
        self.study.run()
        for name in ("matrix.txt", "solver.py"):
            (self.root / name).unlink()
        states = self.study.check()
        (self.away / "link").symlink_to(self.root / ".praxic")
        (self.away / "back").symlink_to(self.root)
        for folder in ("matrix.txt", "matrix.txt/part", self.away / "link/part", self.away / "back/matrix.txt"):
            with self.subTest(folder), self.assertRaises(Error):
                self.study.extract(folder, ["solution4"])
        self.assertEqual(self.study.check(), states)
        self.assertEqual({p.name for p in self.root.iterdir()}, {".praxic"})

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
        self.assertFalse(self.report["data_complete"])
        self.assertEqual(self.report["deleted"], ["solution4"])
        self.assertEqual(part.verify()["part"]["damaged"].popitem()[1], "solution4")
        self.assertFalse([p for p in part.blobs.directory.iterdir() if p.read_text() == "damaged"])
        part.run("solution4")
        self.assertEqual(part.read("solution4"), b"A by 4")

    def test_logs_stay_through_clean_and_their_loss_is_named(self):
        self.solver(threads=(4,))
        self.study.run()
        part = self.take("solution4")
        part.clean()
        self.assertEqual(part.verify()["missing_logs"], [])
        log = part.root / part.show("solution4")["run"]["log"]
        text = log.read_text()
        log.chmod(0o644)
        log.write_text("changed")
        self.assertEqual(part.verify()["missing_logs"], ["solution4", "timing4"])
        self.assertEqual(self.take("solution4", study=part, to="next").verify()["missing_logs"], ["solution4", "timing4"])
        log.write_text(text)
        self.assertEqual(part.verify()["missing_logs"], [])
        shutil.rmtree(part.root / ".praxic/logs")
        self.assertEqual(part.verify()["missing_logs"], ["solution4", "timing4"])
        self.assertTrue(part.show("solution4")["run"]["log_unavailable"])

    def test_the_interpreter_of_a_script_is_named(self):
        script = self.root / self.write("tool", "#!/usr/bin/env python3\nimport sys\nopen(sys.argv[1], 'w').write('1')\n")
        script.chmod(0o755)
        self.study.file("tool")
        self.study.template("t", "{tool:path} {o}", outputs=["o"])
        self.study.use("t", inputs={"tool": "tool"}, outputs={"o": "out"})
        self.study.run()
        self.assertRegex(str(self.take("out").verify()["installed_programs"]), "/usr/bin/env python3")

    def test_the_text_names_what_is_missing(self):
        self.solver(threads=(4,))
        self.study.run()
        self.study.drop("solution4")
        shutil.rmtree(self.root / ".praxic/history")
        with mock.patch("builtins.print") as out:
            main(["--root", str(self.root), "extract", str(self.away / "part"), "solution4"])
            main(["--root", str(self.away / "part"), "status"])
        text = "\n".join(str(c.args[0]) for c in out.call_args_list if c.args)
        for expected in ("No bytes kept for solution4", "No intact log for solution4", "Started from the machine",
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
        self.assertIn("Operations that were unfinished when this part was taken: 1", part.verify()["lacks"])
        again = self.take("plot", study=part, to="again")
        self.assertIn("Operations that were unfinished when this part was taken: 1", again.verify()["lacks"])
        again.run("o0", fresh=True)
        self.assertNotIn("unfinished", str(again.verify()["lacks"]))
        self.assertEqual(part.run("o0", fresh=True)["ran"], ["w0"])
        self.assertNotIn("unfinished", part.verify()["part"])

    def test_an_earlier_run_that_a_plan_would_reuse(self):
        self.commands("echo {n:value} > {o}", 1)
        self.study.run()
        self.study.value("w0.n", 7)
        self.study.run()
        self.study.value("w0.n", 0)
        part = self.take("o0")
        self.assertEqual(part.show("o0")["state"], "out of date")
        self.assertTrue(part.verify()["data_complete"])
        self.assertEqual(part.run()["ran"], [])
        self.assertEqual(part.read("o0"), b"0\n")
        # Its bytes can be damaged like those of any other result.
        path = self.study.blobs.path(praxic.store.digest("0\n"))
        path.chmod(0o644)
        path.write_text("damaged")
        self.assertEqual([d["data"] for d in self.study.verify()["damaged"]], ["o0"])
        damaged = self.take("o0", to="damaged").verify()
        self.assertIn("Stored copies that were damaged when this part was taken: 1", damaged["lacks"])


class NothingIsForgotten(PartCase):
    """A new column, table, file or kind of record fails here until someone decides whether copies need it."""

    COLUMNS = {
        "attempt": "id origin run entry bytes",
        "retention": "id budget",
        "disposal": "token",
        "data": "name kind path content run because command lean about withdrawn followed",
        "operation": "id name does inputs outputs happened chosen",
        "rule": "id owner output input depends claim given pinned marked",
        "failure": "operation entry",
        "imported": "name prefix was withdrew taken",
        "tag": "name hidden about",
        "tagged": "data tag source",
        # Work in progress stays with the study that started it. See part.json.
        "claim": "id holder",
        "study": "id",
        "pool": "name archived owner submitter jobs request outcomes problems delivered machine follower cluster",
        "batch": "name pool number admitted operations report attempt",
        "reservation": "operation batch",
        "sqlite_sequence": "name seq",
    }
    FILES = {"kept", "changes", "copies", "study.db", "blobs", "logs", "digests.db", "part.json", "history", "batches", "batches.lock", "digests.db-journal"}

    def rows(self, study, strip=""):
        """All records of a study, with contents in place of what differs between equal studies."""
        db = study.records.db

        def plain(value):
            if isinstance(value, dict):
                return {k: plain(v) for k, v in value.items()}
            if isinstance(value, list):
                return [plain(v) for v in value]
            if strip and isinstance(value, str):
                for before in ("template ", "judge:", ""):
                    if value.startswith(before + strip):
                        return before + value.removeprefix(before + strip)
            return value

        def table(name, *json_columns):
            return [{k: plain(json.loads(v) if k in json_columns and v is not None else v) for k, v in dict(r).items()}
                    for r in db.execute(f"SELECT * FROM {name} ORDER BY rowid")]

        def table_of_tags():
            return [plain(dict(r)) for r in db.execute("SELECT * FROM tagged ORDER BY data, tag, source")]

        def happened(key):
            if key is None:
                return None
            run = next(dict(r) for r in db.execute("SELECT * FROM operation WHERE id = ?", (key,)))
            facts = json.loads(run["happened"])
            log = study.log_of(study.records.run(key))
            facts.pop("log_copy", None)
            return {**{k: run[k] for k in run.keys() - {"id", "name", "happened"}}, "facts": facts,
                    "log": log and log.read_bytes()}

        failures = table("failure", "entry")
        for row in failures:
            logs = study._outcomes({row["operation"]} if not strip else {strip + row["operation"]},
                                   study.batches.state.failures(), praxic.graph.Links(study))
            row["matches"] = [bool(m) for m in logs.values()]
            if "operation" in row["entry"]:
                self.assertEqual(row["entry"].pop("operation"), study.records.op_ids[strip + row["operation"]])
            for key in ("declaration", "copies"):
                row["entry"].pop(key, None)
        rules = table("rule", "given", "pinned")
        return {
            "data": sorted(({**r, "run": happened(r["run"])} for r in table("data", "because")), key=lambda r: r["name"]),
            "operation": sorted(({**r, "id": None} for r in table("operation", "inputs", "outputs") if r["happened"] is None),
                                key=lambda r: r["name"]),
            "rule": sorted(({**r, "id": None} for r in rules), key=str),
            "failure": sorted(failures, key=lambda r: r["operation"]),
            "tag": sorted(table("tag"), key=str),
            "tagged": table_of_tags(),
        }

    def everything(self):
        s = self.study
        self.solver()
        self.threads_claim()
        s.value("solve8.threads", 9, about="a note")
        s.claim("formal", "One is positive", lean="0 < 1", about="with Lean")
        s.use("solve", name="marked", outputs={"solution": "s", "timing": "t"}, inputs={
            "code": "solver.py", "matrix": praxic.irrelevant("matrix", because="formal", given={}), "threads": 3})
        s.run("solution4")
        s.run("solution8")
        s.template("fail", ["sh", "-c", "echo no >&2; false {x:path} {y}"], outputs=["y"], env={"MODE": "a"}, about="fails")
        s.use("fail", inputs={"x": "solution8"}, outputs={"y": "never"}, name="fails")
        self.upper("never", "blocked")
        s.run("blocked")  # another run of solve8 would replace the result that relies on a claim
        s.judge("good", "Fine", evidence="solution8", who="Ada", reasoning="I looked")
        s.withdraw("good", "I looked at the wrong one")
        s.remove_template("upper")
        s.value("unused", [1, 2])
        s.tag("final", "solution8", "good", about="In the paper")
        s.tag("old", "solution4", hide=True)
        s.tag("nothing-yet", about="Nobody has it")

    def test_every_record_is_copied_or_left_out_on_purpose(self):
        self.everything()
        db = self.study.records.db
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertEqual({t: " ".join(r[1] for r in db.execute(f"PRAGMA table_info({t})")) for t in tables}, self.COLUMNS)
        self.assertLessEqual(set(os.listdir(self.root / ".praxic")), self.FILES)
        want = self.rows(self.study)
        self.assertTrue(all(want.values()))
        self.assertTrue(any(r["because"] for r in want["data"]))
        self.assertTrue(any(r["marked"] for r in want["rule"]))
        self.assertTrue(all(all(r["matches"]) for r in want["failure"]))
        part = self.take()
        self.assertEqual(self.rows(part), want)
        mine = self.fresh()
        mine.import_study(part.root, "p")
        got = self.rows(mine, "p/")
        for row in (*got["data"], *want["data"]):
            row.pop("path")  # an import points to the files of the other study
        self.assertEqual({r["source"] for r in got["tagged"]}, {"p"})  # and knows who tagged something
        for row in (*got["tagged"], *want["tagged"]):
            row.pop("source")
        self.assertEqual(got, want)
        again = self.take(study=mine, to="again")
        self.assertEqual(self.rows(again), {**self.rows(mine), "data": [
            {**r, "path": again.data(r["name"])["path"] if r["path"] else None} for r in self.rows(mine)["data"]]})
        self.assertEqual({n: row["was"]["is"][0] for n, row in again.records.imported().items()},
                         {n: row["was"]["is"][0] for n, row in mine.records.imported().items()})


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
        with self.assertRaisesRegex(Error, "does not fit .p/solve4"):
            self.mine.import_study(part.root, "p")
        self.assertEqual(self.mine.listing(), before)
        for name in ("solution4", "timing4"):
            if f"p/{name}" in self.mine.names():
                self.mine.remove(f"p/{name}", cascade=True)
        self.mine.import_study(part.root, "p")
        self.mine.run()
        self.assertEqual(self.mine.read("p/solution8"), b"A")

    # What was done here

    def test_a_damaged_copy_there_takes_nothing_away_here(self):
        self.mine.value("precious", "wrong bytes")
        path = self.study.blobs.path(self.study.show("solution8")["digest"])
        path.chmod(0o644)
        path.write_text("wrong bytes")
        with self.assertRaisesRegex(Error, "damaged"):
            self.mine.import_study(self.root, "p")
        self.assertEqual(self.mine.read("precious"), b"wrong bytes")
        self.study.value("same", "wrong bytes")
        part = self.take("solution8", "same")
        self.assertEqual(part.read("same"), b"wrong bytes")

    def test_an_operation_that_was_made_again_there(self):
        for script, state in (("echo {n:value} > {o}", "not run"), ("exit 3", "failed")):
            with self.subTest(state):
                s = self.study
                s.template("work", ["sh", "-c", "echo {n:value} > {o}"], outputs=["o"])
                s.use("work", inputs={"n": 1}, outputs={"o": "made"}, name="work1")
                s.run("made")
                self.bring("made")
                s.remove("made", cascade=True)
                s.template("work", ["sh", "-c", script + " # {n:value} {o}"], outputs=["o"])
                s.use("work", inputs={"n": "work1.n"}, outputs={"o": "made"}, name="work1")
                if state == "failed":
                    s.run("made")
                self.bring("made")
                self.assertEqual(self.mine.show("p/made")["state"], state)
                s.remove("made", cascade=True)
                s.remove("work1.n")

    def test_a_failure_shows_beside_a_run_here_that_no_longer_fits(self):
        s = self.study
        s.template("work", ["sh", "-c", "test $(cat {n:path}) != 2 && cp {n:path} {o}"], outputs=["o"])
        s.value("n", 1)
        s.use("work", inputs={"n": "n"}, outputs={"o": "made"}, name="work1")
        self.bring("made")
        self.mine.run("p/made")
        report = self.mine.import_study(self.away / "v1", "p")
        self.assertEqual(report["kept_from_here"], ["p/made"])
        self.assertEqual(self.mine.show("p/made")["state"], "current")
        s.value("n", 2)
        s.run("made")
        report = self.mine.import_study(self.take("made", to="failed").root, "p")
        self.assertEqual((self.state("made"), self.mine.show("p/made")["state"]), ("failed", "out of date"))
        self.assertEqual(report["kept_from_here"], ["p/made"])  # there is nothing to put in its place
        self.assertIn("last_failure", self.mine.show("p/made"))
        # Cleared there, so cleared here.
        s.value("n", 3)
        s.run("made")
        self.bring("made")
        self.assertEqual(self.mine.batches.state.failures(), {})
        self.mine.clean()
        self.assertEqual(self.mine.verify()["missing_logs"], [])

    def test_a_judgment_here_survives_after_this_study_was_taken_out_itself(self):
        self.study.claim("open", "Nobody looked yet")
        self.bring("solution8", "open")
        self.mine.judge("p/open", evidence="p/timing8", who="Bob", reasoning="I looked")
        part = self.take(study=self.mine, to="mine-part")
        report = part.import_study(self.away / "v1", "p")
        self.assertEqual((report["kept_from_here"], report["released"]), (["p/open"], {}))
        self.assertEqual(part.show("judge:p/open")["who"], "Bob")
        self.assertEqual(part.show("p/open")["state"], "current")

    def test_two_judgments_of_one_claim_are_refused(self):
        self.study.claim("open", "Nobody looked yet")
        self.bring("open")
        self.mine.judge("p/open", evidence=self.mine.value("seen", 1), who="Bob", reasoning="I looked")
        self.study.judge("open", evidence="solution8", who="Ada", reasoning="Me too")
        part = self.take("open", to="both")
        before = self.rows()
        with self.assertRaisesRegex(Error, "p/open.*also here.*praxic remove judge:p/open"):
            self.mine.import_study(part.root, "p")
        self.assertEqual(self.rows(), before)
        self.mine.remove("judge:p/open")
        self.mine.remove("p/open.reasoning")
        self.mine.import_study(part.root, "p")
        self.assertEqual(self.mine.show("judge:p/open")["who"], "Ada")

    def rows(self):
        db = self.mine.records.db
        return [tuple(r) for t in ("data", "operation", "rule", "imported") for r in db.execute(f"SELECT * FROM {t}")]

    def test_confirming_here_and_there(self):
        self.bring("good")
        self.mine.confirm("p/good", who="Bob")
        report = self.mine.import_study(self.away / "v1", "p")
        self.assertEqual((report["kept_from_here"], self.mine.show("judge:p/good")["who"]), (["p/good"], "Bob"))
        self.study.confirm("good", who="Eve")
        part = self.take("good", to="both")
        with self.assertRaisesRegex(Error, "changed there and also here"):
            self.mine.import_study(part.root, "p")

    def test_an_operation_here_that_took_over_an_imported_name(self):
        self.upper()
        self.study.run()
        self.bring("plot")
        self.mine.remove("p/plot", cascade=True)
        self.mine.template("mine", "cp {x:path} {y}", outputs=["y"])
        self.mine.use("mine", inputs={"x": "p/solution8"}, outputs={"y": "p/plot"}, name="mine")
        self.mine.run()
        with self.assertRaisesRegex(Error, "p/plot"):
            self.mine.import_study(self.away / "v1", "p")
        self.assertEqual(self.mine.producer("p/plot")["name"], "mine")

    def test_values_changed_on_one_side_or_both(self):
        self.study.value("x", 1)
        self.bring("x")
        self.mine.value("p/x", 2)
        report = self.mine.import_study(self.away / "v1", "p")
        self.assertEqual((self.mine.read("p/x"), report["kept_from_here"]), (b"2", ["p/x"]))
        self.study.value("x", 3)
        part = self.take("x", to="both")
        with self.assertRaisesRegex(Error, "p/x"):
            self.mine.import_study(part.root, "p")
        self.mine.value("p/x", 1)
        self.mine.import_study(part.root, "p")
        self.assertEqual(self.mine.read("p/x"), b"3")

    def test_withdrawals_come_and_go_but_yours_stay(self):
        self.bring("good")
        self.study.withdraw("matrix", "Wrong sample")
        self.bring("good")
        self.study.restore("matrix")
        self.bring("good")
        self.mine.withdraw("p/matrix", "I doubt it")
        self.mine.import_study(self.take("good", to="last").root, "p")
        self.assertEqual(self.mine.show("p/matrix")["state"], "withdrawn")

    def test_released_results_are_reported(self):
        self.bring("good")
        self.study.remove("judge:good")
        self.assertEqual(self.bring("good")["released"], {"p/good": "judge:p/good"})

    def test_a_study_that_imported_before_this_was_recorded(self):
        first = self.take(to="first")
        self.mine.import_study(first.root, "p")
        self.mine.withdraw("p/matrix", "I doubt it")
        downgrade(self.mine, 11)
        self.study.value("solve8.threads", 9)
        new = self.take(to="new")
        with self.assertRaisesRegex(Error, "'p/solve8.threads'.*first import that version again"):
            self.mine.import_study(new.root, "p")
        self.mine.import_study(first.root, "p")  # equal, so from now on it is known where this came from
        self.mine.import_study(new.root, "p")
        self.assertEqual(self.mine.read("p/solve8.threads"), b"9")
        self.assertEqual(self.mine.show("p/matrix")["state"], "withdrawn")

    # Runs

    def test_a_log_that_comes_later(self):
        history = self.root / ".praxic/history"
        history.rename(self.away / "history")
        self.bring("solution8")
        self.assertIn("p/solution8", self.mine.verify()["missing_logs"])
        (self.away / "history").rename(history)
        self.bring("solution8")
        self.assertEqual(self.mine.verify()["missing_logs"], [])

    def test_earlier_runs_come_along_and_the_same_repeat_is_reused(self):
        s = self.study
        s.template("roll", ["sh", "-c", "cat {n:path} > {o}; date +%N >> {o}; echo side > {side}"], outputs=["o", "side"])
        s.value("n", 1)
        s.use("roll", inputs={"n": "n"}, outputs={"o": "roll", "side": "side"}, name="roll1")
        s.run("roll")
        s.run("roll", fresh=True)
        last = s.read("roll")
        s.value("n", 2)
        s.run("roll")
        s.value("n", 1)
        part = self.take("roll")
        self.assertEqual((part.run("side")["ran"], part.run()["ran"], part.read("roll")), ([], [], last))
        self.mine.import_study(self.take("roll", to="unused").root, "p")
        self.assertEqual((self.mine.run("p/roll")["ran"], self.mine.read("p/roll")), ([], last))


class BothSides(PartCase):
    """Changes there and here that meet in an import."""

    def setUp(self):
        super().setUp()
        s = self.study
        self.write("prog", "1")
        s.file("prog")
        s.template("copy", ["sh", "-c", "cat {a:path} > {o}; echo {n:value} > {side}"], outputs=["o", "side"])
        s.use("copy", inputs={"a": "prog", "n": 1}, outputs={"o": "x", "side": "x-side"}, name="A")
        s.claim("faster", "A is faster")
        self.mine = self.fresh()
        self.turn = 0

    def bring(self, *names):
        self.turn += 1
        part = self.take(*names, to=f"v{self.turn}")
        return self.mine.import_study(part.root, "b")

    def everything(self):
        db = self.mine.records.db
        rows = [tuple(r) for t in ("data", "operation", "rule", "failure", "imported") for r in db.execute(f"SELECT * FROM {t}")]
        return rows, {str(p) for d in ("blobs", "logs") for p in (self.mine.home / d).glob("*")}

    def refused(self, pattern, *names):
        before = self.everything()
        with self.assertRaisesRegex(Error, pattern) as caught:
            self.bring(*names)
        self.assertIn("Nothing was imported", str(caught.exception))
        self.assertEqual(self.everything(), before)

    def ignored(self):
        self.study.ignore("n", because="faster", given={}, operation="A", outputs=["o"])

    # Withdrawals

    def test_a_withdrawal_here_outlives_one_there(self):
        for reasons in (("Doubt there", "Doubt here"), ("Same", "Same")):
            for first in ("here", "there"):
                with self.subTest(reasons=reasons, first=first):
                    mine = self.mine = self.fresh(f"{first}-{reasons[0]}")
                    self.bring("faster")
                    if first == "here":
                        mine.withdraw("b/faster", reasons[1])
                    self.study.withdraw("faster", reasons[0])
                    self.bring("faster")
                    if first == "there":
                        mine.withdraw("b/faster", reasons[1])
                    self.bring("faster")
                    self.study.restore("faster")
                    twin = self.take(study=mine, to=f"twin-{first}-{reasons[0]}")
                    self.bring("faster")
                    twin.import_study(self.away / f"v{self.turn}", "b")
                    for study in (mine, twin):
                        self.assertEqual(study.data("b/faster")["withdrawn"], reasons[1])

    # Judgments

    def test_a_judgment_is_not_carried_to_another_statement(self):
        self.study.value("seen", 1)
        self.bring("faster", "seen")
        self.mine.judge("b/faster", evidence="b/seen", who="Bob", reasoning="I looked")
        self.study.claim("faster", "B is faster")
        self.refused("b/faster.*changed there and also here", "faster")
        self.mine.remove("judge:b/faster")
        self.bring("faster")
        self.assertEqual((self.mine.read("b/faster"), self.mine.show("b/faster")["state"]), (b"B is faster", "assumed"))

    def test_a_statement_changed_here_does_not_get_a_judgment_from_there(self):
        self.study.value("seen", 1)
        self.bring("faster")
        self.mine.claim("b/faster", "C is faster")
        self.study.judge("faster", evidence="seen", who="Ada", reasoning="I looked")
        self.refused("b/faster", "faster")

    def test_a_rule_is_not_carried_to_another_statement(self):
        self.bring("faster", "x")
        s = self.mine
        s.template("mine", "cp {x:path} {o}", outputs=["o"])
        s.use("mine", inputs={"x": "b/prog"}, outputs={"o": "z"}, name="mine")
        s.ignore("x", because="b/faster", given={}, operation="mine")
        self.study.claim("faster", "B is faster")
        self.refused("b/faster.*'mine' relies on it here", "faster")
        s.inherit("x", operation="mine")
        self.bring("faster")
        s.claim("b/faster", "C is faster")
        self.ignored()
        self.refused("b/faster.*says something else here, but 'b/A' there relies on it", "x")

    def test_what_was_removed_here_comes_back_and_is_named(self):
        self.study.value("seen", 1)
        self.study.judge("faster", evidence="seen", who="Ada", reasoning="I looked")
        self.bring("faster")
        self.assertEqual(self.bring("faster")["came_back"], [])
        self.mine.remove("judge:b/faster")
        self.assertEqual(self.bring("faster")["came_back"], ["judge:b/faster"])
        self.assertEqual(self.mine.show("b/faster")["state"], "current")
        self.mine.remove("b/seen", cascade=True)
        self.assertEqual(self.bring("faster")["came_back"], ["b/seen", "judge:b/faster"])

    # Rules

    def test_a_rule_here_on_an_operation_that_was_replaced_there(self):
        self.ignored()
        self.study.run()
        self.bring("x")
        self.mine.depend("n", operation="b/A", outputs=["o"])
        self.study.remove("A", cascade=True)
        self.study.use("copy", inputs={"a": "prog", "n": 2}, outputs={"o": "x", "side": "x-side"}, name="B")
        self.study.ignore("n", because="faster", given={}, operation="B", outputs=["o"])
        self.refused("b/A", "x")

    def test_a_rule_that_changed_there_on_an_operation_changed_here(self):
        self.ignored()
        self.study.run()
        self.bring("x")
        self.mine.use("b/copy", inputs={"a": "b/prog", "n": "b/prog"}, outputs={"o": "b/x", "side": "b/x-side"}, name="b/A")
        self.study.depend("n", operation="A", outputs=["o"])
        self.refused("b/A.*changed there and also here", "x")
        self.mine.remove("b/x", cascade=True)
        self.bring("x")
        self.assertTrue(self.mine.map("b/x")["map"]["o"]["n"]["depends"])

    def test_an_operation_that_lost_an_output_can_come_back(self):
        self.ignored()
        self.study.run()
        self.bring("x")
        self.study.template("other", "cp {a:path} {o}", outputs=["o"])
        self.study.remove("A", cascade=True)
        self.study.use("other", inputs={"a": "prog"}, outputs={"o": "x"}, name="C")
        self.assertEqual(self.bring("x")["released"], {"b/x": "b/A"})
        self.assertEqual(self.mine.producer("b/x-side")["name"], "b/A")
        self.study.remove("C", cascade=True)
        self.study.use("copy", inputs={"a": "prog", "n": "A.n"}, outputs={"o": "x", "side": "x-side"}, name="A")
        self.study.claim("other", "Another reason")
        self.study.ignore("n", because="other", given={}, operation="A", outputs=["o"])
        self.assertEqual(self.bring("x")["kept_from_here"], [])
        self.assertEqual(self.mine.producer("b/x")["name"], "b/A")

    # Names

    def rename(self):
        self.study.remove("A", cascade=True)
        self.study.use("copy", inputs={"a": "prog", "n": "A.n"}, outputs={"o": "y", "side": "x-side"}, name="A")

    def test_a_result_that_got_another_name_there(self):
        self.bring("x")
        self.mine.run()
        self.rename()
        self.assertEqual(self.bring("y")["released"], {"b/x": "b/A"})
        self.assertNotIn("b/x", self.mine.names())
        self.assertEqual(self.mine.run("b/y")["ran"], [])
        self.assertEqual((self.mine.read("b/y"), self.mine.show("b/x-side")["state"]), (b"1", "current"))

    def test_the_old_name_is_still_needed_here(self):
        self.bring("x")
        self.mine.template("mine", "cp {x:path} {o}", outputs=["o"])
        self.mine.use("mine", inputs={"x": "b/x"}, outputs={"o": "z"}, name="mine")
        self.rename()
        self.refused("'b/x' .*'mine'", "y")
        self.mine.remove("mine", cascade=True)
        self.mine.withdraw("b/x", "Looks wrong")
        self.refused("'b/x' .*withdr", "y")

    def test_a_name_that_became_something_else(self):
        s = self.study
        s.value("a/x", 1)
        makers = {
            "file": lambda: s.file("a/x", "prog"), "claim": lambda: s.claim("a/x", "Yes"),
            "operation": lambda: s.use("copy", inputs={"a": "prog", "n": "A.n"}, outputs={"o": "a/x1"}, name="a/x"),
            "result": lambda: s.use("copy", inputs={"a": "prog", "n": "A.n"}, outputs={"o": "a/x"}, name="by"),
        }
        s.remove("a/x")
        for old in makers:
            for new in makers:
                if old == new:
                    continue
                with self.subTest(old=old, new=new):
                    mine = self.mine = self.fresh(f"{old}-{new}")
                    makers[old]()
                    self.bring("a/x")
                    s.remove("by" if old == "result" else "a/x", cascade=True)
                    makers[new]()
                    self.bring("a/x")
                    target = "b/a/x1" if new == "operation" else "b/a/x"
                    self.assertIn(target, mine.names())
                    mine.run()
                    s.remove("by" if new == "result" else "a/x", cascade=True)
                    makers[old]()
                    mine.template("mine", "cp {x:path} {o}", outputs=["o"])
                    mine.use("mine", inputs={"x": target}, outputs={"o": "z"}, name="mine")
                    if {old, new} == {"file", "result"}:
                        self.bring("a/x")  # my operation goes on with what the name stands for now
                    else:
                        self.refused("'mine'", "a/x")
                    s.remove("by" if old == "result" else "a/x", cascade=True)

    def test_a_name_that_now_comes_from_an_operation_changed_here(self):
        self.bring("x")
        self.study.remove("A", cascade=True)
        self.study.file("x", "prog")
        self.mine.use("b/copy", inputs={"a": "b/prog", "n": 7}, outputs={"o": "own", "side": "own-side"}, name="b/A")
        self.bring("x")
        self.study.remove("x")
        self.study.remove("A.n")
        self.study.use("copy", inputs={"a": "prog", "n": 1}, outputs={"o": "x", "side": "x-side"}, name="A")
        self.refused("'b/A' changed here, but 'b/x' comes from it there now", "x")

    # What stays here must still have all it names

    def test_an_operation_and_a_judgment_changed_here_that_use_a_renamed_result(self):
        self.study.use("copy", inputs={"a": "prog", "n": 2}, outputs={"o": "z", "side": "z-side"}, name="B")
        self.study.run()
        self.study.judge("faster", evidence="z", who="Ada", reasoning="I looked")
        self.bring("x", "z", "faster")
        self.mine.use("b/copy", inputs={"a": "b/x", "n": "b/B.n"}, outputs={"o": "b/z", "side": "b/z-side"}, name="b/B")
        self.rename()
        self.refused("'b/x' .*'b/B' still uses it", "y", "z", "faster")
        self.mine.remove("b/B", cascade=True)
        self.mine.judge("b/faster", evidence="b/x", who="Bob", reasoning="Better evidence")
        self.refused("'b/x' .*'judge:b/faster' still uses it", "y", "z", "faster")
        self.mine.remove("judge:b/faster")
        self.mine.remove("b/faster.reasoning")
        self.bring("y", "z", "faster")
        self.mine.run()
        self.assertEqual(self.mine.check()["problems"], {})

    def test_whatever_would_be_left_without_what_it_names_is_refused(self):
        self.bring("x")
        self.mine.template("mine", "cp {x:path} {o}", outputs=["o"])
        self.mine.use("mine", inputs={"x": "b/x"}, outputs={"o": "z"}, name="mine")
        self.rename()
        with mock.patch("praxic.parts._Copy._drop", lambda copy, name, maker: copy.here.records.drop_data(name)):
            self.refused("'mine' needs 'b/x'.*Remove 'mine'", "y")

    def test_a_rule_there_is_not_carried_to_another_statement_by_a_part_without_its_operation(self):
        self.ignored()
        self.study.run()
        self.bring("x")
        self.study.claim("faster", "B is faster")
        self.study.value("A.n", 5)
        self.refused("b/faster.*'b/A' relies on it here.*part that has 'b/A' too", "faster", "A.n")
        self.bring("x")

    def judged_with_a_rule(self):
        self.study.value("seen", 1)
        self.study.claim("good", "All good")
        self.study.judge("good", evidence="seen", who="Ada", reasoning="I looked")
        self.study.ignore("seen", because="faster", given={}, operation="judge:good")

    def test_a_rule_on_a_judgment_there_does_not_rely_on_a_claim_changed_here(self):
        self.bring("faster")
        self.mine.claim("b/faster", "C is faster")
        self.judged_with_a_rule()
        self.refused("b/faster.*says something else here, but 'judge:b/good' there relies on it", "good")
        self.mine.remove("b/faster")
        self.bring("good")
        self.assertEqual(self.mine.show("b/good")["state"], "current")

    def test_a_rule_on_a_judgment_that_comes_with_its_changed_claim(self):
        self.judged_with_a_rule()
        self.bring("good")
        self.study.claim("faster", "B is faster")
        self.refused("b/faster.*'judge:b/good' relies on it here.*part that has 'judge:b/good' too", "faster")
        self.assertEqual(self.bring("good")["kept_from_here"], [])
        self.assertEqual(self.mine.read("b/faster"), b"B is faster")

    # Nothing goes silently

    def test_every_withdrawal_that_ends_is_named(self):
        old = self.take("faster", to="old")
        self.study.withdraw("faster", "Doubt")
        self.bring("faster")
        later = self.take(study=old, to="later")
        report = self.mine.import_study(later.root, "b")
        self.assertNotIn("older", report)
        self.assertEqual(report["no_longer_withdrawn"], ["b/faster"])
        self.bring("faster")
        self.study.remove("faster")
        self.study.value("faster", 1)
        self.assertEqual(self.bring("faster")["no_longer_withdrawn"], ["b/faster"])
        self.assertEqual(self.bring("faster")["no_longer_withdrawn"], [])

    def test_the_time_of_a_part_does_not_depend_on_the_time_zone(self):
        self.addCleanup(time.tzset)
        for zone in ("Asia/Tokyo", "America/Los_Angeles"):
            with mock.patch.dict(os.environ, {"TZ": zone}):
                time.tzset()
                self.assertNotIn("older", self.bring("faster"))

    def test_an_import_inside_an_edit_is_refused(self):
        self.study.value("v", 1)
        part = self.take("v")
        before = self.everything()
        with self.assertRaisesRegex(Error, "outside study.edit"), self.mine.edit():
            self.mine.import_study(part.root, "b")
        self.assertEqual(self.everything(), before)

    def test_names_in_an_older_study_without_a_record_of_an_import_are_yours(self):
        for name in ("i", "j"):
            self.study.value(name, 1)
            self.mine.value(f"b/{name}", 2)
        downgrade(self.mine, 11)
        with self.assertRaisesRegex(Error, "'b/i' was made here.*'b/j'.*no record of an import under b/"):
            self.bring("i", "j")
        self.assertEqual((self.mine.read("b/i"), self.mine.read("b/j")), (b"2", b"2"))
        self.assertEqual(self.mine.records.version, 11)

    def test_a_note_here_stays_when_the_name_becomes_something_else(self):
        self.bring("faster")
        self.mine.claim("b/faster", "A is faster", about="mine")
        self.study.remove("faster")
        self.study.value("faster", 1, about="theirs")
        self.assertEqual(self.bring("faster")["kept_from_here"], ["b/faster"])
        self.assertEqual((self.mine.data("b/faster")["about"], self.mine.read("b/faster")), ("mine", b"1"))

    def test_a_failure_goes_with_its_operation(self):
        self.study.template("bad", ["sh", "-c", "false {a:path} {o}"], outputs=["o"])
        self.study.use("bad", inputs={"a": "prog"}, outputs={"o": "no"}, name="C")
        self.study.run("no")
        self.bring("no")
        self.assertIn("b/C", self.mine.batches.state.failures())
        self.study.remove("no", cascade=True)
        self.study.value("C", 1)
        self.bring("C")
        self.assertEqual(self.mine.batches.state.failures(), {})

    def test_the_order_of_equal_rules_is_compared(self):
        self.study.claim("cheaper", "A is cheaper")
        for because in ("faster", "cheaper"):
            self.study.ignore("n", because=because, given={}, operation="A", outputs=["o"])
        def order(study, name):
            return [r["claim"].removeprefix("b/") for r in study.records.rules_of(name)]

        self.assertEqual(order(self.study, "A"), ["faster", "cheaper"])
        self.bring("x")
        self.study.depend("n", operation="A", outputs=["o"])
        for because in ("cheaper", "faster"):
            self.study.ignore("n", because=because, given={}, operation="A", outputs=["o"])
        self.bring("x")
        self.assertEqual(order(self.mine, "b/A"), ["cheaper", "faster"])

    # Earlier runs

    def test_an_earlier_run_that_only_one_result_would_reuse(self):
        self.write("prog", "one")
        self.ignored()
        self.study.run()
        self.write("prog", "two")
        self.study.run()
        self.write("prog", "one")
        self.study.value("A.n", 2)
        self.assertEqual(self.study.plan("x", "x-side")["reused"], [])
        self.assertEqual(self.study.plan("x")["reused"], ["x"])
        part = self.take("x-side")
        self.mine.import_study(part.root, "b")
        for study, name in ((self.study, "x"), (part, "x"), (self.mine, "b/x")):
            path = study.blobs.path(praxic.store.digest("one"))
            path.chmod(0o644)
            path.write_text("damaged")
            self.assertEqual([d["data"] for d in study.verify()["damaged"]], [name])
        damaged = self.take("x-side", to="damaged")
        self.assertEqual(list(damaged.verify()["part"]["damaged"].values()), ["x"])

    # Smaller things

    def test_a_refused_import_does_not_store_anything(self):
        self.write("prog", "something else")
        self.study.run()
        self.bring("x")
        self.write("prog", "1")
        self.mine.drop("b/x-side")
        self.study.value("new", "never seen")
        self.study.value("clash", 1)
        self.mine.value("b/clash", 2)
        self.refused("b/clash.*made here", "x", "new", "clash")

    def test_notes_changed_on_both_sides(self):
        self.bring("faster")
        self.study.claim("faster", "A is faster", about="theirs")
        self.mine.claim("b/faster", "A is faster", about="mine")
        self.assertEqual(self.bring("faster")["kept_from_here"], ["b/faster"])
        self.assertEqual(self.mine.data("b/faster")["about"], "mine")

    def test_a_file_changed_here_and_another_place_there(self):
        outside = self.away / "data.txt"
        outside.write_text("theirs")
        self.study.file("out", outside)
        self.bring("out", "prog")
        own = self.away / "mine.txt"
        own.write_text("mine")
        for name in ("b/out", "b/prog"):
            self.mine.file(name, own)
        self.assertEqual(self.bring("out", "prog")["kept_from_here"], ["b/out", "b/prog"])
        outside.write_text("theirs again")
        self.refused("b/out", "out")

    def test_the_text_of_the_report(self):
        self.study.value("v", 1)
        self.bring("x", "v")
        self.mine.value("b/v", 2)
        self.mine.remove("b/x", cascade=True)
        part = self.take("x", "v", to="again")
        with mock.patch("builtins.print") as out:
            self.assertEqual(main(["--root", str(self.mine.root), "import", str(part.root), "b"]), 0)
        self.assertRegex(out.call_args.args[0], "(?s)yours stays: b/v.*there again now.*b/x")

    def test_an_older_part_is_named_and_names_outside_a_part_are_not_called_gone(self):
        self.bring("x", "faster")
        with mock.patch("praxic.parts.time.strftime", return_value="2999-01-01 00:00:00"):
            self.assertNotIn("older", self.bring("faster"))
        report = self.bring("faster")
        self.assertEqual(report["older"]["last"], "2999-01-01 00:00:00")
        self.assertEqual(report["no_longer_there"], [])
        self.assertIn("b/x", report["not_in_this_part"])
        self.study.remove("faster")
        report = self.mine.import_study(self.root, "b")
        self.assertEqual((report["no_longer_there"], report["not_in_this_part"]), (["b/faster"], []))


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

    def test_an_export_that_no_longer_fits_the_proof(self):
        s = self.study
        self.prove("proof")
        self.assertEqual(s.verify()["unchecked_proofs"], {})
        s.lean_export("proof", {"x": "x", "y": "y", "small": "small", "z": "z"})  # more does no harm
        self.assertEqual(self.take("small", to="more").verify()["unchecked_proofs"], {})
        s.lean_export("proof", {"other": "x", "y": "y", "small": "small"})
        why = self.take("small", to="renamed").verify()["unchecked_proofs"]
        self.assertRegex(why["small"], "no longer exports x")
        s.lean_export("proof", {"x": "x", "y": "y", "small": "small", "z": "z"})
        s.remove("z")
        report = self.take("small", to="gone").verify()
        self.assertIn("'z'", report["unchecked_proofs"]["small"])
        self.assertIn("Proofs that cannot be checked again here", str(report["lacks"]))

    def test_a_damaged_export(self):
        self.prove("proof")
        path = self.root / "proof/Praxic.lean"
        path.write_text(path.read_text().replace("{", "", 1))
        self.assertIn("damaged", self.study.verify()["unchecked_proofs"]["small"])
        self.assertIn("damaged", self.take("small").verify()["unchecked_proofs"]["small"])
        with self.assertRaisesRegex(Error, "damaged"):
            self.study.lean_check("proof")

    def test_a_module_that_only_the_export_imports(self):
        self.prove("proof")
        self.write("proof/Deep.lean", "def two : Rat := 2\n")
        self.write("proof/MyDefs.lean", "import Deep\n")
        self.study.claim("small", "x is small", lean="x < two")
        self.study.lean_export("proof", {"x": "x", "y": "y", "small": "small"}, imports=["MyDefs"])
        part = self.take("small")
        self.assertTrue((part.root / "proof/MyDefs.lean").is_file() and (part.root / "proof/Deep.lean").is_file())
        deep = part.root / "proof/Deep.lean"
        deep.rename(part.root / "Deep")
        self.assertIn("Deep", part.verify()["unchecked_proofs"]["small"])
        (part.root / "Deep").rename(deep)
        self.assertEqual(part.verify()["unchecked_proofs"], {})
        (part.root / "proof/Main.lean").write_text((part.root / "proof/Main.lean").read_text().replace(
            "unfold small", "unfold small two"))
        part.lean_check("proof")
        self.assertEqual(part.show("small")["state"], "current")

    def test_a_proof_stays_the_same_in_every_part_and_can_be_taken_back(self):
        self.prove("proof")
        mine = self.fresh()
        for turn in range(3):
            report = mine.import_study(self.take("small", to=f"v{turn}").root, "p")
            self.assertEqual((report["kept_from_here"], report["released"], report["came_back"]), ([], {}, []))
        runs = "SELECT COUNT(*) FROM operation WHERE does = 'lean' AND happened IS NOT NULL"
        self.assertEqual(mine.records.db.execute(runs).fetchone()[0], 1)
        self.study.remove("lean:t")
        report = mine.import_study(self.take("small", to="without").root, "p")
        self.assertEqual((report["released"], mine.show("p/small")["state"]), ({"p/small": "p/lean:t"}, "assumed"))

    def test_a_rule_on_a_proof_and_a_changed_claim(self):
        self.prove("proof")
        self.study.claim("stable", "x never changes")
        self.study.ignore("x", because="stable", given={}, operation="lean:t")
        mine, first = self.fresh(), self.take("small", to="first")
        mine.import_study(self.take("stable", to="claim").root, "p")
        mine.claim("p/stable", "Something else")
        with self.assertRaisesRegex(Error, "p/stable.*says something else here, but 'p/lean:t' there relies on it"):
            mine.import_study(first.root, "p")
        mine.remove("p/stable")
        mine.import_study(first.root, "p")
        self.study.claim("stable", "x changes")
        with self.assertRaisesRegex(Error, "p/stable.*'p/lean:t' relies on it here.*part that has 'p/lean:t' too"):
            mine.import_study(self.take("stable", to="changed").root, "p")
        mine.import_study(self.take("small", to="both").root, "p")
        self.assertEqual(mine.read("p/stable"), b"x changes")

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
        last = self.fresh("last")
        last.import_study(mine.root, "on")
        self.assertIn(str(self.root), last.verify()["unchecked_proofs"]["on/up/small"])


class RandomHistories(PartCase):
    """After any history, a part agrees with the study, and so does an import that is brought up to date."""

    def upstream(self, seed):
        case = self.case = Histories()
        case.root, case.study = self.root, self.study
        case.start(seed)
        s = self.study
        s.file("flag", self.write("flag", "0"))
        s.template("fragile", ["sh", "-c", "echo tried >&2; test $(cat {x:path}) = 0 && cp {x:path} {y}"], outputs=["y"])
        s.use("fragile", inputs={"x": "flag"}, outputs={"y": "bad"}, name="may-fail")
        s.template("join", ["sh", "-c", "cat {x:path} {y:path} > {z}"], outputs=["z"])
        s.use("join", inputs={"x": "bad", "y": "o0.p"}, outputs={"z": "after"}, name="join")

    def recreate(self):
        """Remove an operation with all that needs it, and declare the same again."""
        case, s = self.case, self.study
        s.remove(f"o{case.random.randrange(6)}.p", cascade=True)
        for name, (template, a, b, n) in sorted(case.steps.items()):
            if name not in s.records.ops:
                s.use(template, name=name, inputs={"a": a, "b": b, "n": n}, outputs={p: f"{name}.{p}" for p in "pq"})
        if "join" not in s.records.ops:
            s.use("join", inputs={"x": "bad", "y": "o0.p"}, outputs={"z": "after"}, name="join")

    def switch(self):
        self.write("flag", self.case.random.choice("01"))

    def change(self):
        case = self.case
        step = case.random.choice([
            case.edit_file, case.edit_template, case.wire, case.switch_claim, case.delete, case.clean, self.study.run,
            self.study.run, lambda: self.study.run(case.random.choice(case.results())), self.recreate, self.switch])
        case.history.append(getattr(step, "__name__", "?"))
        step()

    def targets(self):
        return self.case.random.sample([*self.case.results(), "bad", "after"], 2)

    def agrees(self, mine, part):
        for name in part.names():
            self.assertEqual(mine.show(f"p/{name}")["state"], self.state(name), (name, self.case.history))
            self.assertEqual("last_failure" in mine.show(f"p/{name}"), "last_failure" in self.study.show(name),
                             (name, self.case.history))

    def test_nobody_works_here(self):
        for seed in range(6):
            with self.subTest(seed):
                self.setUp()
                self.upstream(seed)
                mine = self.fresh()
                for turn in range(5):
                    for _ in range(4):
                        self.change()
                    names = self.targets()
                    part = self.take(*names, to=f"part{turn}")
                    self.same(part)
                    for key in ("run", "reused"):
                        self.assertEqual(part.plan(*names)[key], self.study.plan(*names)[key], self.case.history)
                    report = mine.import_study(part.root, "p")
                    self.assertEqual((report["kept_from_here"], report["replaced_results"]), ([], []))
                    self.agrees(mine, part)

    def test_somebody_works_here_and_takes_a_part_of_that(self):
        for seed in range(6):
            with self.subTest(seed):
                self.setUp()
                self.upstream(seed)
                case, mine = self.case, self.fresh()
                first = self.take(to="all")
                mine.import_study(first.root, "p")
                mine.value("seen", "with my own eyes")
                mine.judge("p/claimT", evidence="seen", who="Bob", reasoning="I tried it")
                for turn in range(4):
                    for _ in range(3):
                        self.change()
                    mine.run(f"p/{case.random.choice(case.results())}")
                    # Whoever continues a part of this study gets the same from the next import.
                    copy = mine.extract(self.away / f"mine{turn}")["folder"]
                    new = self.take(to=f"part{turn}")
                    before = mine.records.run(mine.data("p/claimT")["run"])["outputs"]
                    reports = []
                    with praxic.open_study(copy) as twin:
                        for study in (mine, twin):
                            reports.append(study.import_study(new.root, "p"))
                        self.assertEqual(*reports)
                        self.same(twin, mine)
                    self.assertEqual(mine.producer("p/claimT")["name"], "judge:p/claimT")
                    self.assertEqual(mine.records.run(mine.data("p/claimT")["run"])["outputs"], before)
                    for name in case.results():
                        found = mine.show(f"p/{name}")
                        if self.state(name) == "current":
                            self.assertEqual(found["state"], "current", (name, case.history))
                        if found["state"] == "current" and found["bytes_available"]:
                            self.assertEqual(mine.read(f"p/{name}").decode(), case.value(name), (name, case.history))


class Tags(PartCase):
    """Tags in parts and imports. Ada tags in her study, and Bob imports it under ``b/``."""

    def setUp(self):
        super().setUp()
        s = self.study
        s.value("mesh", "coarse")
        s.template("copy", ["sh", "-c", "cat {a:path} > {o}"], outputs=["o"])
        s.use("copy", inputs={"a": "mesh"}, outputs={"o": "sol"}, name="solve")
        s.use("copy", inputs={"a": "sol"}, outputs={"o": "plot"}, name="draw")
        s.value("other", 1)
        s.run()
        s.tag("final", "plot", about="In the paper")
        s.tag("old", "sol", "other", hide=True, about="Do not use")
        self.mine = self.fresh()
        self.turn = 0

    def bring(self, *names):
        self.turn += 1
        return self.mine.import_study(self.take(*names, to=f"v{self.turn}").root, "b")

    def of(self, name, study=None):
        return (study or self.mine).records.tags_of(name)

    def test_a_part_has_the_tags_of_what_it_takes_and_names_hidden_data(self):
        part = self.take("plot")
        self.assertEqual({n: self.of(n, part) for n in part.names()}, {"plot": ["final"], "sol": ["old"], "mesh": []})
        self.assertEqual(part.tags(), {"final": {"items": 1, "hides": False, "about": "In the paper"},
                                       "old": {"items": 1, "hides": True, "about": "Do not use"}})
        self.assertEqual(self.report["hidden"]["included"], {"sol": {"tags": ["old"], "state": "current"}})
        self.assertNotIn("hidden", self.study.extract(self.away / "seen", "mesh"))
        self.assertEqual(self.take(to="all").names(), self.study.names())
        self.assertEqual(sorted(self.report["hidden"]["included"]), ["other", "sol"])
        with mock.patch("builtins.print") as out:
            main(["--root", str(self.root), "extract", str(self.away / "text"), "plot"])
        self.assertIn("Included although a tag hides it: sol (old; current)", out.call_args.args[0])

    def test_a_condition_chooses_what_to_take(self):
        report = self.study.extract(self.away / "a", select="final and current")
        self.assertEqual((report["results"], report["selected"], list(report["hidden"]["included"])), (["plot"], 1, ["sol"]))
        report = self.study.extract(self.away / "b", select="name:mesh or name:other")
        self.assertEqual((report["results"], report["hidden"]["left_out"]), (["mesh"], 1))
        report = self.study.extract(self.away / "c", select="old")
        self.assertEqual((report["results"], report["hidden"]["left_out"]), (["sol", "other"], 0))
        for options, why in ((dict(select="name:other"), "hidden by a tag .old"), (dict(select="failed"), "Nothing matches"),
                             (dict(names=["plot"], select="final"), "not both")):
            with self.assertRaisesRegex(Error, why):
                self.study.extract(self.away / "none", **options)
        self.assertFalse((self.away / "none").exists())
        with mock.patch("builtins.print"):
            self.assertEqual(main(["--root", str(self.root), "extract", str(self.away / "d"), "--select", "name:other",
                                   "--include-hidden"]), 0)

    def test_one_word_with_two_meanings(self):
        self.mine.value("mine", 1)
        self.mine.tag("final", "mine", about="Sent to Eve")
        self.mine.tag("b/old", "mine", about="From before", hide=False)
        report = self.bring()
        self.assertEqual((self.of("mine"), self.of("b/plot")), (["b/old", "final"], ["b/final"]))
        self.assertEqual({t: row["about"] for t, row in self.mine.tags().items()},
                         {"final": "Sent to Eve", "b/final": "In the paper", "b/old": "From before"})
        self.assertEqual(report["kept_tags"], ["b/old"])  # only a name under b/ can be taken, and then yours stays

    def test_a_tag_you_add_to_other_data_is_named_until_they_agree(self):
        self.bring()
        self.mine.tag("b/old", "b/mesh")
        self.assertEqual(self.bring()["kept_tags"], ["b/old"])
        self.assertEqual(self.of("b/mesh"), ["b/old"])
        self.study.tag("old", "mesh")
        self.assertEqual(self.bring()["kept_tags"], [])

    def test_a_tag_you_both_put_on_is_named_only_when_they_take_it_off(self):
        self.bring()
        self.mine.tag("b/old", "b/sol")
        self.assertEqual(self.bring()["kept_tags"], [])
        self.study.untag("old", "sol")
        self.assertEqual(self.bring()["kept_tags"], ["b/old"])
        self.assertEqual(self.of("b/sol"), ["b/old"])

    def test_only_local_assignments_count_outside_a_selected_part(self):
        sol = self.take("sol", to="sol")
        other = self.take("other", to="other")
        whole = self.take(to="whole")
        for part in (sol, other, sol, whole, sol):
            with self.subTest(part=part.root):
                self.assertEqual(self.mine.import_study(part.root, "b")["kept_tags"], [])
        self.assertEqual(self.of("b/other"), ["b/old"])
        self.mine.tag("b/old", "b/other")
        self.assertEqual(self.mine.import_study(sol.root, "b")["kept_tags"], ["b/old"])
        self.assertEqual(self.mine.import_study(whole.root, "b")["kept_tags"], [])

    def test_a_tag_on_data_outside_the_import_also_differs(self):
        self.bring()
        self.mine.value("mine", 1)
        self.mine.tag("b/final", "mine")
        self.assertEqual(self.bring()["kept_tags"], ["b/final"])

    def test_an_unused_tag_is_named_when_it_comes_back(self):
        self.study.tag("later", hide=True, about="Not ready")
        self.bring()
        self.mine.remove_tag("b/later")
        self.assertEqual(self.bring()["created_tags"], ["b/later"])
        self.assertEqual(self.mine.tags()["b/later"], {"items": 0, "hides": True, "about": "Not ready"})
        self.assertEqual(self.bring()["created_tags"], [])

    def test_what_was_changed_about_their_tags_stays(self):
        self.assertEqual(list(self.bring()["hidden"]["included"]), ["b/sol", "b/other"])
        self.mine.untag("b/final", "b/plot")
        self.mine.tag("b/old", hide=False)
        self.mine.tag("good", "b/plot")
        self.study.tag("final", "mesh")
        report = self.bring()
        self.assertEqual((self.of("b/plot"), self.of("b/mesh")), (["good"], ["b/final"]))
        self.assertEqual((report["kept_tags"], self.mine.tags()["b/old"]["hides"]), (["b/final", "b/old"], False))
        copy = self.take(study=self.mine, to="copy")
        copy.import_study(self.away / f"v{self.turn}", "b")
        self.assertEqual(self.of("b/plot", copy), ["good"])
        self.study.untag("final", "plot", "mesh")
        self.bring()
        self.assertEqual(self.of("b/mesh"), [])
        self.study.tag("final", "plot")  # she says it anew
        self.bring()
        self.assertEqual(self.of("b/plot"), ["b/final", "good"])
        self.mine.remove_tag("b/final")
        self.assertIn("b/final", self.bring()["kept_tags"])
        self.assertNotIn("b/final", self.mine.tags())

    def test_your_tags_stay_when_a_name_becomes_something_else_and_are_named_when_it_goes(self):
        self.bring()
        self.mine.tag("good", "b/plot", "b/other")
        self.study.remove("other")
        self.study.claim("other", "Now a claim")
        self.study.remove("plot", cascade=True)
        self.study.use("copy", inputs={"a": "sol"}, outputs={"o": "figure"}, name="draw")
        report = self.bring()
        self.assertEqual((self.of("b/other"), report["lost_tags"]), (["good"], {"b/plot": ["good"]}))

    def test_a_study_of_format_12_keeps_its_tags(self):
        downgrade(self.study, 12)
        with praxic.open_study(self.root, read_only=True) as reader:
            self.assertEqual((reader.records.version, sorted(reader.tags())), (12, ["final", "old"]))
        part = self.take("plot")
        self.assertEqual((self.study.records.version, part.records.version), (12, praxic.graph.records.VERSION))
        self.assertEqual(self.of("sol", part), ["old"])
        tags = self.study.tags()
        self.study.value("new", 1)
        self.assertEqual(self.study.records.version, praxic.graph.records.VERSION)
        with praxic.open_study(self.root) as again:
            self.assertEqual((again.tags(), again.records.imported()), (tags, {}))


class Interface(PartCase):
    def test_the_command_line_reports_as_json_and_the_part_is_an_ordinary_study(self):
        self.solver(threads=(4,))
        self.study.run()
        with mock.patch("builtins.print") as out:
            self.assertEqual(main(["--root", str(self.root), "--json", "extract", str(self.away / "p"), "solution4"]), 0)
        report = json.loads(out.call_args.args[0])
        self.assertEqual((report["folder"], report["results"], report["data_complete"]),
                         (str(self.away / "p"), ["solution4"], True))
        with praxic.open_study(self.away / "p") as part:
            self.assertEqual(part.records.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        for argv in (["check"], ["verify"], ["run"], ["view", str(self.away / "graph.html")]):
            with mock.patch("builtins.print"):
                self.assertEqual(main(["--root", str(self.away / "p"), *argv]), 0, argv)


if __name__ == "__main__":
    unittest.main()

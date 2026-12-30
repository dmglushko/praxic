"""Tags, the language for choosing data, and what a hidden tag leaves out."""

import json
import subprocess
import sys

import praxic
from praxic import Error, view
from praxic.graph.records import VERSION
from tests.helpers import downgrade
from tests.unit.test_access import AccessCase
from tests.workflow.helpers import SlurmCase


class Conditions(AccessCase):
    def setUp(self):
        super().setUp()
        self.solver()
        self.study.tag("final", "solve4")
        self.study.tag("pilot", "timing4", "timing8")

    def found(self, *select):
        return [row["name"] for row in self.report("list", "--select", *select)["data"]]

    def test_words_combine_with_or_without_quotes(self):
        self.assertEqual(self.found("final", "and", "not", "pilot"), ["solution4"])
        self.assertEqual(self.found("final and not pilot"), ["solution4"])
        self.assertEqual(self.found("not final and pilot"), ["timing8"])
        self.assertEqual(self.found("name:timing* AND NOT (pilot AND final)"), ["timing8"])
        self.assertEqual(self.found("final or pilot"), ["solution4", "timing4", "timing8"])
        self.assertEqual(self.found("template:solve and input:threads=8"), ["solution8", "timing8"])
        self.assertEqual(self.found("not-run and (final or input:threads=8)"),
                         ["solution4", "timing4", "solution8", "timing8"])

    def test_quotes_hold_spaces_brackets_and_escapes(self):
        s = self.study
        text = 'RTX "3050" (laptop) and\nmore'
        s.template("cp", "cp {device:path} {o}", outputs=["o"])
        s.use("cp", name="gpu(1)", inputs={"device": praxic.Text(text)})
        select = "input:device=" + json.dumps(text) + ' and name:"gpu(1)"'
        self.assertEqual([r["name"] for r in s.listing(select=select)["data"]], ["gpu(1).o"])

    def test_nothing_misspelled_or_ambiguous_selects_silently(self):
        for select, message in {
            "finall": "Did you mean 'final'",
            "not finall": "Did you mean 'final'",
            "Current": "Did you mean 'current'",
            "not run": "hyphens: not-run",
            "out of date": "hyphens: out-of-date",
            "solution4": "name:solution4",
            "name:solutoin4": "Did you mean 'solution4'",
            "name:solutoin*": "No data or operation",
            "template:slove": "Did you mean 'solve'",
            "input:thread=4": "Did you mean 'threads'",
            "input:threads": "PORT=TEXT",
            "tag:final": "written alone",
            "final and pilot or current": "Add parentheses",
            "final pilot": "'and' or 'or' before 'pilot'",
            "final and": "missing at the end",
            "and final": "missing before 'and'",
            "()": "missing before ')'",
            "(final": "not closed",
            "final)": "without '('",
            'name:"x': "quote is not closed",
            r'name:"\x"': "JSON string",
            " ": "empty",
            "(" * 9000 + "final" + ")" * 9000: "nested too deeply",
        }.items():
            with self.subTest(select=select[:40]):
                self.assertIn(message, self.cli("list", "--select", select, code=2))

    def test_names_and_a_condition_do_not_mix(self):
        s = self.study
        for args in (("check", "matrix"), ("run", "solution4"), ("plan", "solution4"), ("trace", "matrix"),
                     ("affects", "matrix"), ("save", "out", "matrix"), ("drop", "timing4"), ("remove", "matrix"),
                     ("withdraw", "matrix", "wrong"), ("restore", "matrix"), ("tag", "x", "matrix"),
                     ("untag", "final", "matrix")):
            with self.subTest(args=args):
                self.assertIn("not both", self.cli(*args, "--select", "final", code=2))
        for args in (("trace",), ("affects",), ("restore",), ("remove",), ("drop",), ("tag", "x"), ("untag", "final"),
                     ("withdraw", "wrong")):
            with self.subTest(args=args):
                self.assertIn("Error: Name", self.cli(*args, code=2))
        self.assertIn("once", self.cli("list", "-s", "final", "-s", "pilot", code=2))
        self.assertEqual(sorted(s.tags()), ["final", "pilot"])

    def test_a_selection_without_matches_says_so_and_does_nothing(self):
        for args in (("check",), ("plan",), ("run",), ("save", "out"), ("drop",), ("remove",), ("list",),
                     ("list", "--table", "solve")):
            with self.subTest(args=args):
                self.assertIn("Nothing matches the condition", self.cli(*args, "-s", "final and current"))
                self.assertEqual(self.report(*args, "-s", "final and current")["selected"], 0)
        self.assertEqual(self.study.plan()["run"], ["solve4", "solve8"])

    def test_withdraw_and_restore_what_a_tag_marks(self):
        report = self.report("withdraw", "The sensor was loose", "-s", "final")
        self.assertEqual([r["data"] for r in report["results"]], ["solution4", "timing4"])
        self.assertEqual(self.found("withdrawn"), ["solution4", "timing4"])
        self.assertEqual(self.report("restore", "-s", "withdrawn")["restored"], ["solution4", "timing4"])

    def test_failed_attempts_and_good_results_have_both_words(self):
        s = self.study
        s.run()
        s.template("solve", "false {code:path} {matrix:path} {threads:value} {solution} {timing}",
                   outputs=["solution", "timing"])
        s.run("solution4")
        self.assertEqual(self.found("final and failed and out-of-date"), ["solution4", "timing4"])
        self.assertEqual(self.found("out-of-date and not failed"), ["solution8", "timing8"])


class Tags(AccessCase):
    def test_new_tags_are_announced_with_similar_ones(self):
        self.study.value("x", 1)
        self.assertIn("New tag final", self.cli("tag", "final", "x", "--about", "In the paper"))
        text = self.cli("tag", "finl", "x")
        self.assertIn("Similar tags: final", text)
        self.assertIn("praxic remove --tag finl", text)
        self.assertEqual(self.report("remove", "--tag", "finl"), {"tag": "finl", "removed_from": 1})
        self.assertNotIn("New tag", self.cli("tag", "final", "x"))
        self.assertEqual(self.report("tags"), {"final": {"items": 1, "hides": False, "about": "In the paper"}})
        self.assertIn("[final]", self.cli("list"))
        self.assertIn("Did you mean 'final'", self.cli("untag", "fnal", "x", code=2))
        self.assertEqual(self.report("untag", "final", "x")["items"], 0)
        # A known tag without data is a fact about the study, not a typo.
        self.assertEqual(self.report("list", "-s", "final")["data"], [])

    def test_a_tag_cannot_be_a_word_of_the_language(self):
        self.study.value("x", 1)
        for tag in ("current", "Out-of-date", "failed", "hidden", "not", "AND", "two words", "a:b", "(x)", "", '"x"', "a=b"):
            with self.subTest(tag=tag), self.assertRaises(Error):
                self.study.tag(tag, "x")
        self.assertEqual(self.study.tags(), {})

    def test_tags_follow_the_name_until_the_data_go(self):
        s = self.study
        self.solver()
        s.claim("safe", "It is safe")
        s.tag("mine", "solve4", "matrix", "safe")
        self.solve(4)
        s.file("matrix", "matrix.txt")
        s.claim("safe", "It is quite safe")
        self.assertEqual(s.tags()["mine"]["items"], 4)
        s.run("solve4")
        moved = s.use("solve", name="solve4", inputs={"code": "solver.py", "matrix": "matrix", "threads": 4},
                      outputs={"solution": "renamed"})
        self.assertEqual(moved["tags_lost"], {"solution4": ["mine"], "timing4": ["mine"]})
        self.assertEqual(s.tags()["mine"]["items"], 2)
        s.remove("safe")
        s.claim("safe", "Declared again")
        self.assertNotIn("tags", s.show("safe"))
        with praxic.open_study(self.root) as again:
            self.assertEqual(again.tags(), s.tags())

    def test_a_failed_change_leaves_no_tag(self):
        self.study.value("x", 1)
        with self.assertRaises(Error):
            self.study.tag("final", "x", "y")
        self.assertEqual(self.study.tags(), {})

    def test_imported_tags_stay_apart_from_your_own(self):
        with praxic.open_study(self.root / "up", create=True) as up:
            up.value("x", 1)
            up.value("y", 2)
            up.tag("final", "x")
            up.tag("old", "y", hide=True)
            s = self.study
            report = s.import_study("up", "up")
            self.assertEqual(report["data"], 2)
            s.tag("final", "up/y")
            self.assertEqual([r["name"] for r in s.listing(select="up/final")["data"]], ["up/x"])
            self.assertEqual(s.listing()["hidden"]["tags"], {"up/old": 1})
            s.tag("up/old", hide=False)
            up.untag("final", "x")
            up.tag("final", "y")
            s.import_study("up", "up")
        self.assertEqual(s.show("up/y")["tags"], ["final", "up/final", "up/old"])
        self.assertNotIn("tags", s.show("up/x"))
        self.assertNotIn("hidden", s.listing())

    def test_a_study_of_the_previous_format_opens_and_gets_tags_with_the_first_change(self):
        s = self.study
        s.template("bad", "false {o}", outputs=["o"])
        s.use("bad", name="b")
        s.run()
        downgrade(s, 11)
        with praxic.open_study(self.root, read_only=True) as reader:
            self.assertIn("b", reader.check()["failures"])
            self.assertEqual((reader.tags(), reader.records.version), ({}, 11))
        s.tag("dead-end", "b")
        self.assertEqual(s.records.version, VERSION)
        self.assertIn("b", s.check()["failures"])
        self.assertEqual(s.show("b.o")["tags"], ["dead-end"])


class Hiding(AccessCase):
    def setUp(self):
        super().setUp()
        self.solver()
        self.study.run()

    def test_every_format_says_what_is_left_out(self):
        s = self.study
        s.tag("old", "solve4", hide=True)
        note = "Hidden: 2 items left out by tag (old 2). State: 2 current. Add --include-hidden"
        self.assertIn(note, self.cli("list", "--table", "solve"))
        csv = self.cli("list", "--table", "solve", "--csv")
        self.assertEqual((len(csv.splitlines()), note in csv, note in self.stderr), (2, False, True))
        self.assertIn(note, self.cli("save", "out"))
        self.assertIn("Hidden: 3 items", self.cli("list"))  # with the number of threads given inside solve4
        self.assertIn("Hidden: 3 items", self.cli("status"))
        self.assertEqual(self.report("status")["check"]["hidden"]["left_out"], 3)
        for args in (("list",), ("list", "--table", "solve"), ("list", "--table", "solve", "--field", "timing:/")):
            if "--field" in args:  # JSON with fields takes a path of its own
                self.study.template("json", "cp {x:path} {o}", outputs=["o"])
                self.study.use("json", name="j", inputs={"x": {"": 1}})
                self.study.run()
                self.study.tag("old", "j")
                args = ("list", "--table", "json", "--field", "o:/")
            self.assertEqual(self.report(*args)["hidden"]["states"].keys(), {"current"})
        for args in (("list",), ("status",), ("check",), ("plan",), ("run",), ("save", "all"),
                     ("list", "--table", "solve")):
            with self.subTest(args=args):
                self.assertNotIn("left out", self.cli(*args, "--include-hidden"))

    def test_a_row_shows_an_operation_with_any_visible_output(self):
        self.study.tag("old", "timing4", "solve8", hide=True)
        table = self.study.table("solve")
        self.assertEqual([row["operation"] for row in table["rows"]], ["solve4"])
        self.assertEqual(table["rows"][0]["tags.timing"], "old")
        self.assertEqual(table["hidden"]["left_out"], 2)

    def test_a_failed_repeat_of_a_hidden_good_result_is_counted(self):
        s = self.study
        flag = self.root / "stop"
        s.template("maybe", ["sh", "-c", f"test ! -f {flag} && echo ok > {{o}}"], outputs=["o"])
        s.use("maybe", name="m")
        s.run()
        flag.touch()
        s.run("m", fresh=True)
        s.tag("old", "m", hide=True)
        self.assertEqual(s.check()["hidden"]["states"], {"current, last attempt failed": 1})
        self.upper("m.o", "plot")
        self.assertIn("m", s.check()["failures"])  # the plot rests on it

    def test_a_hidden_problem_fails_a_check_even_if_nothing_visible_is_wrong(self):
        self.study.tag("old", "solve4", hide=True)
        self.study.withdraw("solution4", "Wrong")
        text = self.cli("check", code=1)
        self.assertIn("1 withdrawn", text)
        self.assertNotIn("solution4", text)
        self.cli("check", "-s", "not hidden")

    def test_familiar_assumptions_hide_in_views_but_not_in_a_trace(self):
        s = self.study
        self.threads_claim()
        s.tag("familiar", "no-threads", hide=True)
        self.assertEqual(s.status()["unsupported_claims"], [])
        self.assertEqual(s.status()["check"]["hidden"]["states"], {"assumed": 1})
        self.assertIn("no-threads", self.roots("solution8"))
        self.assertIn("no-threads", {a["name"] for a in s.assumptions()})

    def test_named_data_are_never_left_out(self):
        s = self.study
        s.tag("old", "solve4", hide=True)
        self.write("matrix.txt", "B")
        self.assertIn("solution4", s.check("solution4")["problems"])
        report = s.run("solution4")
        self.assertEqual((report["ran"], report["hidden"]["left_out"]), (["solve4"], 0))
        self.assertIn("solution4", report["hidden"]["included"])

    def test_removing_a_whole_dead_end(self):
        s = self.study
        s.tag("old", "solution4", hide=True)
        with self.assertRaisesRegex(Error, "timing4"):
            s.remove(select="old")
        s.tag("old", "timing4")
        report = s.remove(select="old")
        self.assertEqual(report["removed"], ["solution4", "solve4", "timing4"])
        self.assertEqual(s.tags()["old"]["items"], 0)

    def test_the_page_names_what_it_does_not_draw(self):
        s = self.study
        self.upper()
        s.tag("old", "solve8", hide=True)
        page = view.model(s)
        shown = {n["id"] for n in page["nodes"]}
        self.assertIn("plot", shown)
        self.assertFalse({"solution8", "solve8", "timing8"} & shown)
        self.assertEqual(page["outputs"]["plot"]["cut"]["from"], ["solution8"])
        self.assertIn("solution8", page["outputs"]["matrix"]["cut"]["to"])
        self.assertTrue(all({e["from"], e["to"]} <= shown for e in page["edges"]))
        self.assertIn("left_out", self.report("view", str(self.root / "g.html"))["hidden"])
        self.assertIn("left out by tag", (self.root / "g.html").read_text())
        self.assertIn("matches: name:plot", view.page(s, select="name:plot"))

    def test_a_shell_needs_no_quotes_for_simple_conditions(self):
        done = subprocess.run([sys.executable, "-m", "praxic", "--root", str(self.root), "check", "-s",
                               "name:solution4", "and", "not", "failed", "--levels", "1"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("Checked 1 data name", done.stdout)


class Pools(SlurmCase):
    def test_submit_and_add_take_a_condition_and_name_hidden_work(self):
        self.commands("echo {n:value} > {o}", 5)
        s = self.study
        s.tag("grid", "o0", "o1", "o2")
        s.tag("old", "o1", hide=True)
        preview = s.submit(select="grid", dry_run=True)
        self.assertEqual((preview["run"], preview["hidden"]["left_out"]), (["w0", "w2"], 1))
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        sent = s.submit(select="grid")
        self.assertEqual((sent["operations"], sent["hidden"]["states"]), (["w0", "w2"], {"not run": 1}))
        self.assertEqual([r["name"] for r in s.listing(select="grid and queued")["data"]], ["o0", "o2"])
        added = s.add(sent["pool"], select="grid and not pending", include_hidden=True)
        self.assertEqual((added["operations"], added["hidden"]["included"]), (["w1"], {"o1": ["old"]}))
        with self.assertRaisesRegex(Error, "Name the results"):
            s.add(sent["pool"])
        self.assertEqual(s.add(sent["pool"], select="grid and failed")["selected"], 0)
        self.assertEqual(s.submit(dry_run=True)["run"], ["w0", "w2", "w3", "w4"])

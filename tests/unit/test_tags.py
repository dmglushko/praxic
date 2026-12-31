"""Tags, the language for choosing data, and what a hidden tag leaves out."""

import json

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

    def found(self, select):
        return [row["name"] for row in self.report("list", "--select", select)["data"]]

    def test_words_combine(self):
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
        for tag in ("current", "Out-of-date", "failed", "hidden", "not", "AND", "two words", "a:b", "(x)", "", '"x"', "a=b",
                    "stale", "run", "Run"):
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

    def test_a_condition_is_one_argument(self):
        s = self.study
        s.tag("final", "solution4")
        report = self.report("withdraw", "-s", "final", "bad data")
        self.assertEqual([r["data"] for r in report["results"]], ["solution4"])
        self.assertEqual(s.data("solution4")["withdrawn"], "bad data")
        self.assertEqual(self.report("save", "-s", "final", "out")["files"], {"solution4": "solution4"})
        self.assertIn("quote a condition", self.cli("check", "-s", "final", "and", "stale", code=2))


class Stale(AccessCase):
    """What is not up to date has one word, however far it is from the change."""

    def chain(self):
        s = self.study
        s.file(self.write("f", "1"))
        for source, name in (("f", "mesh"), ("mesh", "field"), ("field", "figure")):
            self.upper(source, name)
        s.tag("final", "figure")

    def stale(self, extra="stale"):
        return [row["name"] for row in self.study.listing(select=extra)["data"]]

    def test_a_chain(self):
        self.chain()
        s = self.study
        self.assertEqual(self.stale(), ["mesh", "field", "figure"])
        s.run()
        self.assertEqual(self.stale(), [])
        self.write("f", "2")
        self.assertEqual((self.stale("out-of-date"), self.stale("waiting")), (["mesh"], ["field", "figure"]))
        self.assertEqual((self.stale(), self.stale("final and stale")), (["mesh", "field", "figure"], ["figure"]))
        self.assertEqual(len(self.report("run", "-s", "final and stale")["ran"]), 3)
        self.assertTrue(s.check()["current"])

    def test_it_is_exactly_what_fails_a_check(self):
        s = self.study
        s.value("x", 1)
        s.file(self.write("gone", "1"))
        s.template("bad", "false {o}", outputs=["o"])
        s.use("bad", name="b")
        s.run()
        s.claim("assumed-one", "Fine")
        s.claim("no", "Wrong")
        s.withdraw("no", "Wrong")
        (self.root / "gone").unlink()
        check = s.check()
        self.assertEqual(self.stale(), list(check["problems"]))
        self.assertCountEqual(self.stale(), ["b.o", "gone", "no"])
        # A first run that failed is failed instead of not-run.
        s.use("bad", name="later")
        for select, names in {"stale and failed": ["b.o"], "not-run and failed": [], "not-run": ["later.o"],
                              "not-run and stale": ["later.o"], "assumed": ["assumed-one"], "unsupported": []}.items():
            with self.subTest(select=select):
                self.assertEqual(self.stale(select), names)

    def test_a_failed_repeat_of_a_current_result_is_not_stale(self):
        s = self.study
        s.template("maybe", ["sh", "-c", f"test ! -f {self.root / 'stop'} && echo ok > {{o}}"], outputs=["o"])
        s.use("maybe", name="m")
        s.run()
        self.write("stop", "")
        s.run("m", fresh=True)
        self.assertEqual((self.stale(), self.stale("failed and current")), ([], ["m.o"]))


class Accounting(AccessCase):
    """Every command counts hidden data in the same way, and touches none that nobody asked for."""

    def setUp(self):
        super().setUp()
        s = self.study
        s.file(self.write("f", "1"))
        s.template("copy", ["sh", "-c", f"test ! -f {self.root / 'stop'} && cat {{x:path}} > {{o}}"], outputs=["o"])
        s.use("copy", name="m", inputs={"x": "f"}, outputs={"o": "mesh"})
        s.use("copy", name="g", inputs={"x": "mesh"}, outputs={"o": "figure"})
        s.run()

    def test_hidden_inputs_that_match_are_counted(self):
        s = self.study
        s.file(self.write("spare", "1"))
        s.tag("old", "spare", hide=True)
        (self.root / "spare").unlink()
        for ask in (s.run, s.plan):
            report = ask(select="missing")
            self.assertEqual((report["selected"], report["hidden"]["left_out"]), (0, 1))
            self.assertEqual(report["hidden"]["states"], {"missing": 1})

    def test_a_failed_repeat_under_something_visible_is_named(self):
        s = self.study
        s.tag("old", "mesh", hide=True)
        self.write("stop", "")
        s.run("mesh", fresh=True)
        for report in (s.run(), s.plan()):
            self.assertEqual(report["hidden"]["needed"], {"mesh": {"tags": ["old"], "state": "current, last attempt failed"}})
        self.assertIn("mesh (old; current, last attempt failed)", self.cli("run"))

    def test_a_hidden_judgment_is_no_work_for_a_run(self):
        s = self.study
        s.judge("good", "The mesh is fine", evidence=["mesh"], who="A", reasoning="Looked at it")
        s.tag("old", "good", hide=True)
        self.assertNotIn("hidden", s.plan())
        self.assertNotIn("hidden", s.run())
        s.withdraw("good", "Wrong")
        report = s.run()  # it makes the study not current, so the report says why
        self.assertEqual((report["current"], report["hidden"]["states"]), (False, {"withdrawn": 1}))

    def test_a_hidden_output_in_a_row_is_included_and_not_left_out(self):
        s = self.study
        s.template("two", "touch {a} {b}", outputs=["a", "b"])
        s.use("two", name="t", outputs={"a": "a", "b": "b"})
        s.run()
        s.tag("old", "b", hide=True)
        hidden = s.table("two")["hidden"]
        self.assertEqual((hidden["left_out"], list(hidden["included"])), (0, ["b"]))
        self.assertIn("Included although a tag hides it: b (old; current)", self.cli("list", "--table", "two"))
        s.template("two", "touch  {b} {a}", outputs=["a", "b"])
        hidden = s.run()["hidden"]
        self.assertEqual((hidden["left_out"], list(hidden["included"])), (0, ["b"]))

    def test_a_tag_after_not_is_no_permission(self):
        s = self.study
        s.tag("final", "figure")
        s.tag("old", "figure", hide=True)
        for select in ("final or (not old and failed)", "final and not (failed and old)", "final or not hidden"):
            for act in (s.remove, s.drop):
                with self.subTest(select=select, act=act.__name__):
                    report = act(select=f"name:figure and ({select})")
                    self.assertEqual((report["selected"], report["hidden"]["left_out"]), (0, 1))
        self.assertEqual(s.read("figure"), b"1")
        self.assertEqual(s.remove(select="(final and old) or failed")["removed"], ["figure", "g"])

    def test_actions_leave_a_hidden_problem_alone_that_views_show(self):
        s = self.study
        s.tag("old", "mesh", hide=True)
        self.write("f", "2")
        self.assertEqual([r["name"] for r in s.listing(select="out-of-date")["data"]], ["mesh"])
        actions = {
            "withdraw": lambda: s.withdraw(None, "x", select="out-of-date"),
            "tag": lambda: s.tag("other", select="out-of-date"),
            "untag": lambda: s.untag("old", select="out-of-date"),
            "drop": lambda: s.drop(select="out-of-date"),
            "remove": lambda: s.remove(select="out-of-date"),
            "save": lambda: s.save("some", select="out-of-date"),
            "run": lambda: s.run(select="out-of-date"),
        }
        for name, act in actions.items():
            with self.subTest(action=name):
                report = act()
                self.assertEqual((report["selected"], list(report["hidden"]["needed"])), (0, ["mesh"]))
        self.assertEqual((s.show("mesh")["tags"], s.data("mesh")["withdrawn"]), (["old"], None))
        self.assertEqual(s.save("out")["files"], {"figure": "figure"})
        self.assertIn("Left out, although it has a problem", self.cli("save", "out"))

    def test_a_tag_condition_without_matches_changes_nothing(self):
        s = self.study
        self.assertEqual(self.report("tag", "new", "-s", "withdrawn", "--hide"), {"tag": "new", "selected": 0, "added": 0})
        self.assertIn("Nothing matches", self.cli("tag", "new", "-s", "withdrawn", "--hide"))
        self.assertEqual(s.tags(), {})
        s.tag("old", "mesh")
        self.cli("tag", "old", "-s", "withdrawn", "--hide", "--about", "x")
        self.assertEqual(s.tags(), {"old": {"items": 1, "hides": False}})

    def test_checking_saved_files_covers_hidden_results(self):
        s = self.study
        s.save("out")
        s.tag("old", "mesh", hide=True)
        self.cli("save", "out", "--check")
        self.write("out/mesh", "damaged")
        self.assertEqual(self.report("save", "out", "--check", code=1)["differ"], ["mesh"])
        (self.root / "out/mesh").unlink()
        self.assertEqual(self.report("save", "out", "--check")["not_checked"], ["mesh"])
        self.assertIn("so not checked: mesh", self.cli("save", "out", "--check"))
        self.cli("save", "out", "--check", "--include-hidden", code=1)

    def test_exit_codes_with_hidden_work_left_behind(self):
        s = self.study
        s.template("bad", "false {o}", outputs=["o"])
        s.use("bad", name="b")
        s.use("copy", name="again", inputs={"x": "f"}, outputs={"o": "spare"})
        self.cli("run", code=1)
        s.tag("old", "b", "spare", hide=True)
        self.write("f", "2")
        report = self.report("run")
        self.assertEqual((report["succeeded"], report["current"]), (True, False))
        self.assertEqual(report["hidden"]["states"], {"failed": 1, "out of date": 1})
        self.assertIn("Some hidden results are not up to date", self.cli("run"))
        self.cli("check", code=1)

    def test_the_page_follows_a_claim_like_a_trace(self):
        s = self.study
        s.claim("same", "The mesh does not matter")
        s.ignore("x", because="same", given={}, operation="g")
        s.tag("old", "mesh", hide=True)
        page = view.model(s)["outputs"]
        self.assertNotIn("cut", page["figure"])
        self.assertEqual(s.trace("figure")["steps"]["figure"]["rests_on"], ["same"])
        self.assertEqual(s.affects("mesh")["may_change"], [])
        s.untag("old", "mesh")
        s.tag("old", "figure", hide=True)
        page = view.model(s)["outputs"]
        self.assertNotIn("cut", page.get("mesh", {}))
        self.assertEqual(page["same"]["cut"]["to"], ["figure"])

    def test_imports_replace_only_the_tags_they_brought(self):
        with praxic.open_study(self.root / "other", create=True) as here:
            self.study.tag("old", "mesh", hide=True)
            for prefix in ("up", "@up", "a:b", "v:1", "(v1)"):
                with self.subTest(prefix=prefix):
                    here.import_study(self.root, prefix)
                    tag, select = f"{prefix}/old", json.dumps(f"{prefix}/old")
                    here.tag(tag, f"{prefix}/figure")
                    here.tag(tag, f"{prefix}/mesh")
                    here.import_study(self.root, prefix)
                    names = [f"{prefix}/mesh", f"{prefix}/figure"]
                    for ask in (select,) if "(" in prefix else (select, tag):
                        self.assertEqual([r["name"] for r in here.listing(select=ask)["data"]], names)
                    self.assertFalse(here.tag(tag, hide=False)["hides"])
                    self.assertNotIn(tag, here.listing().get("hidden", {}).get("tags", {}))
            self.study.untag("old", "mesh")
            here.import_study(self.root, "up")
            self.assertEqual(here.show("up/figure")["tags"], ["up/old"])
            self.assertEqual(here.show("up/mesh")["tags"], ["up/old"])  # tagged here as well
            here.untag("up/old", "up/mesh")
            here.import_study(self.root, "up")
            self.assertNotIn("tags", here.show("up/mesh"))

    def test_an_import_keeps_your_note_on_its_tag(self):
        with praxic.open_study(self.root / "other", create=True) as here:
            self.study.tag("old", "mesh")
            here.import_study(self.root, "up")
            self.study.tag("old", about="Theirs")
            here.import_study(self.root, "up")
            self.assertEqual(here.tags()["up/old"]["about"], "Theirs")
            here.tag("up/old", about="Mine")
            self.study.tag("old", about="Theirs again")
            here.import_study(self.root, "up")
            self.assertEqual(here.tags()["up/old"]["about"], "Mine")

    def clash(self):
        """The hidden score was saved as score.txt, which is the name of a visible result."""
        s = self.study
        s.value("two", 2)
        s.template("text", "cp {x:path} {o}", outputs={"o": "score.txt"})
        s.use("text", name="t", inputs={"x": "f"}, outputs={"o": "score"})
        s.run()
        s.save("out", ["score"])
        s.use("copy", name="c", inputs={"x": "two"}, outputs={"o": "score.txt"})
        s.run()
        s.tag("old", "score", hide=True)

    def test_hiding_does_not_let_another_result_replace_a_saved_file(self):
        self.clash()
        s = self.study
        for args in (("save", "out"), ("save", "out", "--check"), ("save", "new"), ("save", "out", "-s", "current")):
            with self.subTest(args=args):
                self.assertRegex(self.cli(*args, code=2), "'score.txt' and 'score' would both be.*hides 'score' .old.*score.txt=FILE")
        self.assertEqual((self.root / "out/score.txt").read_text(), "1")
        self.assertFalse((self.root / "new").exists())
        # The way out that the message gives, and a condition without a clash.
        self.cli("save", "out", "score.txt=two.txt", "score=score.txt")
        self.assertEqual((self.root / "out/two.txt").read_text(), "2")
        self.assertEqual(s.save("out", select="current and not old and not name:score.txt")["differ"], [])

    def test_a_condition_cannot_replace_the_file_of_a_hidden_result_that_it_misses(self):
        self.clash()
        s = self.study
        s.tag("publish", "score.txt")
        self.write("f", "3")  # the hidden score is stale, so "current" does not match it
        for select in ("current", "publish", "not hidden", "name:score.txt"):
            for more in ((), ("--check",), ("--include-hidden",)):
                with self.subTest(select=select, more=more):
                    self.assertIn("would both be", self.cli("save", "out", "-s", select, *more, code=2))
        self.assertEqual((self.root / "out/score.txt").read_text(), "1")
        self.assertEqual(s.save("out", select="current and not publish")["selected"], 2)

    def test_a_save_passes_its_own_check_whichever_result_is_hidden(self):
        self.clash()
        s = self.study
        for hidden, refused in (((), True), (("score",), True), (("score.txt",), True), (("score", "score.txt"), False)):
            with self.subTest(hidden=hidden):
                s.untag("old", "score", "score.txt")
                if hidden:
                    s.tag("old", *hidden)
                self.cli("save", "out", code=2 if refused else 0)
                self.cli("save", "out", "--check", code=2 if refused else 0)
        self.assertEqual((self.root / "out/score.txt").read_text(), "1")
        report = s.save("out", check=True)  # the file is of score, whatever comes first
        self.assertEqual((report["not_checked"], "score" in report["files"]), (["score.txt"], True))
        self.write("out/score.txt", "damaged")
        self.assertEqual(len(self.report("save", "out", "--check", code=1)["differ"]), 1)
        s.remove_tag("old")
        s.use("copy", name="c", inputs={"x": "two"}, outputs={"o": "plain"})
        s.run()
        self.cli("save", "fresh")
        self.assertEqual(len(self.report("save", "fresh", "--check")["files"]), 4)

    def test_a_check_that_compares_no_file_is_no_success(self):
        s = self.study
        s.tag("final", "f")
        self.cli("save", "out", "-s", "final")
        text = self.cli("save", "out", "--check", "-s", "final", code=1)
        self.assertIn("not stored results: f\nNo file was checked.", text)
        self.assertTrue(self.report("save", "out", "--check", "-s", "withdrawn", code=1)["nothing_checked"])
        s.tag("final", "figure")
        s.save("out", select="final")
        self.assertEqual(self.report("save", "out", "--check", "-s", "final")["not_stored_results"], ["f"])

    def test_text_says_what_it_found_in_hidden_matches(self):
        s = self.study
        s.save("out")
        s.tag("old", "mesh", hide=True)
        s.tag("chosen", "mesh")
        self.write("out/mesh", "damaged")
        text = self.cli("save", "out", "--check", "-s", "chosen", code=1)
        self.assertIn("Different from the study: mesh", text)
        self.assertIn("Everything that matches is hidden by a tag", text)
        self.assertNotIn("Nothing matches", text)
        (self.root / "out/mesh").unlink()
        self.assertIn("so not checked: mesh", self.cli("save", "out", "--check", "-s", "chosen", code=1))
        self.assertIn("All results are up to date", self.cli("check", "-s", "chosen"))
        self.assertIn("Everything that matches is hidden", self.cli("list", "-s", "chosen"))
        self.write("f", "2")
        self.assertIn("Not everything is up to date", self.cli("check", "-s", "chosen", code=1))
        self.assertIn("Some hidden results are not up to date", self.cli("run", "-s", "chosen"))

    def test_an_excused_input_is_no_problem_for_what_is_visible(self):
        s = self.study
        s.claim("same", "The mesh does not matter")
        s.ignore("x", because="same", given={}, operation="g")
        s.value("other", 2)
        s.use("copy", name="m", inputs={"x": "other"}, outputs={"o": "mesh"})
        s.tag("old", "mesh", hide=True)
        self.assertEqual(s.affects("mesh")["may_change"], [])
        for report in (s.check(), s.listing(), view.model(s), s.run()):
            self.assertEqual((report["hidden"]["left_out"], report["hidden"]["states"]), (1, {"out of date": 1}))
            self.assertFalse(report["hidden"].keys() & {"needed", "included"})
        s.withdraw("same", "It does")  # now the figure needs the mesh again
        self.assertEqual(list(s.check()["hidden"]["included"]), ["mesh"])
        self.assertEqual(list(s.plan()["hidden"]["included"]), ["mesh"])

    def test_saving_a_condition_takes_stored_results_like_drop(self):
        s = self.study
        s.claim("fine", "It is fine")
        s.use("copy", name="n", inputs={"x": "f"}, outputs={"o": "never"})
        s.tag("final", "f", "figure", "fine", "never")
        report = self.report("save", "out", "-s", "final")
        self.assertEqual((report["files"], report["selected"]), ({"figure": "figure"}, 4))
        self.assertCountEqual(report["not_stored_results"], ["f", "fine", "never"])
        self.assertIn("not stored results: f", self.cli("save", "out", "-s", "final"))
        self.assertEqual(s.drop(select="final and not name:figure")["not_stored_results"], report["not_stored_results"])


class ShortTrace(AccessCase):
    """Leaving hidden data out of a trace is a choice, and the trace says what is gone."""

    def setUp(self):
        super().setUp()
        s = self.study
        s.file(self.write("f", "1"))
        s.claim("familiar", "Rounding is fine")
        s.template("join", ["sh", "-c", f"test ! -f {self.root / 'stop'} && cat {{x:path}} {{y:path}} > {{o}}"], outputs=["o"])
        s.use("join", name="m", inputs={"x": "f", "y": "familiar"}, outputs={"o": "mesh"})
        s.use("join", name="r", inputs={"x": "mesh", "y": "familiar"}, outputs={"o": "refined"})
        s.use("join", name="g", inputs={"x": "refined", "y": "familiar"}, outputs={"o": "figure"})
        s.run()

    def short(self, name="figure", **options):
        return self.study.trace(name, exclude_hidden=True, **options)

    def test_the_default_and_a_study_without_hidden_data_stay_complete(self):
        s = self.study
        full = s.trace("figure")
        self.assertEqual(self.short(), full)
        s.tag("old", "mesh", "familiar", hide=True)
        self.assertEqual(s.trace("figure")["steps"], full["steps"])
        self.assertNotIn("hidden", s.trace("figure"))

    def test_familiar_assumptions_are_counted_in_text_and_json(self):
        s = self.study
        s.tag("known", "familiar", hide=True)
        report = self.report("trace", "figure", "--exclude-hidden")
        self.assertEqual(report, self.short())
        self.assertEqual([a["name"] for a in report["assumptions"]], ["f"])
        self.assertEqual(report["hidden"], {"left_out": 1, "tags": {"known": 1}, "states": {"assumed": 1}})
        self.assertEqual((report["assumptions_left_out"], report["steps"]["figure"]["left_out"]), (1, 1))
        text = self.cli("trace", "figure", "--exclude-hidden")
        self.assertIn("It rests on 1 assumption shown here and 1 left out:", text)
        self.assertIn("figure <- g: refined, 1 hidden", text)
        self.assertIn("Hidden: 1 item left out by tag (known 1). State: 1 assumed. Leave out --exclude-hidden", text)
        self.assertNotIn("familiar", text)

    def test_what_lies_behind_hidden_steps_stays(self):
        s = self.study
        s.tag("old", "mesh", "refined", hide=True)
        report = self.short()
        self.assertEqual(list(report["steps"]), ["figure"])
        step = report["steps"]["figure"]
        self.assertEqual((step["rests_on"], step["left_out"]), (["familiar"], 1))
        self.assertCountEqual(step["through_hidden"], ["f", "familiar"])
        self.assertEqual({a["name"] for a in report["assumptions"]}, {"f", "familiar"})
        self.assertEqual((report["hidden"]["left_out"], report["hidden"]["states"]), (2, {"current": 2}))
        self.assertIn("through what is hidden: ", self.cli("trace", "figure", "--exclude-hidden"))
        # Data that you name are always there.
        self.assertIn("mesh", self.short("mesh")["steps"])

    def test_hidden_doubts_stay_and_the_verdict_is_the_same(self):
        s = self.study
        s.tag("old", "mesh", "refined", "familiar", "f", hide=True)
        doubts = {
            "stale": lambda: self.write("f", "2"),
            "failed": lambda: (self.write("f", "1"), self.write("stop", ""), s.run("mesh", fresh=True)),
            "withdrawn": lambda: s.withdraw("familiar", "Wrong"),
            "missing": lambda: (s.restore("familiar"), (self.root / "f").unlink()),
        }
        expected = {"stale": {"mesh": "out of date", "refined": "waiting"},
                    "failed": {"mesh": "current, last attempt failed"},
                    "withdrawn": {"mesh": "unsupported", "refined": "unsupported", "familiar": "withdrawn"},
                    "missing": {"f": "missing", "mesh": "out of date", "refined": "waiting"}}
        for doubt, change in doubts.items():
            change()
            with self.subTest(doubt=doubt):
                report = self.short()
                included = {n: one["state"] for n, one in report["hidden"]["included"].items()}
                if doubt != "failed":  # the failed attempt can still apply
                    included = {n: state.partition(",")[0] for n, state in included.items()}
                self.assertEqual(included, expected[doubt])
                shown = {*report["steps"], *(a["name"] for a in report["assumptions"])}
                self.assertLessEqual(included.keys(), shown)
                self.assertEqual(report["state"], s.trace("figure")["state"])
                text = self.cli("trace", "figure", "--exclude-hidden")
                self.assertTrue(all(f"{n} (old; {state}" in text for n, state in included.items()), text)

    def test_a_limit_does_not_let_a_problem_further_up_go_unnoticed(self):
        s = self.study
        s.tag("old", "mesh", "refined", "familiar", hide=True)
        report = self.short(levels=1)
        self.assertEqual(report["stopped_at"], ["refined"])  # nobody looked behind it
        self.write("f", "2")
        report = self.short(levels=2)
        self.assertEqual(report["state"], s.trace("figure", levels=2)["state"])
        self.assertEqual({n: one["state"] for n, one in report["hidden"]["included"].items()},
                         {"refined": "waiting", "mesh": "out of date"})

    def test_a_claim_that_does_not_count_stays_visible_in_a_hidden_step(self):
        s = self.study
        s.claim("same", "It does not matter")
        s.ignore("x", because="same", given={"y": "familiar"}, operation="r")
        s.claim("familiar", "Rounding is fine now")
        s.run()
        s.tag("old", "refined", "mesh", "same", hide=True)
        report = self.short()
        self.assertIn("does_not_count", report["steps"]["refined"])
        self.assertIn("same does not count for mesh", self.cli("trace", "figure", "--exclude-hidden"))

    def test_conditions_and_operations_pass_it_on(self):
        s = self.study
        s.tag("old", "mesh", "familiar", hide=True)
        report = s.trace(select="name:figure or name:mesh", exclude_hidden=True)
        self.assertEqual((report["selected"], report["hidden"]["left_out"]), (1, 1))  # mesh as a starting point
        self.assertEqual(report["results"][0]["hidden"]["left_out"], 2)
        text = self.cli("trace", "-s", "name:figure or name:mesh", "--exclude-hidden")
        self.assertIn("Leave out --exclude-hidden", text)
        self.assertIn("Add --include-hidden", text)
        self.assertIn("either to include or to exclude",
                      self.cli("trace", "-s", "current", "--exclude-hidden", "--include-hidden", code=2))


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
        self.assertEqual((added["operations"], added["hidden"]["included"]), (["w1"], {"o1": {"tags": ["old"], "state": "not run"}}))
        with self.assertRaisesRegex(Error, "Name the results"):
            s.add(sent["pool"])
        self.assertEqual(s.add(sent["pool"], select="grid and failed")["selected"], 0)
        rest = s.submit(dry_run=True)
        self.assertEqual((rest["run"], list(rest["elsewhere"])), (["w3", "w4"], ["w0", "w2"]))

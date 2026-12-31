import csv
import io
import json
from decimal import Decimal
from unittest import mock

import praxic
from tests.unit.test_access import AccessCase


class Selection(AccessCase):
    def test_literal_text_means_the_same_in_values_bindings_and_filters(self):
        s = self.study
        token = praxic.Text("identity")
        s.value("identity", token)
        self.assertEqual(s.read("identity"), b"identity")
        s.value("metadata", {"key": token})
        self.assertEqual(json.loads(s.read("metadata")), {"key": "identity"})
        s.template("copy", "cp {x:path} {out}", outputs=["out"])
        s.use("copy", name="named", inputs={"x": "identity"})
        s.use("copy", name="literal", inputs={"x": token})
        expected = self.report("list", "--select", 'input:x="identity"')
        self.assertEqual(s.listing(select="input:x=identity"), expected)
        self.assertCountEqual([r["name"] for r in expected["operations"]], ["literal", "named"])
        s.value("identity", "changed")
        self.assertEqual(s.read("literal.x"), b"identity")
        self.assertEqual(s.show("named")["inputs"]["x"], "identity")

    def test_plain_list_keeps_its_text_and_json(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        s.use("cp", name="first", inputs={"d": 40})
        self.assertEqual(self.cli("list"), "first.d = 40\nfirst.x <- first\ntemplate cp: cp {d:path} {x}\n")
        expected = {
            "data": [{"name": "first.d", "kind": "file", "contents": "40"},
                     {"name": "first.x", "kind": "file", "from": "first"}],
            "templates": [{"name": "cp", "about": "", "argv": ["cp", "{d:path}", "{x}"],
                           "inputs": {"d": "path"}, "files": {"d": "in-d"},
                           "outputs": {"x": "out-x"}, "resources": {}}],
            "operations": [{"name": "first", "kind": "execute", "template": "cp",
                            "inputs": {"d": "first.d"}, "outputs": {"x": "first.x"}}],
        }
        self.assertEqual(self.report("list"), expected)
        self.assertEqual(s.listing(), expected)

    def test_list_filters_combine(self):
        self.solver()
        s = self.study
        self.upper()
        s.run("solve4")
        self.write("matrix.txt", "B")
        self.assertEqual([r["name"] for r in self.report("list", "--select", "out-of-date")["data"]],
                         ["solution4", "timing4"])
        filtered = self.report("list", "-s", "template:solve and name:solution* and input:threads=4 "
                               "and input:matrix=B and out-of-date")
        self.assertEqual([r["name"] for r in filtered["data"]], ["solution4"])
        self.assertEqual(filtered["data"][0]["state"], "out of date")
        self.assertEqual([r["name"] for r in filtered["operations"]], ["solve4"])
        self.assertNotIn("timing", self.cli("list", "-s", "name:plot"))
        self.assertEqual(s.listing(select="input:threads=42")["data"], [])
        self.assertEqual(s.listing(select="name:solve8 and input:threads=8"), self.report(
            "list", "--select", "template:solve and input:threads=8"))
        self.assertIn("Did you mean", self.cli("list", "-s", "template:slove", code=2))
        self.assertIn("neither a tag nor a state", self.cli("list", "-s", "changed", code=2))

    def test_value_arguments_from_named_data_files_and_results(self):
        s = self.study
        s.template("step", ["sh", "-c", "echo {n:value} > {out}"], outputs=["out"])
        s.file(self.write("size", "160\n"))
        s.value("panels", 160)
        s.use("step", name="first", inputs={"n": "size"})
        s.use("step", name="next", inputs={"n": "first.out"})
        s.use("step", name="last", inputs={"n": "panels"})
        s.run("first")
        self.assertEqual([r["name"] for r in s.listing(select="input:n=160")["data"]],
                         ["first.out", "next.out", "last.out"])
        self.assertEqual(s.table("step")["rows"][1]["in.n"], "160")
        self.assertEqual(s.table("step")["rows"][0]["out.out"], "160\n")

    def test_table_handles_csv_json_nested_fields_reuse_and_missing_results(self):
        s = self.study
        s.template("solve", "cp {x:path} {out}", inputs={"panels": None}, outputs=["out"])
        s.value("source", {"a/b": [{"~": "two, words", "score": 0.125}]})
        s.use("solve", inputs={"x": "source", "panels": 160}, name="one")
        s.clone("one", "two")
        s.clone("one", "later", inputs={"panels": 80})
        s.run("one", "two")
        args = ["list", "--table", "solve", "--field", "out:/a~1b/0/~0",
                "--field", "out:/a~1b/0/score"]
        table = self.report(*args)
        self.assertEqual([r["operation"] for r in table["rows"]], ["one", "two", "later"])
        self.assertEqual(table["rows"][0]["out:/a~1b/0/~0"], "two, words")
        self.assertEqual(table["rows"][1]["out:/a~1b/0/score"], 0.125)
        self.assertIsNone(table["rows"][2]["out:/a~1b/0/score"])
        self.assertIn("not run", self.cli(*args))
        output = self.cli(*args, "--csv", "-s", "input:panels=160")
        rows = list(csv.DictReader(io.StringIO(output)))
        self.assertEqual(len(rows), 2)
        self.assertEqual(list(rows[0]), table["columns"])
        self.assertEqual(rows[1]["in.panels"], "160")
        self.assertEqual(rows[0]["out:/a~1b/0/~0"], "two, words")
        self.assertEqual(len(self.report(*args, "-s", "not-run")["rows"]), 1)
        self.assertEqual(self.report(*args, "-s", "input:panels=40")["rows"], [])
        self.assertIn("one.out", self.cli(*args, "--field", "out:/unknown", code=2))
        self.assertIn("Outputs", self.cli(*args, "--field", "bad:/x", code=2))
        s.value("source", "plain text")
        s.run("one")
        self.assertIn("not JSON", self.cli(*args, code=2))

    def test_table_and_search_use_both_parts_of_a_formal_claim(self):
        s = self.study
        s.claim("formal", "this is true", lean="3 < 5")
        s.template("write", ["sh", "-c", 'printf %s "$1" > {x}', "sh", "{a:value}"], outputs=["x"])
        s.use("write", name="use", inputs={"a": "formal"})
        self.assertEqual(s.table("write")["rows"][0]["in.a"], "this is true\n3 < 5")
        self.assertEqual(s.listing(select='input:a="this is true"')["data"], [])
        s.run()
        actual = s.show("use.x")["run"]["argv"][-1]
        rows = self.report("list", "--table", "write", "-s", "input:a=" + json.dumps(actual))["rows"]
        self.assertEqual(rows[0]["in.a"], actual)

    def test_the_same_input_twice_is_a_choice_or_a_contradiction(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        for n in (1, 2, 3):
            s.use("cp", name=f"row{n}", inputs={"d": n})
        for joined, rows in (("or", ["row1.x", "row2.x"]), ("and", [])):
            found = s.listing(select=f"input:d=1 {joined} input:d=2")["data"]
            self.assertEqual([row["name"] for row in found], rows)

    def test_missing_source_and_output_stay_empty_with_or_without_fields(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        s.file(self.write("source", '{"v":1}'))
        s.use("cp", name="absent", inputs={"d": "source"})
        (s.root / "source").unlink()
        for fields in ([], ["x:/v"]):
            row, = s.table("cp", fields=fields)["rows"]
            self.assertIsNone(row["in.d"])
            self.assertIsNone(row["out.x"])
        csv_text = self.cli("list", "--table", "cp", "--csv", "--field", "x:/v")
        row, = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual([row[k] for k in ("in.d", "out.x", "x:/v")], ["", "", ""])

    def test_json_pointers_reject_bad_escapes_and_indices_but_allow_numeric_keys(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        s.use("cp", name="ptr", inputs={"d": {"a": [42], "a~2": 1, "00": 2}})
        s.run()
        args = ["list", "--table", "cp", "--field"]
        for field in ("x:/a/00", "x:/a/٠", "x:/a~2", "x:/a~"):
            with self.subTest(field=field):
                self.assertIn("JSON", self.cli(*args, field, code=2))
        self.assertEqual(self.report(*args, "x:/00")["rows"][0]["x:/00"], 2)

    def test_fields_preserve_the_written_number_in_all_formats(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        numbers = [f"{0.1:.17g}", f"{1 / 3:.17g}", "1.234567890123456789", "1.2300000", "-0", "-0.0",
                   "1e400", "1e-500", "1.0E+021", "4.9406564584124654e-324", "9" * 150, "7" * 4500]
        for i, number in enumerate(numbers):
            s.use("cp", name=f"row{i}", inputs={"d": praxic.Text('{"v":' + number + '}')})
        s.run()
        args = ["list", "--table", "cp", "--field", "x:/v"]
        self.assertEqual([line.split()[-1] for line in self.cli(*args).splitlines()[1:]], numbers)
        rows = csv.DictReader(io.StringIO(self.cli(*args, "--csv")))
        self.assertEqual([row["x:/v"] for row in rows], numbers)
        # Capture numeric tokens as written, without letting the test round them.
        parsed = json.loads(self.cli("--json", *args), parse_int=lambda x: (x,), parse_float=lambda x: (x,))
        self.assertEqual([row["x:/v"] for row in parsed["rows"]], [(n,) for n in numbers])
        table = s.table("cp", fields=["x:/v"])
        values = [row["x:/v"] for row in table["rows"]]
        self.assertEqual(values, [Decimal(n) for n in numbers])
        self.assertEqual(list(map(str, values)), numbers)

    def test_nonfinite_numbers_are_shown_and_only_json_blanks_them_with_a_warning(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        nested = '{"values":[0.10000000000000001,1e-500,"1.0",true,null]}'
        shown = [nested, "NaN", "Infinity", "-Infinity"]
        for i, value in enumerate(shown):
            s.use("cp", name=f"row{i}", inputs={"d": praxic.Text('{"v":' + value + ',"other":2}')})
        s.run()
        args = ["list", "--table", "cp", "--field", "x:/v", "--field", "x:/other"]
        plain = self.cli(*args)
        self.assertEqual([line.split()[-2] for line in plain.splitlines()[1:]], shown)
        rows = list(csv.DictReader(io.StringIO(self.cli(*args, "--csv"))))
        self.assertEqual([r["x:/v"] for r in rows], shown)
        self.assertNotIn("Warning", plain + self.stderr)
        table = s.table("cp", fields=["x:/v"])
        self.assertNotIn("warnings", table)
        nan, *infinities = [r["x:/v"] for r in table["rows"][1:]]
        self.assertTrue(nan.is_nan())
        self.assertEqual(infinities, [float("inf"), float("-inf")])
        report = self.report(*args)
        self.assertEqual([r["x:/v"] for r in report["rows"][1:]], [None] * 3)
        self.assertEqual([r["x:/other"] for r in report["rows"]], [2] * 4)
        self.assertEqual(len(report["warnings"]), 3)
        for i, warning in enumerate(report["warnings"], start=1):
            self.assertIn(f"'row{i}.x'", warning)
            self.assertIn(f"({shown[i]})", warning)
        self.assertEqual(s.read("row2.x"), b'{"v":Infinity,"other":2}')
        self.assertEqual(table["rows"][2]["state.x"], "current")

    def test_json_warns_about_nonfinite_numbers_only_inside_the_requested_fields(self):
        s = self.study
        s.template("limit", "cp {x:path} {o}", outputs=["o"])
        text = '{"v":Infinity,"ok":3,"some":{"list":[1,[NaN,2]],"low":-Infinity},"fine":[4,"NaN"]}'
        s.use("limit", inputs={"x": praxic.Text(text)}, outputs={"o": "bound"})
        s.run()
        blanked = {"list": [1, [None, 2]], "low": None}
        # Requested fields, their values, and the numbers the warning names.
        cases = [
            ({"o:/ok": 3, "o:/fine": [4, "NaN"], "o:/some/list/0": 1}, None),
            ({"o:/ok": 3, "o:/v": None}, "Infinity"),
            ({"o:/some/list": [1, [None, 2]]}, "NaN"),
            ({"o:/some": blanked}, "-Infinity, NaN"),
            ({"o:/some": blanked, "o:/some/low": None}, "-Infinity, NaN"),
            ({"o:/some/low": None, "o:/some": blanked}, "-Infinity, NaN"),
        ]
        for fields, tokens in cases:
            with self.subTest(fields=list(fields)):
                report = self.report("list", "--table", "limit", *(a for f in fields for a in ("--field", f)))
                row, = report["rows"]
                self.assertEqual({f: row[f] for f in fields}, fields)
                if tokens is None:
                    self.assertNotIn("warnings", report)
                else:
                    warning, = report["warnings"]
                    self.assertIn("'bound'", warning)
                    self.assertIn(f"({tokens})", warning)

    def test_listing_checks_names_and_cheap_values_before_opening_files(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", inputs={"n": None}, outputs=["x"])
        s.use("cp", name="ok", inputs={"d": 5, "n": 1})
        s.file(self.write("private", "5"))
        s.use("cp", name="other", inputs={"d": "private", "n": 2})
        # A directory is unreadable as a file, also when tests run as root.
        (self.root / "private").unlink()
        (self.root / "private").mkdir()
        slow = "input:d=5"
        for cheap in ("name:ok", "name:ok.*", "input:n=1"):
            with self.subTest(cheap=cheap):
                args = ["list", "--select", f"template:cp and {slow} and {cheap}"]
                self.assertEqual([row["name"] for row in self.report(*args)["data"]], ["ok.x"])
                self.assertEqual(self.report(*args, "--table", "cp")["rows"][0]["operation"], "ok")
        for options in (["list", "-s", slow], ["list", "-s", "current"], ["list", "--table", "cp", "--csv"]):
            with self.subTest(options=options):
                error = self.cli(*options, code=2)
                self.assertIn("private", error)
                self.assertNotIn("Traceback", error)
        with self.assertRaisesRegex(praxic.Error, "private"):
            s.listing(select=slow)
        with self.assertRaisesRegex(praxic.Error, "private"):
            s.table("cp")

    def test_queries_never_create_a_missing_cache_or_update_an_existing_one(self):
        self.solver(threads=(4,))
        self.study.run()
        cache = self.study.home / "digests.json"
        cache.write_text("{}")
        before = cache.read_bytes()
        later = praxic.store.time.time() + 60
        with mock.patch.object(praxic.store.time, "time", lambda: later):
            self.report("list", "--table", "solve")
        self.assertEqual(cache.read_bytes(), before)
        cache.unlink()
        self.report("list", "--select", "current")
        self.assertFalse(cache.exists())

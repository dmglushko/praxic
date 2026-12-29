import csv
import io
from unittest import mock

import praxic
from tests.unit.test_access import AccessCase


class Selection(AccessCase):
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
        self.assertEqual([r["name"] for r in self.report("list", "--state", "out of date")["data"]],
                         ["solution4", "timing4"])
        args = ["list", "--template", "solve", "--name", "solution*", "-i", "threads=4",
                "--input", "matrix=B", "--state", "out of date"]
        filtered = self.report(*args)
        self.assertEqual([r["name"] for r in filtered["data"]], ["solution4"])
        self.assertEqual(filtered["data"][0]["state"], "out of date")
        self.assertEqual([r["name"] for r in filtered["operations"]], ["solve4"])
        self.assertNotIn("timing", self.cli("list", "--name", "plot"))
        self.assertEqual(s.listing(inputs={"threads": 42})["data"], [])
        self.assertEqual(s.listing(name="solve8", inputs={"threads": 8}), self.report(
            "list", "--template", "solve", "--input", "threads=8"))
        self.assertIn("Did you mean", self.cli("list", "--template", "slove", code=2))
        self.assertIn("Unknown state", self.cli("list", "--state", "changed", code=2))

    def test_value_arguments_from_named_data_files_and_results(self):
        s = self.study
        s.template("step", ["sh", "-c", "echo {n:value} > {out}"], outputs=["out"])
        s.file(self.write("size", "160\n"))
        s.value("panels", 160)
        s.use("step", name="first", inputs={"n": "size"})
        s.use("step", name="next", inputs={"n": "first.out"})
        s.use("step", name="last", inputs={"n": "panels"})
        s.run("first")
        self.assertEqual([r["name"] for r in s.listing(inputs={"n": 160})["data"]],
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
        args = ["list", "--template", "solve", "--table", "--field", "out:/a~1b/0/~0",
                "--field", "out:/a~1b/0/score"]
        table = self.report(*args)
        self.assertEqual([r["operation"] for r in table["rows"]], ["one", "two", "later"])
        self.assertEqual(table["rows"][0]["out:/a~1b/0/~0"], "two, words")
        self.assertEqual(table["rows"][1]["out:/a~1b/0/score"], 0.125)
        self.assertIsNone(table["rows"][2]["out:/a~1b/0/score"])
        self.assertIn("not run", self.cli(*args))
        output = self.cli(*args, "--csv", "-i", "panels=160")
        rows = list(csv.DictReader(io.StringIO(output)))
        self.assertEqual(len(rows), 2)
        self.assertEqual(list(rows[0]), table["columns"])
        self.assertEqual(rows[1]["in.panels"], "160")
        self.assertEqual(rows[0]["out:/a~1b/0/~0"], "two, words")
        self.assertEqual(len(self.report(*args, "--state", "not run")["rows"]), 1)
        self.assertEqual(self.report(*args, "-i", "panels=40")["rows"], [])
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
        self.assertEqual(s.listing(inputs={"a": "this is true"})["data"], [])
        s.run()
        actual = s.show("use.x")["run"]["argv"][-1]
        rows = self.report("list", "--template", "write", "--table", "-i", "a=" + actual)["rows"]
        self.assertEqual(rows[0]["in.a"], actual)

    def test_repeated_input_filters_are_not_silently_discarded(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        for n in (1, 2):
            s.use("cp", name=f"row{n}", inputs={"d": n})
        for first, last in (("d=1", "d=2"), ("d:=2", "d=1")):
            self.assertIn("once", self.cli("list", "-i", first, "--input", last, code=2))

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
        csv_text = self.cli("list", "--template", "cp", "--csv", "--field", "x:/v")
        row, = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual([row[k] for k in ("in.d", "out.x", "x:/v")], ["", "", ""])

    def test_json_pointers_reject_bad_escapes_and_indices_but_allow_numeric_keys(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        s.use("cp", name="ptr", inputs={"d": {"a": [42], "a~2": 1, "00": 2}})
        s.run()
        args = ["list", "--template", "cp", "--field"]
        for field in ("x:/a/00", "x:/a/٠", "x:/a~2", "x:/a~"):
            with self.subTest(field=field):
                self.assertIn("JSON", self.cli(*args, field, code=2))
        self.assertEqual(self.report(*args, "x:/00")["rows"][0]["x:/00"], 2)

    def test_fields_never_silently_round_numbers_or_print_partial_tables(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", outputs=["x"])
        large = "9" * 150
        s.use("cp", name="whole", inputs={"d": praxic.Text('{"v":' + large + '}')})
        cases = {"huge": "1e400", "tiny": "1e-500", "nan": "NaN", "inf": "-Infinity",
                 "decimal": "0.123456789012345678901", "array": "[0,1e400]"}
        for name, value in cases.items():
            s.use("cp", name=name, inputs={"d": praxic.Text('{"v":' + value + ',"other":2}')})
        s.run()
        args = ["list", "--template", "cp", "--field", "x:/v", "--name"]
        self.assertEqual(self.report(*args, "whole")["rows"][0]["x:/v"], int(large))
        for mode in ([], ["--csv"]):
            self.assertIn(large, self.cli(*args, "whole", *mode))
        for name in cases:
            for cmd in ([*args, name], [*args, name, "--csv"], ["--json", *args, name]):
                with self.subTest(cmd=cmd):
                    self.assertIn(name + ".x", self.cli(*cmd, code=2))
        # Even when a good row precedes a bad one, no header or partial rows escape.
        self.assertIn("without changing", self.cli(*args, "*", "--csv", code=2))
        self.assertEqual(s.table("cp", name="huge", fields=["x:/other"])["rows"][0]["x:/other"], 2)

    def test_listing_checks_names_and_cheap_values_before_opening_files(self):
        s = self.study
        s.template("cp", "cp {d:path} {x}", inputs={"n": None}, outputs=["x"])
        s.use("cp", name="ok", inputs={"d": 5, "n": 1})
        s.file(self.write("private", "5"))
        s.use("cp", name="other", inputs={"d": "private", "n": 2})
        # A directory is unreadable as a file, also when tests run as root.
        (self.root / "private").unlink()
        (self.root / "private").mkdir()
        args = ["list", "--template", "cp", "-i", "d=5"]
        for filters in (["--name", "ok"], ["--name", "ok.*"], ["-i", "n=1"]):
            with self.subTest(filters=filters):
                self.assertEqual(self.report(*args, *filters)["data"][0]["name"], "ok.x")
                self.assertEqual(self.report(*args, *filters, "--table")["rows"][0]["operation"], "ok")
        for options in (args, ["list", "--state", "current"], ["list", "--template", "cp", "--csv"]):
            with self.subTest(options=options):
                error = self.cli(*options, code=2)
                self.assertIn("private", error)
                self.assertNotIn("Traceback", error)
        with self.assertRaisesRegex(praxic.Error, "private"):
            s.listing(inputs={"d": 5})
        with self.assertRaisesRegex(praxic.Error, "private"):
            s.table("cp")

    def test_queries_never_create_a_missing_cache_or_update_an_existing_one(self):
        self.solver(threads=(4,))
        self.study.run()
        cache = self.study.home / "digests.db"
        before = cache.read_bytes()
        later = praxic.store.time.time() + 60
        with mock.patch.object(praxic.store.time, "time", lambda: later):
            self.report("list", "--template", "solve", "--table")
        self.assertEqual(cache.read_bytes(), before)
        cache.unlink()
        self.report("list", "--state", "current")
        self.assertFalse(cache.exists())

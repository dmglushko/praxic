import csv
import io
from unittest import mock

import praxic
from tests.unit.test_access import AccessCase


class Selection(AccessCase):
    def test_list_filters_combine_without_changing_plain_list(self):
        self.solver()
        s = self.study
        self.upper()
        before = self.report("list")
        self.assertEqual(before, s.listing())
        self.assertNotIn("state", before["data"][0])
        self.assertEqual([op["name"] for op in before["operations"]], ["solve4", "solve8", "make-plot"])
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

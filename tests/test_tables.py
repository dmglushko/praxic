"""Scientific objects backed by complete workflow runs."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence import dispatch, selection, tables
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science
from praxic_evidence.store import Error, Store, canonical


class TableTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        self.graph = Science(self.store, study="interpretation")
        self.projection = {"node": "analysis", "output": "measurement.json"}
        self.settings = {"scope": "field", "text": "Test of measured results"}

    def compute(self, name, case, value, *, study="computation"):
        payload = json.dumps({"case_id": case, "value": value})
        writer = self.root / "writer.py"
        writer.write_text(f'open("row", "w").write({payload!r})\n')
        graph = [
            dispatch.Stage(
                "make",
                {
                    "name": "make",
                    "argv": [sys.executable, "-B", "writer.py"],
                    "code": ["writer.py"],
                    "outputs": ["row"],
                },
            ),
            dispatch.Stage(
                "analysis",
                {
                    "name": "analysis",
                    "argv": ["/bin/cp", "data", "measurement.json"],
                    "inputs": {"data": {"step": "make", "output": "row"}},
                    "outputs": ["measurement.json"],
                },
            ),
        ]
        return dispatch.prepare(
            self.store,
            study,
            name,
            graph,
            cwd=self.root,
            engine="local",
            policy=Policy(reuse={"*": {"mode": "content"}}),
        ).run()

    def test_round_trip_links_and_lost_upstream_code(self):
        first = self.compute("1", "one", 9)
        warm = self.compute("2", "one", 9)
        second = self.compute("3", "two", 8)
        experiment = self.graph.from_runs(
            [warm["id"], second["id"]], **self.projection, **self.settings
        )
        result = self.graph.result(experiment, "one", "value")
        source = selection.legend(self.store, result)["source"]
        self.assertEqual(source["table"], self.graph[experiment]["table"])
        self.assertIsNone(source["occurrence"])
        doc = self.graph.manifest(experiment)
        self.assertEqual(self.graph[result]["value"], 9)
        self.assertEqual([x["fresh"] for x in doc["provenance"]["sources"]], [False, True])
        report = self.graph.trace(result, files=True)
        trace = report["records"]
        self.assertFalse(report["missing_blobs"])
        self.assertTrue(
            {"native", "plan", "receipts", "measurement_table", "code"}
            <= {r["role"] for r in report["files"]}
        )
        original = first["nodes"]["make"]["execution"]
        for key in (
            original,
            warm["id"],
            second["id"],
            warm["nodes"]["analysis"]["outputs"]["measurement.json"],
        ):
            self.assertIn(key, trace)
        self.assertIn(result, self.graph.impact(original)["records"])
        # Actual source can change. Captured bytes, including upstream code, must remain.
        (self.root / "writer.py").unlink()
        self.assertTrue(self.graph.status(result)["usable"])
        code = self.store.get(first["nodes"]["make"]["request"])["code"][0]["blob"]
        impact = self.graph.impact(code, by_digest=True)
        self.assertIn(result, impact["objects"])
        self.assertTrue(all(match["digest"] == code for match in impact["matches"]))
        (self.store.path / "blobs" / code).unlink()
        self.assertIn(code, self.graph.trace(result)["missing_blobs"])
        self.assertFalse(self.graph.status(result)["usable"])
        self.assertEqual(self.graph.status(experiment)["status"], "unavailable")

    def test_swapped_or_incomplete_sources(self):
        first = self.compute("1", "one", 2)["id"]
        second = self.compute("2", "two", 2)["id"]
        same = self.compute("3", "one", 3)["id"]
        other = self.compute("4", "other", 2, study="different")["id"]
        for runs in ([], [first, first], [first, same], [second, other]):
            with self.subTest(runs=runs), self.assertRaises(Error):
                self.graph.from_runs(runs, **self.projection, **self.settings)
        for projection in ("poisson-p2-v1", {"node": "missing", "output": "row"}, {}):
            with self.subTest(projection=projection), self.assertRaises(Error):
                tables.record(self.store, [first], projection=projection)
        table = tables.record(self.store, [first, second], projection=self.projection)
        fake = tables.read(self.store, table["id"])
        fake["metrics"][0]["value"] = 1
        fields = {k: table[k] for k in ("blob", "projection", "runs")}
        for changes, links in (
            ({"blob": self.store.put_blob(canonical(fake))}, [first, second]),
            ({"runs": [second, first]}, [first, second]),
            ({}, [first]),
        ):
            wrong = self.store.add(
                "measurement_table", table["study"], fields | changes, parents=links
            )
            with self.assertRaisesRegex(Error, "differs from its producing runs"):
                self.graph.from_table(wrong["id"], **self.settings)

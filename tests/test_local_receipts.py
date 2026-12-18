"""Read historical scheduler evidence without installing a launcher."""

import unittest
from unittest.mock import patch

from praxic_evidence import dispatch
from praxic_evidence.engines import receipts
from praxic_evidence.store import Error, canonical


class LocalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.sub = {
            "engine": "local",
            "dispatcher": {},
            "jobs": 2,
            "stages": {
                "a": {"step": {}},
                "b": {"step": {}},
                "c": {"step": {"inputs": {"data": {"step": "a", "output": "out"}}}},
            },
        }
        self.nodes = {
            "a": {"parents": [], "started_monotonic_ns": 10, "elapsed_ns": 4},
            "b": {"parents": [], "started_monotonic_ns": 11, "elapsed_ns": 4},
            "c": {"parents": ["a"], "started_monotonic_ns": 14, "elapsed_ns": 2},
        }

    def read(self, version="2", **fields):
        raw = canonical({"engine": "local", "version": version, "nodes": self.nodes, **fields})
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            return receipts.inventory(raw, self.sub)

    def test_serial(self):
        native = self.read("1", nodes={k: {"elapsed_ns": 1} for k in self.nodes})
        placement = dispatch._placement(native, 2, [0, 1])
        self.assertEqual(placement["effective_jobs"], 1)
        self.assertNotIn("peak_jobs", placement)
        with self.assertRaisesRegex(Error, "serial scheduler timing"):
            dispatch._check_times(None, native, {}, {"started_monotonic_ns": 1})
        with self.assertRaisesRegex(Error, "serial scheduler evidence"):
            self.read("1")

    def test_parallel(self):
        native = self.read(jobs=2)
        self.assertEqual(dispatch._placement(native, 2, [0, 1])["peak_jobs"], 2)
        nodes = {k: {"fresh": False} for k in self.nodes}
        dispatch._check_times(None, native, nodes, {"started_monotonic_ns": 10, "elapsed_ns": 6})
        with self.assertRaisesRegex(Error, "outside the scheduler interval"):
            dispatch._check_times(
                None, native, nodes, {"started_monotonic_ns": 10, "elapsed_ns": 5}
            )
        with self.assertRaisesRegex(Error, "Unsupported local"):
            self.read("3", jobs=2)
        with self.assertRaisesRegex(Error, "job limit or inventory"):
            self.read(jobs=1)
        self.sub["jobs"] = 1
        with self.assertRaisesRegex(Error, "Local job limit exceeded"):
            self.read(jobs=1)

    def test_dependency_checks(self):
        self.nodes["c"]["parents"] = []
        with self.assertRaisesRegex(Error, "Wrong local dependencies"):
            self.read(jobs=2)
        self.nodes["c"]["parents"] = ["a"]
        self.nodes["b"]["started_monotonic_ns"] = 20
        self.nodes["c"]["started_monotonic_ns"] = 13
        with self.assertRaisesRegex(Error, "started before"):
            self.read(jobs=2)

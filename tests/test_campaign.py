"""Controls for the field experiment, independent of the solver installations."""

import os
import unittest
from copy import deepcopy
from pathlib import Path

from examples.engines import grouped, publish
from examples.engines.audit import MANAGERS, profiles
from examples.engines.parallel import peak, verify_local
from praxic_evidence.store import Error


class ComparisonDesignTest(unittest.TestCase):
    def test_release_requires_all_tools_and_controls(self):
        rows = [
            {
                "engine": m,
                "profile": name,
                "version": "1",
                "cold_id": f"{m}-{name}-cold",
                "warm_id": f"{m}-{name}-warm",
                "command_ns": {f"n{i}": 1 for i in range(14)},
                "common_libraries": [{"common_digests": 2}] if {"adiak", "spack"} <= tools else [],
            }
            for m in MANAGERS
            for name, tools in profiles()
        ]
        result = publish.matrix(rows)
        self.assertEqual(len(result["submissions"]), 96)
        self.assertEqual(result["reframe_fresh_pass"], 48)
        for altered in (rows[:-1], [*rows[:-1], rows[0]], [rows[0] | {"version": "2"}, *rows[1:]]):
            with self.assertRaises(Error):
                publish.matrix(altered)
        with self.assertRaises(Error):
            publish.paired({"poisson": {"1": {"samples": []}}})

    def test_process_intervals_are_half_open(self):
        rows = [
            {"started_monotonic_ns": start, "elapsed_ns": length}
            for start, length in [(100, 8), (108, 12), (104, 7), (108, 2)]
        ]
        self.assertEqual(peak(rows[:2]), 1)
        self.assertEqual(peak(rows), 3)
        for bad in [0, -1, True, 2.5]:
            with self.assertRaises(Error):
                peak([rows[0] | {"elapsed_ns": bad}])


@unittest.skipUnless(
    os.getenv("PRAXIC_PARALLEL") and os.getenv("PRAXIC_POISSON_HANDOFF"),
    "requires a four-mesh trial and five-mesh handoff",
)
class ParallelTest(unittest.TestCase):
    def test_graph_and_concurrency_against_the_five_mesh_handoff(self):
        trial = Path(os.environ["PRAXIC_PARALLEL"])
        checked = verify_local(trial, Path(os.environ["PRAXIC_POISSON_HANDOFF"]))
        self.assertEqual(
            (checked["stages"], checked["edges"], checked["matching_files"]), (34, 60, 24)
        )
        self.assertLessEqual(checked["solver_peak"], checked["command_peak"])
        self.assertLessEqual(checked["command_peak"], checked["effective_jobs"])
        if checked["engine"] == "local" and checked["version"] == "2":
            self.assertLessEqual(checked["command_peak"], checked["peak_jobs"])
            self.assertLessEqual(checked["peak_jobs"], checked["jobs"])
        else:
            self.assertNotIn("peak_jobs", checked)


@unittest.skipUnless(os.getenv("PRAXIC_GROUPED"), "requires a saved native Poisson sweep")
class GroupedTest(unittest.TestCase):
    def test_sweep_has_matching_fields_and_provenance(self):
        root = Path(os.environ["PRAXIC_GROUPED"])
        cases = grouped.reference(Path(os.environ["PRAXIC_POISSON_HANDOFF"]))
        result = grouped.verify(root, cases)
        self.assertEqual(result["native"]["calls"]["MISS"], 29)
        self.assertEqual(result["max_reported_ppb"], max(c["l2_rel_ceil_ppb"] for c in cases))
        for field in ("mesh", "solution", "problem", "solver_result", "diff", "stats"):
            with self.subTest(field=field), self.assertRaises(Error):
                alternate = deepcopy(cases)
                alternate[0]["sha256"][field] = alternate[1]["sha256"][field]
                grouped.verify(root, alternate)
        for field in ("energy_rel", "l2_rel_ceil_ppb", "h_max"):
            with self.subTest(field=field), self.assertRaises(Error):
                grouped.verify(root, [cases[0] | {field: cases[1][field]}, *cases[1:]])

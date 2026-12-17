"""Verify the comparison bridge on real saved measurements without launching anything."""

import json
import os
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from praxic_evidence import dispatch, performance
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.store import METADATA, Error, Store


class ComparisonTest(unittest.TestCase):
    def test_require_the_same_timer_solver_and_measured_environment(self):
        facts = dict.fromkeys(performance.MATCH, "observed")
        sample = {"execution": "first", "fresh": True, "facts": facts}
        second = sample | {"execution": "second"}
        rule = Policy(comparison={"match": list(performance.MATCH), "repetitions": 2})
        self.assertTrue(rule.compare([sample, second])["eligible"])
        for field in performance.MATCH:
            for value in (None, "different"):
                with self.subTest(field=field, value=value):
                    other = second | {"facts": facts | {field: value}}
                    self.assertFalse(rule.compare([sample, other])["eligible"])
        self.assertFalse(rule.compare([sample, sample])["eligible"])
        self.assertFalse(rule.compare([sample, second | {"fresh": False}])["eligible"])


@unittest.skipUnless(os.getenv("PRAXIC_POISSON_MATRIX"), "requires a saved Poisson matrix")
class SavedTimingTest(unittest.TestCase):
    def setUp(self):
        source = Path(os.environ["PRAXIC_POISSON_MATRIX"]) / "parsl/adiak+hwloc+reframe+spack"
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root)
        shutil.copytree(source / ".praxic", self.store.path)
        rows = View(self.store).by_kind["performance_check"]
        self.cold, self.warm = sorted(rows, key=lambda r: not r["passed"])

    def revised(self, record, **updates):
        fields = {k: v for k, v in record.items() if k not in METADATA}
        fields.update(updates)
        links = {key for row in fields["samples"] for key in row.values()}
        return self.store.add("performance_check", record["study"], fields, parents=links)["id"]

    def test_warm_check_names_a_distinct_request_without_a_second_measurement(self):
        self.assertTrue(performance.inspect_check(self.store, self.cold["id"])["eligible"])
        self.assertFalse(performance.inspect_check(self.store, self.warm["id"])["eligible"])
        cold, warm = self.cold["samples"][0], self.warm["samples"][0]
        self.assertEqual(cold["execution"], warm["execution"])
        for field in ("scheduled_step", "request", "manager_run", "measurement"):
            self.assertNotEqual(cold[field], warm[field])
            changed = self.revised(self.warm, samples=[warm | {field: cold[field]}])
            with self.subTest(field=field), self.assertRaises(Error):
                performance.inspect_check(self.store, changed)

    def test_different_duration_eligibility_and_instrumentation_are_rejected(self):
        for check in (self.cold, self.warm):
            report = dispatch.inspect_run(self.store, check["samples"][0]["manager_run"])
            actual = performance.sample(self.store, report)
            self.assertEqual(performance.links([actual]), check["samples"])
            self.assertEqual(
                performance.checked_rows(self.store, [actual]),
                json.loads(self.store.blob(check["input"]))["samples"],
            )
            for altered in (
                actual | {"elapsed_ns": 10},
                actual | {"fresh": not actual["fresh"]},
                actual | {"facts": actual["facts"] | {"instrumentation": "none"}},
            ):
                with self.assertRaises(Error):
                    performance.checked_rows(self.store, [altered])

    def test_saved_verdict_must_match_threshold_target_and_rejection_reasons(self):
        for check in (self.cold, self.warm):
            data = json.loads(self.store.blob(check["output"]))
            for delta in (
                {"reasons": ["unrelated result"]},
                {"reference_seconds": 0.00001},
                {"matched": {"affinity": [999]}},
                {"sample_count": 0},
                {"threshold_seconds": 100.0},
            ):
                replaced = deepcopy(data)
                replaced.update(delta)
                blob = self.store.put_blob(json.dumps(replaced).encode())
                revised = self.revised(check, output=blob)
                with (
                    self.subTest(status=data["status"], delta=delta),
                    self.assertRaises(Error),
                ):
                    performance.inspect_check(self.store, revised)

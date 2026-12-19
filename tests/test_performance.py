"""Verify the comparison bridge on real saved measurements without launching anything."""

import unittest

from praxic_evidence import performance
from praxic_evidence.policy import Policy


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

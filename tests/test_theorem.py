import unittest

from praxic_evidence.store import Error, canonical, digest
from praxic_evidence.theorem import sources

CASE = {
    "estimate": {"id": "0" * 63 + "a", "value": -102},
    "reference": {"id": "f" * 64, "value": -101},
    "reference_error": 1,
    "limit": 3,
    "unit": "°C",
}


class TheoremTest(unittest.TestCase):
    def test_exact_conditional_statement(self):
        challenge, solution = sources([CASE])
        reference = 2**256 - 1
        case = int(digest(canonical(CASE)), 16)
        statement = (
            "theorem calibrate (readout truth : Nat → Int) : "
            f"(readout 10 = -102 → readout {reference} = -101 → "
            f"(readout {reference} - truth {case}).natAbs ≤ 1 → "
            f"(readout 10 - truth {case}).natAbs ≤ 3) :="
        )
        self.assertEqual(" ".join(challenge.split()), statement + " by sorry")
        self.assertIn(statement, " ".join(solution.split()))
        self.assertNotIn("sorry", solution)

    def test_ordered_cases_use_one_lemma(self):
        rows = [CASE | {"limit": n} for n in range(2, 18)]
        challenge, solution = sources(rows)
        self.assertEqual(challenge.count("∧"), 15)
        self.assertEqual(solution.count("theorem boundedReference"), 1)
        self.assertEqual(solution.count("boundedReference hx hr hb (by decide)"), 16)
        self.assertIn(challenge.split("by sorry")[0], solution)
        for n, part in enumerate(challenge.split("∧"), 2):
            self.assertIn(f".natAbs ≤ {n})", part)

    def test_metadata_is_bound_as_data_only(self):
        text = "°C\n#eval IO.println 123"
        row = CASE | {"unit": text}
        generated = sources([row])
        self.assertEqual(generated, sources([dict(reversed(row.items()))]))
        for original, changed in zip(sources([CASE]), generated):
            self.assertNotIn(text, changed)
            self.assertNotEqual(original, changed)
            self.assertIn(str(int(digest(canonical(row)), 16)), changed)

    def test_reject_invalid_inputs(self):
        for rows in (
            [],
            [CASE] * 17,
            [{}],
            [CASE | {"estimate": CASE["estimate"] | {"value": True}}],
            [CASE | {"reference": CASE["reference"] | {"id": "f" * 64 + "\n"}}],
            [CASE | {"reference_error": -1}],
            [CASE | {"limit": "3\n#eval IO.println 123"}],
        ):
            with self.subTest(rows=rows), self.assertRaises(Error):
                sources(rows)

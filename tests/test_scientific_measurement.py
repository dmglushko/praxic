"""Keep calculations on source decimals exact and prohibit implicit floats in records."""

import os
import tempfile
import unittest
from decimal import localcontext
from pathlib import Path

from praxic_evidence.dispatch import Stage
from praxic_evidence.measurements import scaled
from praxic_evidence.science import Science, readout
from praxic_evidence.store import METADATA, Error, parse


class NumericTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.home)
        self.scope = "reported P2"
        self.path = self.home / "data.json"
        self.path.write_bytes(b'{"l2_rel":"0.00016562279374089257","count": 352}')
        self.file = self.g.file_result(source=self.path, text="Assessment", scope=self.scope)
        self.args = {
            "metric": "reported L2 ceiling",
            "unit": "ppb",
            "pointer": "/l2_rel",
            "scale": 10**9,
            "rounding": "ceil",
            "case": "m1",
        }

    def test_external_report_covers_scientific_notation_sign_and_exact_bounds(self):
        with localcontext() as ctx:
            ctx.prec = 2
            data = b'{"a/b":{"~":[-1.000000000000000000001, "3.550e-7", 0.0000001]}}'
            self.assertEqual(scaled(data, "/a~1b/~0/0", 100, "floor"), -101)
            self.assertEqual(scaled(data, "/a~1b/~0/0", 100, "ceil"), -100)
            self.assertEqual(scaled(data, "/a~1b/~0/1", 10**9, "exact"), 355)
            self.assertEqual(scaled(data, "/a~1b/~0/2", 10**7, "exact"), 1)
            self.assertEqual(scaled(b"0.29", "", 100, "exact"), 29)
            self.assertEqual(scaled(b'"-0.00"', "", 10, "exact"), 0)
            with self.assertRaises(Error):
                parse(data)

    def test_reject_ambiguous_values_and_implicit_rounding(self):
        for data in (
            b"null",
            b"false",
            b'{"x":1,"x":1}',
            b"NaN",
            b'"NaN"',
            b"Infinity",
            b"1.00001",
            b"1e100000000",
            b'"1_000"',
            b"[]",
            b"{}",
            b"0x123",
            b'"1e-"',
            b'"\xff"',
        ):
            with self.subTest(data=data), self.assertRaises(Error):
                scaled(data, "", 1, "exact")
        for options in (
            {"pointer": "/missing"},
            {"scale": 0},
            {"scale": True},
            {"scale": 1.5},
            {"rounding": "nearest"},
            {"rounding": "exact"},
            {"unit": ""},
            {"case": ""},
        ):
            with self.subTest(options=options), self.assertRaises(Error):
                self.g.measure(self.file, **(self.args | options))

    def test_reconstruct_and_withdraw(self):
        g = self.g
        self.path.unlink()
        key = g.measure(self.file, **self.args)
        self.assertEqual(g[key]["value"], 165623)
        self.assertEqual(g.status(key)["status"], "available")
        self.assertIn(self.file, g.trace(key)["records"])
        self.assertIn(key, g.impact(self.file)["records"])
        floor = g.measure(self.file, **(self.args | {"rounding": "floor"}))
        self.assertEqual(g[floor]["value"], 165622)
        with self.assertRaisesRegex(Error, "rounding"):
            g.retract(key, reason="Use floor", replacement=floor)
        fields = {k: v for k, v in g[key].items() if k not in METADATA}
        for change in (
            {"value": 0},
            {"rounding": "floor"},
            {"extractor": "custom"},
            {"pointer": "/count"},
            {"sha256": "0" * 64},
            {"scope": "P1"},
        ):
            fake = g.store.add("result", g.study, fields | change, parents=[self.file])
            self.assertEqual(g.status(fake["id"])["status"], "unavailable")
        g.retract(self.file, reason="Wrong configuration")
        self.assertEqual(g.status(key)["status"], "unavailable")
        self.assertEqual(g.status(floor)["status"], "unavailable")

    def test_run_id_identifies_unlabeled_json(self):
        g = self.g
        stage = Stage(
            "copy",
            {
                "name": "copy",
                "argv": ["/bin/cp", "data.json", "out"],
                "inputs": {"data.json": self.file},
                "outputs": ["out"],
            },
        )
        plan = g.plan("Assess", scope=self.scope, cwd=self.home, stages=[stage])
        run = plan.run("first")
        key = plan.result(run, node="copy", output="out", metric="count")
        self.assertEqual(g[key]["case_id"], run)
        self.assertEqual(g[key]["value"], 352)
        output = plan.file(run, node="copy", output="out", text="Raw JSON")
        number = g.measure(output, **self.args)
        self.assertEqual(g[number]["value"], 165623)
        g.retract(plan.id, reason="Incorrect setup")
        for k in (number, key):
            self.assertFalse(g.status(k)["usable"])

    @unittest.skipUnless(os.getenv("PRAXIC_LEAN_TOOLCHAIN"), "requires Lean")
    def test_lean_binds_the_scaled_integer_only(self):
        g = self.g
        val = g.measure(self.file, **self.args)
        target = g.hypothesis(
            "Reported error below the threshold", f"{readout(val)} < 1000000", scope=self.scope
        )
        proof = g.prove(
            target, "by rw [h0]; decide", using=[val], toolchain=os.environ["PRAXIC_LEAN_TOOLCHAIN"]
        )
        self.assertEqual(proof["status"], "accepted")
        g.retract(self.file, reason="Check quadrature")
        self.assertEqual(g.status(target)["status"], "unsupported")

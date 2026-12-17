"""Read-only replay controls, including a rehashed receipt for an invalid proof."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from examples.science.handoff import export
from praxic_evidence.science import Science, _Review, fact, quantity, readout
from praxic_evidence.store import METADATA, Error, canonical, digest


def inventory(root):
    return {
        str(path.relative_to(root)): (digest(path.read_bytes()), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def cli(root, toolchain, key, *args):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            root,
            "--json",
            "science",
            "replay",
            key,
            "--toolchain",
            toolchain,
            *args,
        ],
        capture_output=True,
        check=False,
    )


class ReplayPreflight(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.graph = Science(self.root)
        self.a = self.graph.assume("Assumed", fact("a"), scope="example")
        self.h = self.graph.hypothesis("Proposed", fact("a"), scope="example")

    def test_command_free_queries_and_no_submissions(self):
        g = self.graph
        before = inventory(self.root)
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            for report in (g.status(self.h), g.trace(self.h), g.impact(self.a)):
                self.assertEqual(report["provenance"], "recorded_receipts")
            audit = g.replay(self.h, toolchain=self.root)
            self.assertEqual(audit["provenance"], "no_proofs")
            self.assertEqual(audit["replayed_proofs"], 0)
            self.assertFalse(audit["toolchain_checked"])
            self.assertFalse(audit["live"]["supported"])
            with self.assertRaises(Error):
                g.replay(self.a, toolchain=self.root)
        self.assertEqual(cli(self.root, self.root, self.h, "--require-supported").returncode, 1)
        self.assertEqual(inventory(self.root), before)

    def test_repeated_status_queries_are_pure(self):
        review = _Review(self.graph.store)
        self.assertTrue(review.status(self.a)["usable"])
        review.status(self.h)
        review.require_current(self.h, [self.a])
        self.assertTrue(review.status(self.a)["usable"])
        self.assertEqual(dict(review.changes), {})

    def test_export_requires_a_checked_conclusion_and_the_expected_inventory(self):
        destination = self.root / "handoff"
        pin = self.graph.status(self.h)["snapshot"]
        for key, snapshot in [(self.a, pin), (self.h, pin), (self.h, "0" * 64)]:
            with self.assertRaises(Error):
                export(self.root, key, destination, snapshot=snapshot)
            self.assertFalse(destination.exists())

    def test_wrong_pin_bad_budget_and_incomplete_inventories_abort(self):
        g = self.graph
        snap = g.status(self.h)["snapshot"]
        g.retract(self.a, reason="Withdrawn")
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            for options, code in (
                ({"snapshot": snap}, "snapshot_mismatch"),
                ({"max_proofs": -1}, "replay_budget"),
                ({"timeout": 0}, "invalid_argument"),
            ):
                with self.subTest(options=options), self.assertRaises(Error) as caught:
                    g.replay(self.h, toolchain=self.root, **options)
                self.assertEqual(caught.exception.code, code)
            (g.store.path / "records" / f"{self.a}.json").unlink()
            with self.assertRaises(Error) as caught:
                g.replay(self.h, toolchain=self.root)
            self.assertEqual(caught.exception.code, "corrupt")
        run = cli(self.root, self.root, self.h, "--snapshot", snap)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(json.loads(run.stderr)["error"], "snapshot_mismatch")


@unittest.skipUnless(os.environ.get("PRAXIC_LEAN_TOOLCHAIN"), "optional Lean 4.37.0 replay")
class RealReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.base = Path(directory.name)
        cls.tc = Path(os.environ["PRAXIC_LEAN_TOOLCHAIN"])
        g = Science(cls.base)
        manifest = cls.base / "manifest.json"
        manifest.write_bytes(
            canonical(
                {
                    "provenance": {"engine": "test"},
                    "metrics": [{"case_id": "left", "q": 7}, {"case_id": "right", "q": 7}],
                }
            )
        )
        exp = g.experiment(manifest, text="Two equal observations", scope="data")
        cls.left, cls.right = [g.result(exp, case, "q") for case in ("left", "right")]
        x, y = quantity(cls.left), readout(cls.left)
        cls.old = g.assume("Exact", f"{x} = {y}", scope="data")
        cls.h = g.hypothesis("Bound", f"{x} < 8", scope="data")
        cls.first = g.prove(
            cls.h, "by rw [h0, h1]; decide", using=[cls.old, cls.left], toolchain=cls.tc
        )
        cls.downstream = g.hypothesis(
            "Combined", f"{x} < 8 ∧ {readout(cls.right)} = 7", scope="data"
        )
        cls.second = g.prove(cls.downstream, "⟨h0, h1⟩", using=[cls.h, cls.right], toolchain=cls.tc)
        cls.false = g.hypothesis("Negative control", f"{x} < 7", scope="data")
        cls.rejected = g.prove(
            cls.false, "by rw [h0, h1]; decide", using=[cls.old, cls.left], toolchain=cls.tc
        )
        cls.upper = g.assume("Upper", f"{x} ≤ {y}", scope="data")
        g.retract(cls.old, replacement=cls.upper, reason="Revised premise")
        cls.alternative = g.prove(
            cls.h,
            "Int.lt_of_le_of_lt h0 (by rw [h1]; decide)",
            using=[cls.upper, cls.left],
            toolchain=cls.tc,
        )
        cls.snapshot = g.status(cls.downstream)["snapshot"]

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "copy"
        shutil.copytree(self.base, self.root)
        self.g = Science(self.root)

    def append_receipt(self, submission, donor, *, mutate=None):
        """Keep the original term, solution and binding, but copy a different outcome."""
        fields = {k: deepcopy(v) for k, v in submission.items() if k not in METADATA}
        for key in ("comparator", "status", "diagnostic"):
            fields[key] = deepcopy(donor[key])
        for key in ("solution_sha256", "challenge_sha256"):
            fields["comparator"][key] = submission["comparator"][key]
        if mutate:
            mutate(fields["comparator"])
        return self.g.store.add("science_proof", "audit", fields, parents=[fields["binding"]])

    def test_handoff_includes_history_excludes_logs_and_checks_file_bytes(self):
        destination = self.root.parent / "handoff"
        before = inventory(self.root)
        result = export(self.root, self.downstream, destination, snapshot=self.snapshot)
        self.assertEqual(inventory(self.root), before)
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["snapshot"], self.snapshot)
        copy = Science(destination)
        self.assertEqual(copy.store.ids(), self.g.store.ids())
        self.assertEqual(copy[self.rejected["id"]], self.rejected)
        self.assertEqual(copy.status(self.old)["status"], "superseded")
        self.assertFalse((destination / "manifest.json").exists())
        self.assertEqual((destination / "conclusion.id").read_text().strip(), self.downstream)
        with self.assertRaises(Error):
            export(self.root, self.downstream, destination, snapshot=self.snapshot)
        damaged = self.g.store.path / "blobs" / self.rejected["solution"]
        damaged.unlink()
        damaged.write_bytes(b"damaged")
        with self.assertRaises(Error):
            export(self.root, self.downstream, destination.parent / "bad", snapshot=self.snapshot)
        self.assertFalse((destination.parent / "bad").exists())

    def test_verified_closure_with_withdrawal_and_alternate_is_read_only(self):
        g = self.g
        before = inventory(self.root)
        with patch("subprocess.run", side_effect=AssertionError("implicit Lean run")):
            view = _Review(g.store)
            self.assertTrue(view.status(self.h)["usable"])
            self.assertTrue(view.status(self.downstream)["usable"])
            saved = g.trace(self.downstream, snapshot=self.snapshot)
            self.assertEqual(saved["objects"][self.h]["provenance"], "recorded_receipts")
        run = cli(
            self.root, self.tc, self.downstream, "--snapshot", self.snapshot, "--require-supported"
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        audit = json.loads(run.stdout)
        self.assertTrue(audit["ok"])
        self.assertTrue(audit["pinned"])
        self.assertEqual(audit["provenance"], "fresh_lean_replay")
        self.assertEqual(audit["snapshot"], self.snapshot)
        self.assertEqual(audit["live"]["supports"], [self.second["id"]])
        self.assertEqual(audit["lean_runs"], 3)
        proofs = {p["id"]: p for p in audit["proofs"]}
        for record in (self.first, self.second, self.alternative):
            proof = proofs[record["id"]]
            binding = g[record["binding"]]
            self.assertEqual(proof["target"], binding["target"])
            self.assertEqual(proof["using"], binding["using"])
            self.assertEqual(proof["term"], record["term"])
            self.assertEqual(proof["solution"], record["solution"])
            self.assertEqual(proof["challenge"], binding["challenge"])
            self.assertEqual(proof["outcome"], "confirmed_accepted")
            self.assertTrue(all(v == "success" for v in proof["checks"].values()))
        self.assertEqual(proofs[self.first["id"]]["blocked_by"], [self.old])
        self.assertFalse(proofs[self.first["id"]]["current"])
        self.assertTrue(proofs[self.alternative["id"]]["current"])
        self.assertNotIn(self.rejected["id"], proofs)
        self.assertEqual({a["deduction"] for a in audit["assumptions"]}, {"unchecked"})
        self.assertEqual(inventory(self.root), before)

    def test_one_historical_proof_and_honest_rejection(self):
        before = inventory(self.root)
        old = self.g.replay(self.first["id"], toolchain=self.tc, max_proofs=1)
        self.assertTrue(old["ok"])
        self.assertEqual(old["scope"], "proof")
        self.assertEqual(old["excluded_siblings"], [self.alternative["id"]])
        self.assertEqual(old["live"]["status"], "unsupported")
        self.assertEqual(old["proofs"][0]["outcome"], "confirmed_accepted")
        run = cli(self.root, self.tc, self.false)
        self.assertEqual(run.returncode, 0, run.stderr)
        negative = json.loads(run.stdout)
        self.assertTrue(negative["ok"])
        self.assertEqual(negative["proofs"][0]["outcome"], "confirmed_rejected")
        self.assertEqual(negative["proofs"][0]["checks"]["build_solution"], "failure")
        self.assertFalse(negative["live"]["supported"])
        self.assertEqual(negative["live"]["role"], "Hypothesis")
        self.assertEqual(inventory(self.root), before)

    def test_manufactured_acceptance_cannot_supply_or_mask_live_support(self):
        g = self.g
        binding = g.bind(self.h, using=[])
        actual = g.check(binding, "by decide", toolchain=self.tc)
        self.assertEqual(actual["status"], "rejected")
        forged = self.append_receipt(actual, self.alternative)
        # Both packets refer to the same reconstructed Lean files.
        self.assertIn(forged["id"], g.status(self.h)["supports"])
        mixed = g.replay(self.h, toolchain=self.tc)
        self.assertFalse(mixed["ok"])
        self.assertEqual(mixed["live"]["supports"], [self.alternative["id"]])
        self.assertEqual(mixed["replayed_proofs"], 4)
        self.assertEqual(mixed["lean_runs"], 3)
        g.retract(self.upper, reason="No remaining empirical support")
        self.assertEqual(g.status(self.h)["supports"], [forged["id"]])
        self.assertEqual(g.status(self.downstream)["status"], "supported")
        before = inventory(self.root)
        pin = cli(self.root, self.tc, self.h, "--snapshot", self.snapshot)
        self.assertEqual(pin.returncode, 2)
        self.assertEqual(json.loads(pin.stderr)["error"], "snapshot_mismatch")
        run = cli(self.root, self.tc, self.downstream)
        self.assertEqual(run.returncode, 1, run.stderr)
        audit = json.loads(run.stdout)
        self.assertFalse(audit["ok"])
        self.assertTrue(audit["recorded"]["supported"])
        self.assertFalse(audit["live"]["supported"])
        self.assertEqual(audit["live"]["supports"], [])
        paths = {p["id"]: p for p in audit["proofs"]}
        self.assertEqual(paths[forged["id"]]["outcome"], "changed_outcome")
        self.assertEqual(paths[forged["id"]]["recorded"], "accepted")
        self.assertEqual(paths[forged["id"]]["fresh"], "rejected")
        self.assertEqual(paths[actual["id"]]["outcome"], "confirmed_rejected")
        self.assertEqual(paths[self.second["id"]]["blocked_by"], [self.h])
        self.assertEqual(inventory(self.root), before)

    def test_flipped_rejection_and_changed_judgement_cannot_count(self):
        flipped = self.append_receipt(self.alternative, self.rejected)
        audit = self.g.replay(flipped["id"], toolchain=self.tc)
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["proofs"][0]["fresh"], "accepted")
        self.assertEqual(audit["proofs"][0]["outcome"], "changed_outcome")
        self.assertFalse(audit["live"]["supported"])

        def change(report):
            report["report"]["report"]["check_axioms"]["judgement"] = "failure"

        altered = self.append_receipt(self.rejected, self.rejected, mutate=change)
        audit = self.g.replay(altered["id"], toolchain=self.tc)
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["proofs"][0]["outcome"], "report_mismatch")

    def test_budget_missing_source_and_unavailable_toolchain(self):
        g = self.g
        with self.assertRaises(Error) as caught:
            g.replay(self.downstream, toolchain=self.root, max_proofs=2)
        self.assertEqual(caught.exception.code, "replay_budget")
        with self.assertRaises(Error) as caught:
            g.replay(self.h, toolchain=self.root / "no-such-toolchain")
        self.assertEqual(caught.exception.code, "lean_unavailable")
        (g.store.path / "blobs" / self.alternative["term"]).unlink()
        audit = g.replay(self.alternative["id"], toolchain=self.tc, snapshot=self.snapshot)
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["lean_runs"], 0)
        self.assertEqual(audit["proofs"][0]["outcome"], "unreplayable")
        self.assertFalse(audit["live"]["supported"])

    def test_reject_inventory_drift_before_returning_live_support(self):
        g = self.g
        ids = g.store.ids
        calls = 0

        def concurrent_writer():
            nonlocal calls
            calls += 1
            if calls == 2:
                g.retract(self.upper, reason="Arrived while Lean was running")
            return ids()

        with (
            patch.object(g.store, "ids", side_effect=concurrent_writer),
            self.assertRaises(Error) as caught,
        ):
            g.replay(self.alternative["id"], toolchain=self.tc, snapshot=self.snapshot)
        self.assertEqual(caught.exception.code, "snapshot_mismatch")

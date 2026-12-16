"""Check the solver demo through the public CLI, including its handoff files."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "solver" / "demo.py"


class SolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(TemporaryDirectory())) / "solver"
        command = [sys.executable, "-B", DEMO, cls.root]
        cls.ids = json.loads(subprocess.check_output(command, cwd=ROOT))

    def use(self, name):
        command = [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            self.root,
            "--study",
            self.ids["study"],
            "--json",
            "use",
            self.ids[name],
        ]
        return json.loads(subprocess.check_output(command, cwd=ROOT))

    def check_comparison(self, result):
        # Scheduling noise can change the outcome. Check against the captured integers.
        totals = result["totals_ns"]
        met = totals["baseline"] >= 2 * totals["candidate"]
        self.assertEqual(result["factor"], 2)
        self.assertIs(result["threshold_met"], met)
        self.assertEqual(result["status"], "supported" if met else "refuted", result)

    def test_ten_repetitions_and_one_duplicate_submission(self):
        self.assertEqual(self.ids, json.loads((self.root / "ids.json").read_text()))
        log = json.loads((self.root / "clean-receipts.json").read_text())
        result = self.use("clean")
        self.assertEqual(result["coverage"], "matched")
        self.assertEqual(result["approval_status"], "prespecified_local")
        self.assertEqual(result["freshness"], "fresh")
        self.check_comparison(result)
        attempts = result["attempts"]
        self.assertCountEqual([row["id"] for row in attempts], log["attempts"])
        self.assertIn(self.ids["duplicate_attempt"], log["attempts"])
        self.assertEqual(len({row["execution"] for row in attempts}), 20)
        self.assertCountEqual(
            [(row["case"], row["method"], row["rep"]) for row in attempts],
            [("easy", method, rep) for method in ("baseline", "candidate") for rep in range(1, 11)],
        )

    def test_replay_preserves_content_and_recorded_comparison(self):
        cached = self.use("cached")
        self.assertEqual(cached["scope"], "fresh")
        self.assertEqual(cached["status"], "unknown")
        self.assertEqual(cached["coverage"], "matched")
        self.assertEqual(cached["freshness"], "reused")
        self.assertIn("reused_timing", {issue["code"] for issue in cached["issues"]})
        recorded = self.use("recorded")
        self.assertEqual(recorded["scope"], "recorded")
        self.assertEqual(recorded["freshness"], "reused")
        self.assertEqual(recorded["approval_status"], "post_hoc")
        self.assertEqual(recorded["previous_attempts"], 20)
        self.check_comparison(recorded)
        self.assertEqual(self.use("content")["status"], "supported")

    def test_matched_receipts_do_not_supply_missing_case(self):
        broken = self.use("broken")
        self.assertEqual(broken["coverage"], "matched")
        self.assertEqual(broken["status"], "unknown")
        self.assertIsNone(broken["threshold_met"])
        codes = {issue["code"] for issue in broken["issues"]}
        self.assertIn("missing_slot", codes)
        self.assertIn("reused_timing", codes)

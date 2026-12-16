"""Exercise the runnable example and its public JSON interface in fresh processes."""

import base64
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "calibration" / "demo.py"


def demo(root, *args):
    command = [sys.executable, "-B", DEMO, root, *args]
    return json.loads(subprocess.check_output(command, cwd=ROOT))


def files(root):
    return {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


class CalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = Path(cls.enterClassContext(TemporaryDirectory())) / "calibration"
        cls.ids = demo(cls.fixture)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "copy"
        shutil.copytree(self.fixture, self.root)

    def cli(self, *args, reject=False):
        command = [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            self.root,
            "--study",
            "review",
            "--json",
            *args,
        ]
        result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
        if reject:
            self.assertNotEqual(result.returncode, 0)
            return result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, (args, result.stderr, result.stdout))
        return json.loads(result.stdout)

    def use(self, name, status, at=None):
        args = ["--at", self.ids[at]] if at else []
        result = self.cli("use", self.ids[name], *args)
        self.assertEqual(result["status"], status, result)
        return {arg["id"]: arg for arg in result.get("arguments", [])}

    def test_correction_then_second_reference(self):
        ids = self.ids
        original = self.use("A", "supported", "original")
        self.assertEqual(set(original), {ids["argument_A"]})
        first = original[ids["argument_A"]]
        self.assertEqual(first["bound"], 3)
        self.assertEqual(first["assumption"], ids["assumption"])
        self.assertEqual(first["estimate"]["execution"], ids["execution"])
        self.assertEqual(first["reference"]["id"], ids["reference_A"])
        self.assertEqual(first["reference"]["origin"], "imported")
        self.use("decision", "supported", "original")

        corrected = self.use("A", "open", "intermediate")
        self.assertEqual(corrected[ids["argument_A"]]["bound"], 4)
        self.use("decision", "open", "intermediate")
        self.assertEqual(self.use("B", "supported")[ids["argument_B"]]["bound"], 2)
        self.use("count", "supported")

        self.check_alternative()

    def check_alternative(self):
        for at, bound in (("both", 4), (None, 5)):
            args = self.use("A", "supported", at)
            first = args[self.ids["argument_A"]]
            second = args[self.ids["second_argument"]]
            self.assertEqual((first["status"], first["bound"]), ("open", bound))
            self.assertEqual((second["status"], second["bound"]), ("supported", 2))
            self.assertEqual(second["reference"]["id"], self.ids["alternate"])
            self.assertEqual(second["assumption"], self.ids["alternate_assumption"])
            self.use("decision", "supported", at)

    def test_alternate_first_never_loses_support_and_reads_never_execute(self):
        self.root = self.root.parent / "alternate first"
        self.ids = ids = demo(self.root, "--alternate-first")
        script = self.root / "generator.py"
        script.write_text("from pathlib import Path\nPath(__file__).with_suffix('.ran').touch()\n")
        before = files(self.root)
        for at in ("original", "intermediate", "final"):
            self.use("decision", "supported", at)
        self.check_alternative()
        self.cli("show", ids["original"])
        self.cli("trace", ids["decision"])
        self.cli("impact", ids["correction"])
        self.assertEqual(files(self.root), before)

    def test_trace_and_impact_find_an_unlinked_correction(self):
        ids = self.ids
        trace = self.cli("trace", ids["decision"])["records"]
        for key in (
            "A",
            "B",
            "assumption",
            "reference_A",
            "alternate",
            "correction",
            "challenge",
            "estimate_A",
            "stdout",
            "execution",
            "request",
        ):
            self.assertIn(ids[key], trace, key)
        self.assertNotIn(ids["count"], trace)
        affected = self.cli("impact", ids["correction"])["claims"]
        self.assertEqual(
            {row["id"]: row["status"] for row in affected},
            {ids["A"]: "supported", ids["decision"]: "supported"},
        )

    def test_follow_exact_code_version_to_every_study_after_source_change(self):
        ids = self.ids
        script = self.root / "generator.py"
        original = script.read_bytes()
        script.write_text("raise SystemExit('changed')\n")
        before = files(self.root)
        trace = self.cli("trace", ids["decision"], "--files")
        (code,) = [f for f in trace["files"] if f["role"] == "code"]
        self.assertEqual(code["storage"], "present")
        self.assertEqual(code["record"], ids["request"])
        (executable,) = [f for f in trace["files"] if f["role"] == "executable"]
        self.assertEqual(executable["storage"], "digest_only")
        self.assertEqual(
            base64.b64decode(self.cli("read", "--blob", code["digest"])["base64"]), original
        )
        impact = self.cli("impact", "--digest", code["digest"])
        self.assertEqual([m["record"] for m in impact["matches"]], [ids["request"]])
        self.assertEqual(
            {row["id"] for row in impact["claims"]},
            {ids["decision"], ids["A"], ids["B"], ids["count"]},
        )
        self.assertEqual(impact["missing_blobs"], [])
        self.assertEqual(files(self.root), before)

    def test_saved_verdict_list_and_missing_blob_are_distinct_from_missing_records(self):
        ids = self.ids
        saved = self.cli("list", "--kind", "verdict")["records"]
        final = next(row for row in saved if row["id"] == ids["final"])
        self.assertEqual((final["claim"], final["status"]), (ids["decision"], "supported"))
        sha = self.cli("show", ids["alternate_artifact"])["blob"]
        (self.root / ".praxic" / "blobs" / sha).unlink()
        trace = self.cli("trace", ids["decision"], "--files")
        self.assertEqual(trace["missing"], [])
        self.assertEqual(trace["missing_blobs"], [sha])
        self.assertEqual(
            [r["record"] for r in trace["files"] if r["storage"] == "missing"],
            [ids["alternate_artifact"]],
        )
        self.assertEqual(self.cli("impact", ids["correction"])["missing_blobs"], [sha])
        self.assertEqual(self.cli("impact", "--digest", sha)["missing_blobs"], [sha])
        self.assertEqual(self.cli("trace", ids["B"])["missing_blobs"], [])
        self.assertIn("not_found", self.cli("read", "--blob", sha, reject=True))
        self.assertIn(
            "not_found", self.cli("impact", "--digest", sha, "--at", ids["original"], reject=True)
        )

    def test_future_only_correction_leaves_past_measurements_alone(self):
        future = self.cli(
            "audit",
            "--subject",
            "primary",
            "--case",
            "B",
            "--unit",
            "u",
            "--bound",
            "99",
            "--since",
            "2026-03-02",
            "--reason",
            "New batch",
        )
        self.assertEqual(self.cli("impact", future["id"])["claims"], [])
        self.assertEqual(self.use("B", "supported")[self.ids["argument_B"]]["bound"], 2)
        self.use("decision", "supported")

    def test_wrong_transcription_of_intact_output(self):
        before = files(self.root)
        error = self.cli(
            "measure",
            "--subject",
            "estimate",
            "--case",
            "A",
            "--unit",
            "u",
            "--date",
            "2026-03-01",
            "--artifact",
            self.ids["stdout"],
            "--pointer",
            "/A",
            "--value",
            "101",
            reject=True,
        )
        self.assertIn("101", error)
        self.assertIn("102", error)
        self.assertEqual(files(self.root), before)

    def test_corruption_limits_rechecking_but_preserves_saved_assessments(self):
        ids = self.ids
        saved = self.cli("show", ids["final"])
        self.assertEqual(saved["assessment"]["status"], "supported")
        digest = self.cli("show", ids["alternate_artifact"])["blob"]
        blob = self.root / ".praxic" / "blobs" / digest
        blob.unlink()
        # A different encoding still parses to 101. Re-extraction alone would pass.
        blob.write_bytes(b'{"A":101}\n')
        args = self.use("A", "unknown")
        self.assertEqual(args[ids["argument_A"]]["status"], "open")
        second = args[ids["second_argument"]]
        self.assertEqual(second["status"], "unknown")
        self.assertEqual(second["integrity"], "corrupt")
        self.assertIn(digest, second["issues"][0]["message"])
        self.use("decision", "unknown")
        self.use("decision", "supported", "original")
        self.use("count", "supported")
        self.use("B", "supported")

        blob.unlink()
        self.use("decision", "unknown", "final")
        self.assertEqual(self.cli("show", ids["final"]), saved)

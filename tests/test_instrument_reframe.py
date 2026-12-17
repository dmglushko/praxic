import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence.instruments import reframe

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples/instruments/reframe"
PYTHON = os.environ.get("PRAXIC_REFRAME_PYTHON")


def example(name="single"):
    return json.loads((EXAMPLES / f"{name}.json").read_bytes())


class PolicyTest(unittest.TestCase):
    def test_exact_cardinality_and_fresh_distinct_ids(self):
        data = example()
        (row,) = data["samples"]
        second = row | {"id": "p2-run-2"}
        self.assertEqual(reframe._problems([row, second], data["match"], 2), [])
        for rows, count, reason in [
            ([], 1, "Expected 1"),
            ([row], 2, "Expected 2"),
            ([row, second], 1, "Expected 1"),
            ([row, row], 2, "Duplicate"),
            ([None], 1, "object"),
            ([row | {"fresh": 1}], 1, "fresh"),
            ([row | {"fresh": "true"}], 1, "fresh"),
            ([row | {"fresh": False}], 1, "fresh"),
            ([row | {"cached": True}], 1, "uncached"),
            ([row | {"cache_hit": True}], 1, "uncached"),
            ([row | {"reused": True}], 1, "uncached"),
        ]:
            with self.subTest(rows=rows, count=count):
                problems = reframe._problems(rows, data["match"], count)
                self.assertIn(reason, " ".join(problems))

    def test_missing_and_invalid_observations(self):
        data = example()
        (row,) = data["samples"]
        for key in row:
            without = row.copy()
            del without[key]
            with self.subTest(missing=key):
                self.assertIn(key, " ".join(reframe._problems([without], data["match"], 1)))
        for key, values in {
            "id": ["", " ", "name ", 1, ["name"]],
            "seconds": [None, "0.5", True, 0, -0.5, 10**400],
            "cpu_model": [None, " ", 0, {}],
            "affinity": [[], [0, 0], [False], [-1], [1.0], [[0]], "0"],
            "threads": [0, True, 1.0, "1"],
            "degree": [None, -1, False, "2"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    problems = reframe._problems([row | {key: value}], data["match"], 1)
                    self.assertIn(key, " ".join(problems))

    def test_only_selected_metadata_must_match(self):
        data = example("hardware")
        first, second = data["samples"]
        changes = {"cpu_model": "different", "affinity": [1], "threads": 2, "degree": 1}
        for key, value in changes.items():
            with self.subTest(key=key):
                rows = [first, second | {key: value}]
                self.assertIn(
                    f"mismatched {key}", " ".join(reframe._problems(rows, data["match"], 2))
                )
                other_fields = [field for field in data["match"] if field != key]
                self.assertEqual(reframe._problems(rows, other_fields, 2), [])
        rows = [first | {"config": {"k": True}}, second | {"config": {"k": 1}}]
        self.assertTrue(reframe._problems(rows, ["config"], 2))
        self.assertFalse(reframe._problems(rows, data["match"], 2))

    def test_invalid_requests(self):
        for raw in (b'{"fresh":false,"fresh":true}', b"NaN", b"Infinity", b"1e500"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                reframe._parse(raw)
        for key, values in {
            "samples": [None, {}],
            "match": [[], ["id"], [None], ["degree", "degree"], "degree"],
            "repetitions": [0, -1, 1.0, False],
            "reference_seconds": [0, "1", True, None, -1],
            "tolerance": [None, -0.5, True, "0"],
            "unexpected": [1],
            "references": [[{"when": {"cpu_model": "also a flat reference"}}]],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    reframe._policy(example() | {key: value})
        with self.assertRaises(ValueError):
            reframe._policy(example() | {"reference_seconds": 1e308, "tolerance": 1})

    def test_references_are_unambiguous_and_measurable(self):
        data = example("hardware")
        row = data["references"][0]
        for refs in [
            [],
            [row, row],
            [row, row | {"when": {"degree": 1}}],
            [row | {"when": {}}],
            [row | {"when": {"threads": True}}],
            [row | {"when": {"unmatched": 1}}],
            [row | {"reference_seconds": 0}],
        ]:
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                reframe._policy(data | {"references": refs})


class CommandTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="reframe test $ ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source data.json"
        self.output = self.root / "result.json"

    def invoke(self, *python, out=None):
        return subprocess.run(
            [
                *python,
                "-B",
                "-m",
                "praxic_evidence.instruments.reframe",
                self.source,
                out or self.output,
            ],
            check=False,
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=90,
            env={
                **os.environ,
                "PYTHONPATH": str(ROOT),
                "RFM_CONFIG_FILES": "missing.py",
                "RFM_SYSTEM": "wrong",
                "RFM_SKIP_PERFORMANCE_CHECK": "1",
            },
        )

    def test_cli_errors_do_not_publish_a_verdict(self):
        # -S also exercises an interpreter without the optional distribution.
        for raw, reason in [
            (b"[]", "samples"),
            (b"{", "Expecting"),
            (json.dumps(example()).encode(), "reframe-hpc"),
        ]:
            with self.subTest(raw=raw):
                self.source.write_bytes(raw)
                proc = self.invoke(sys.executable, "-S")
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(reason, proc.stderr)
                self.assertFalse(self.output.exists())
        original = self.source.read_bytes()
        proc = self.invoke(sys.executable, "-S", out=self.source)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("different files", proc.stderr)
        self.assertEqual(self.source.read_bytes(), original)

    def check_request(self, data):
        self.source.write_text(json.dumps(data), encoding="utf-8")
        proc = self.invoke(PYTHON)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(self.output.read_bytes())
        self.assertEqual(
            result["input_sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest()
        )
        self.assertEqual(result["version"], "4.11.0")
        return result

    def native_case(self, result):
        path = Path(result["report"])
        self.assertEqual(path.parent, self.root)
        raw = path.read_bytes()
        self.assertEqual(result["report_sha256"], hashlib.sha256(raw).hexdigest())
        report = json.loads(raw)
        self.assertEqual(report["session_info"]["version"], result["version"])
        (run,) = report["runs"]
        (case,) = run["testcases"]
        self.assertEqual(case["scheduler"], "local")
        self.assertEqual(case["input_sha256"], result["input_sha256"])
        self.assertEqual(case["saved_target"], reframe._target(result["target"]))
        self.assertEqual(case["result"], result["status"])
        return case

    @unittest.skipUnless(PYTHON, "Set PRAXIC_REFRAME_PYTHON for real ReFrame tests")
    def test_real_flat_reference_and_repeated_cli(self):
        data = example()
        data["samples"][0]["id"] = "$(touch SHOULD_NOT_EXIST) ' α"
        result = self.check_request(data)
        self.assertIs(result["passed"], True)
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["threshold_seconds"], 0.375)
        self.assertEqual(result["reframe_exit_code"], 0)
        case = self.native_case(result)
        self.assertEqual(case["perfvalues"], {"solve_1": [0.11, 0.25, None, 0.5, "s", "pass"]})
        self.assertEqual(result["observed"][0]["id"], data["samples"][0]["id"])
        repeat = self.check_request(data)
        self.assertNotEqual(repeat["report"], result["report"])
        self.assertEqual(self.native_case(repeat)["perfvalues"], case["perfvalues"])
        self.assertEqual(self.native_case(result), case)
        self.assertFalse((self.root / "SHOULD_NOT_EXIST").exists())

    @unittest.skipUnless(PYTHON, "Set PRAXIC_REFRAME_PYTHON for real ReFrame tests")
    def test_real_target_selection_every_sample_and_inclusive_upper_bound(self):
        data = example("hardware")
        result = self.check_request(data)
        self.assertIs(result["passed"], False)
        self.assertEqual(result["reframe_exit_code"], 4)
        self.assertIn("solve_2", result["reasons"][0])
        self.assertEqual([o["passed"] for o in result["observed"]], [True, False])
        case = self.native_case(result)
        self.assertEqual(case["fail_phase"], "performance")
        self.assertEqual(
            case["perfvalues"],
            {
                "solve_1": [0.375, 0.25, None, 0.5, "s", "pass"],
                "solve_2": [0.5, 0.25, None, 0.5, "s", "fail"],
            },
        )
        for row in data["samples"]:
            row["cpu_model"] = "Example CPU B"
        data["samples"][1]["affinity"] = [5]
        data["match"].remove("affinity")
        result = self.check_request(data)
        self.assertIs(result["passed"], True)
        self.assertEqual(result["threshold_seconds"], 0.5)
        case = self.native_case(result)
        self.assertEqual(case["perfvalues"]["solve_2"], [0.5, 0.5, None, 0, "s", "pass"])

    @unittest.skipUnless(PYTHON, "Set PRAXIC_REFRAME_PYTHON for real ReFrame tests")
    def test_one_slow_solve_fails_even_with_a_fast_mean(self):
        data = example()
        over = math.nextafter(0.375, math.inf)
        data["samples"].append(data["samples"][0] | {"id": "p2-run-2", "seconds": over})
        result = self.check_request(data | {"repetitions": 2})
        self.assertIs(result["passed"], False)
        self.assertEqual(
            self.native_case(result)["perfvalues"]["solve_2"], [over, 0.25, None, 0.5, "s", "fail"]
        )

    @unittest.skipUnless(PYTHON, "Set PRAXIC_REFRAME_PYTHON for real ReFrame tests")
    def test_native_sanity_failure_is_a_tool_error(self):
        # Exercise the native check with a deliberately truncated staging file.
        command = """
from praxic_evidence.instruments.reframe import _run
_run([{"seconds": 0.1}], {"repetitions": 2, "target": "abc",
                         "input_sha256": "def", "references": {"abc": [1.0, 0.0]}})
"""
        proc = subprocess.run(
            [PYTHON, "-B", "-c", command],
            check=False,
            cwd=self.root,
            timeout=90,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ReFrame did not complete (exit 3)", proc.stderr)

    @unittest.skipUnless(PYTHON, "Set PRAXIC_REFRAME_PYTHON for real ReFrame tests")
    def test_ineligible_evidence_never_launches_a_check(self):
        data = example("hardware")
        first, second = data["samples"]
        for rows, reason in [
            ([], "Expected 2"),
            ([first, first], "Duplicate"),
            ([first, second | {"fresh": False}], "uncached"),
            ([first, second | {"seconds": None}], "seconds"),
            ([first, second | {"affinity": [1]}], "mismatched affinity"),
            ([first, second | {"cpu_model": ""}], "invalid cpu_model"),
            ([row | {"cpu_model": ".*"} for row in data["samples"]], "No reference"),
        ]:
            with self.subTest(reason=reason):
                result = self.check_request(data | {"samples": rows})
                self.assertIs(result["passed"], False)
                self.assertEqual(result["status"], "ineligible")
                self.assertIn(reason, " ".join(result["reasons"]))
                self.assertEqual(result["observed"], [])
                self.assertIsNone(result["report"])
                self.assertIsNone(result["reframe_exit_code"])
        self.assertEqual(list(self.root.glob("reframe-*.json")), [])

    @unittest.skipUnless(PYTHON, "Set PRAXIC_REFRAME_PYTHON for real ReFrame tests")
    def test_incomplete_or_contradictory_native_report_is_a_tool_error(self):
        data = example()
        result = self.check_request(data)
        report = json.loads(Path(result["report"]).read_bytes())
        case = report["runs"][0]["testcases"][0]
        _, refs = reframe._policy(data)
        policy = {
            "target": case["saved_target"],
            "references": refs,
            "input_sha256": result["input_sha256"],
        }
        for changes in [
            {"perfvalues": {}},
            {"saved_target": "wrong"},
            {"input_sha256": "wrong"},
            {"perfvalues": {"solve_1": [0.11, 100, None, 0.5, "s", "pass"]}},
            {"result": "fail"},
            {"job_exitcode": 1},
            {"strict_check": False},
        ]:
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                report["runs"][0]["testcases"] = [case | changes]
                reframe._observations(report, 0, data["samples"], policy, result["version"])

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import comparator
from praxic_evidence.store import Error, canonical, digest

CHALLENGE = "theorem calibrate (x : Nat) : x = x := by sorry\n"
SOLUTION = "theorem calibrate (x : Nat) : x = x := by rfl\n"


def report():
    def success():
        return {"judgement": "success", "output": {"str": {"string": ""}}}

    return {
        "version": "0.1.0",
        "sandboxed": True,
        "judgement": "accepted",
        "report": {
            "config": {
                "challenge_module": "Challenge",
                "solution_module": "Solution",
                "theorem_names": ["calibrate"],
                "definition_names": [],
                "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
            },
            "kernel_reports": {
                k: success()
                for k in (
                    "Lean default",
                    "Lean paranoid",
                    "nanoda",
                    "lean4lean",
                    "con-leche",
                    "con-ron",
                )
            },
            "build_challenge": success(),
            "build_solution": success(),
            "export_challenge": success(),
            "export_solution": success(),
            "resolve_dependencies": success(),
            "check_axioms": success(),
            "compare_statements": success(),
        },
    }


@patch("os.getuid", return_value=1000)
@patch("os.geteuid", return_value=1000)
class ComparatorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.toolchain = Path(tmp.name)

    def verify(self):
        return comparator.verify(self.toolchain, CHALLENGE, SOLUTION)

    def test_isolated_invocation_and_record(self, *_):
        dirs = []

        def fake(command, *, cwd, env, stdout, stdin, timeout, **_):
            self.assertEqual(stdin, subprocess.DEVNULL)
            self.assertEqual(env["LEAN_NUM_THREADS"], "2")
            self.assertEqual(env["COMPARATOR_BWRAP"], "/usr/bin/bwrap")
            self.assertNotIn("LEAN_PATH", env)
            self.assertIn("--unshare-all", command)
            self.assertNotIn("--share-net", command)
            self.assertNotIn("--bind", command)
            self.assertNotIn("--inadvisably-no-sandbox", command)
            self.assertTrue(0 < timeout <= 90)
            if command[-1] == "--version":
                stdout.write(comparator._VERSION)
            else:
                dirs.append(cwd)
                self.assertEqual(
                    command[-4:], ["/lean/bin/lake", "comparator", "--json", "--paranoid"]
                )
                self.assertFalse((cwd / ".lake").exists())
                self.assertEqual((cwd / "Solution.lean").read_bytes(), SOLUTION.encode())
                stdout.write(canonical(report()))
            return subprocess.CompletedProcess(command, 0)

        with (
            patch.dict(os.environ, {"COMPARATOR_BWRAP": "bad", "LEAN_PATH": "bad"}),
            patch("subprocess.run", side_effect=fake),
        ):
            result = self.verify()
            self.assertEqual(result, self.verify())
        self.assertNotEqual(dirs[0], dirs[1])
        self.assertFalse(any(path.exists() for path in dirs))
        self.assertEqual(result["solution_sha256"], digest(SOLUTION.encode()))
        self.assertEqual(result["challenge_sha256"], digest(CHALLENGE.encode()))
        self.assertTrue(comparator.valid_result(result))
        for field in result.keys() - {"diagnostic"}:
            with self.subTest(field):
                self.assertFalse(comparator.valid_result(result | {field: None}))
        result["report"]["report"]["kernel_reports"]["nanoda"]["judgement"] = "skipped"
        self.assertFalse(comparator.valid_result(result))

    def test_fail_closed(self, *_):
        unsafe, wrong, incomplete, failed = (report() for _ in range(4))
        unsafe["sandboxed"] = False
        wrong["report"]["config"]["permitted_axioms"].append("sorryAx")
        del incomplete["report"]["kernel_reports"]["Lean default"]
        failed["report"]["check_axioms"]["judgement"] = "failure"
        for response in (
            (0, canonical(unsafe)),
            (0, canonical(wrong)),
            (0, canonical(incomplete)),
            (0, canonical(failed)),
            (1, canonical(report())),
            (0, b"{}"),
            (0, b"not-json"),
        ):
            with (
                self.subTest(response),
                patch.object(comparator, "_run", side_effect=[(0, comparator._VERSION), response]),
                self.assertRaises(Error),
            ):
                self.verify()

    def test_no_retry_after_preflight_error(self, *_):
        for failure in (FileNotFoundError("bwrap"), subprocess.TimeoutExpired("bwrap", 90)):
            with patch("subprocess.run", side_effect=failure) as run, self.assertRaises(Error):
                self.verify()
            run.assert_called_once()
        with patch.object(comparator, "_run", return_value=(0, b"wrong version")) as run:
            with self.assertRaisesRegex(Error, "4.37.0"):
                self.verify()
            run.assert_called_once()

    def test_output_limit(self, *_):
        def fake(command, *, stdout, **_):
            stdout.write(b" " * (1 + comparator._LIMIT))
            return subprocess.CompletedProcess(command, 0)

        with patch("subprocess.run", side_effect=fake), self.assertRaisesRegex(Error, "1 MiB"):
            self.verify()


@unittest.skipUnless(os.environ.get("PRAXIC_LEAN_TOOLCHAIN"), "optional Lean 4.37.0 controls")
class RealComparatorTest(unittest.TestCase):
    def test_positive_and_negative_controls(self):
        toolchain = Path(os.environ["PRAXIC_LEAN_TOOLCHAIN"])
        with tempfile.TemporaryDirectory(dir="/tmp") as private:
            probe = f'''#eval show IO Unit from do
  if (← IO.getEnv "PRAXIC_PRIVATE") != none then throw (IO.userError "inherited env")
  if (← System.FilePath.pathExists "{private}") then throw (IO.userError "host visible")
'''
            with patch.dict(os.environ, {"PRAXIC_PRIVATE": "secret", "COMPARATOR_BWRAP": "bad"}):
                result = comparator.verify(toolchain, CHALLENGE, probe + SOLUTION)
        self.assertTrue(comparator.valid_result(result), result)
        for solution, reason in (
            ("theorem calibrate : True := by trivial", "compare_statements"),
            (CHALLENGE, "check_axioms"),
            (
                "axiom forged (x : Nat) : x = x\ntheorem calibrate (x : Nat) : x = x := forged x",
                "check_axioms",
            ),
        ):
            with self.subTest(solution):
                result = comparator.verify(toolchain, CHALLENGE, solution)
                self.assertFalse(result["accepted"])
                self.assertIn(reason, result["diagnostic"])
                self.assertFalse(comparator.valid_result(result))

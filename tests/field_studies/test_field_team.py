"""Exercise the public launcher across independent and merged submissions."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.field_studies import electricity, evaluate, lab, prepare


class TeamStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls._library = root / "electricity"
        electricity.generate(cls._library)
        cls._run_dir = root / "run"
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(prepare.HERE / "prepare.py"),
                "start",
                "electricity",
                str(cls._run_dir),
                "--library",
                str(root),
            ],
            check=True,
            capture_output=True,
        )

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = self._library
        self.run_dir = root / "run"
        shutil.copytree(self._run_dir, self.run_dir)

    def test_both_researchers_inherit_the_launchers_cpu_set(self):
        root = self.run_dir
        cpus = {1, 3, 5, 7, 9}
        for role in ("first", "weather"):
            argv = ["lab.py", "exec", str(root / role), "true"]
            with (
                patch.object(sys, "argv", argv),
                patch.object(lab.os, "sched_getaffinity", return_value=cpus),
                patch.object(lab.os, "sched_setaffinity") as set_affinity,
                patch.object(lab.os, "execvp") as execute,
            ):
                lab.main()
            set_affinity.assert_not_called()
            execute.assert_called_once()
            log = root / "coordinator" / f"exec-audit-{role}.jsonl"
            self.assertEqual(json.loads(log.read_text())["cpus"], sorted(cpus))

    def test_arbiter_checks_do_not_change_researcher_counts(self):
        root = self.run_dir
        argv = ["lab.py", "check", str(root / "first"), "cat", "TASK.md"]
        with patch.object(sys, "argv", argv), patch.object(lab.os, "execvp") as execute:
            lab.main()
        execute.assert_called_once()
        self.assertFalse((root / "coordinator/exec-audit-first.jsonl").exists())
        log = root / "coordinator/check-audit-first.jsonl"
        self.assertEqual(json.loads(log.read_text())["args"], ["cat", "TASK.md"])

    def test_resource_plan_is_private_to_each_first_stage_workspace(self):
        root = self.run_dir
        for role in ("first", "weather"):
            plan = root / "coordinator" / f"resources-{role}.md"
            plan.write_text(role)
        for role in ("first", "weather", "second", "third"):
            cmd = lab.command(root / role, root / "wheels", ["true"])
            if role in ("first", "weather"):
                index = cmd.index("/work/RESOURCES.md")
                plan = root / "coordinator" / f"resources-{role}.md"
                self.assertEqual(cmd[index - 2:index], ["--ro-bind", str(plan)])
            else:
                self.assertNotIn("/work/RESOURCES.md", cmd)

    def test_runtime_defaults(self):
        root = self.run_dir
        cmd = lab.command(root / "first", root / "wheels", ["true"])
        for var in (
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "OMP_NUM_THREADS",
            "LEAN_NUM_THREADS",
        ):
            self.assertNotIn(var, cmd)

    def test_both_forecasts_gate_truth_and_only_merged_work_reaches_c(self):
        root = self.run_dir
        truth = (self.library / "release/truth.csv").read_bytes()
        for stage, role in (("first", "calendar"), ("weather", "weather")):
            work = root / stage
            self.assertIn(f"**{role}**", (work / "TASK.md").read_text())
            self.assertFalse((work / "release").exists())
            for name in ("REPORT.md", "source.bundle"):
                (work / "handoff" / name).write_text(role)
            (work / "handoff/forecast.csv").write_bytes(truth)

        peer = root / "weather/handoff/forecast.csv"
        peer.write_text("bad")
        with self.assertRaisesRegex(ValueError, "header"):
            prepare.follow(root, root / "invalid")
        self.assertFalse((root / "invalid/release").exists())
        peer.write_bytes(truth)
        second = root / "second"
        prepare.follow(root, second)
        self.assertTrue((second / "release/truth.csv").is_file())
        self.assertFalse((second / "release/corrected.csv").exists())
        self.assertIn("/work/peer", lab.command(second, root / "wheels", ["true"]))
        self.assertIn("peer", evaluate.handoff(root))
        peer.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "weather"):
            evaluate.handoff(root)
        peer.write_bytes(truth)
        for name in ("REPORT.md", "merged.bundle", "weather.csv"):
            (second / "handoff" / name).write_bytes(truth)
        calendar = second / "handoff/calendar.csv"
        calendar.write_text("changed")
        with self.assertRaisesRegex(ValueError, "Changed calendar"):
            prepare.follow(root, root / "altered")
        self.assertFalse((root / "altered/release").exists())
        calendar.write_bytes(truth)
        third = root / "third"
        prepare.follow(root, third)
        self.assertTrue((third / "release/corrected.csv").is_file())
        self.assertTrue((third / "inherited/merged.bundle").is_file())
        for name in ("peer", "original"):
            self.assertFalse((third / name).exists())
        self.assertIn("third", evaluate.handoff(root))

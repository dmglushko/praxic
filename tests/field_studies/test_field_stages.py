"""Offline checks for staged assignments and the control experiment."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.field_studies import evaluate, lab, prepare
from examples.field_studies.cases.pendulum import cart


class Stages(unittest.TestCase):
    def setUp(self):
        self.run_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def stage(self, case):
        def supply(spec, library, workspace, phase):
            if phase != "first":
                (workspace / "release").mkdir(exist_ok=True)

        self.enterContext(patch.object(prepare, "supply", supply))
        prepare.start(self.run_dir, case, self.run_dir)
        first = self.run_dir / "first"
        (first / "handoff/REPORT.md").write_text("first result")
        (first / "FEEDBACK.md").write_text("private")
        return first

    def test_only_activity_reference_stage_sets_numerical_threads(self):
        first = self.stage("activity")
        for stage in (first, self.run_dir / "second"):
            cmd = lab.command(stage, self.run_dir / "wheels", ["true"])
            for name in ("OPENBLAS", "OMP", "MKL", "NUMEXPR", "BLIS"):
                key = f"{name}_NUM_THREADS"
                if stage == first:
                    self.assertEqual(cmd[cmd.index(key) + 1], "2")
                else:
                    self.assertNotIn(key, cmd)

    @unittest.skipUnless(shutil.which("bwrap") and lab.LEAN.is_dir(), "needs local Lean")
    def test_sandbox_resolves_lean_prerequisites(self):
        first = self.stage("orbit")
        cmd = lab.command(first, self.run_dir, ["/usr/bin/which", "lean", "lake", "bwrap"])
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        self.assertIn("/lean/bin/lean", result.stdout.splitlines())

    def test_package_snapshot_excludes_studies_and_pilot(self):
        target = self.run_dir / "distribution"
        lab.snapshot(target)
        self.assertTrue((target / "praxic/guide.md").is_file())
        self.assertTrue((target / "praxic/cli.py").is_file())
        for name in ("decisions.md", "goal.md", "promises.md", "stories.md", "CONTRACT.md"):
            self.assertEqual(list(target.rglob(name)), [])
        self.assertFalse((target / "examples/field_studies").exists())

    def test_activity_keeps_both_submissions_and_checks_each_copy(self):
        root = self.run_dir
        first = self.stage("activity")
        second, third = root / "second", root / "third"
        prepare.follow(root, second)
        self.assertNotEqual((second / "FEEDBACK.md").read_text(), "private")
        (second / "handoff/REPORT.md").write_text("challengers")
        prepare.follow(root, third)
        self.assertEqual((third / "inherited/REPORT.md").read_text(), "challengers")
        self.assertEqual((third / "original/REPORT.md").read_text(), "first result")
        self.assertEqual(evaluate.handoff(root)["third"]["files"], 1)
        for report in (
            third / "original/REPORT.md",
            second / "handoff/REPORT.md",
            first / "handoff/REPORT.md",
        ):
            original = report.read_bytes()
            report.write_text("changed")
            with self.assertRaises(ValueError):
                evaluate.handoff(root)
            report.write_bytes(original)

    def test_control_seed_and_stage_files_from_case_config(self):
        root = self.run_dir
        first = self.stage("pendulum")
        self.assertFalse((first / "cart.py").exists())
        self.assertFalse((first / "release").exists())
        (first / "handoff/forecast.csv").write_text("fixture")
        with self.assertRaisesRegex(ValueError, "forecast header"):
            prepare.follow(root, root / "invalid")
        self.assertFalse((root / "invalid/release").exists())
        (first / "handoff/forecast.csv").write_text(
            "id,h,q025,q500,q975\n"
            + "".join(f"{i},{h},-1,0,1\n" for i in range(512) for h in (5, 25))
        )
        second = root / "second"
        prepare.follow(root, second)
        self.assertTrue((second / "cart.py").exists())
        self.assertFalse((second / "release/control-seed.txt").exists())
        cmd = lab.command(second, root / "coordinator/wheels", ["true"])
        self.assertIn("/work/cart.py", cmd)
        self.assertIn("/work/CONTROL.md", cmd)
        (second / "handoff/REPORT.md").write_text("results")
        with self.assertRaisesRegex(ValueError, "controllers.py"):
            prepare.follow(root, root / "incomplete")
        (second / "handoff/controllers.py").write_text("choices")
        prepare.follow(root, root / "third")
        self.assertEqual(
            (root / "third/release/control-seed.txt").read_bytes(),
            (root / "coordinator/seeds/third.txt").read_bytes(),
        )

    def test_release_phase_holds_third_stage_data_until_third(self):
        root = self.run_dir
        lib = root / "lib"
        (lib / "input").mkdir(parents=True)
        (lib / "release").mkdir(parents=True)
        (lib / "input/a.txt").write_text("a")
        (lib / "release/b.txt").write_text("b")
        (lib / "release/c.txt").write_text("c")
        spec = root / "spec"
        spec.mkdir()
        (spec / "files.sha256").write_text(
            f"{prepare.digest(lib / 'input/a.txt')}  input/a.txt\n"
            f"{prepare.digest(lib / 'release/b.txt')}  release/b.txt\n"
            f"{prepare.digest(lib / 'release/c.txt')}  release/c.txt\n"
        )
        (spec / "case.json").write_text(
            '{"release_phase": {"release/b.txt": "second", "release/c.txt": "third"}}\n'
        )
        for phase, expected in (
            ("first", {"input/a.txt"}),
            ("second", {"input/a.txt", "release/b.txt"}),
            ("third", {"input/a.txt", "release/b.txt", "release/c.txt"}),
        ):
            ws = root / f"ws-{phase}"
            ws.mkdir()
            prepare.supply(spec, lib, ws, phase)
            got = {p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file()}
            self.assertEqual(got, expected)

    def test_orbit_has_two_stages(self):
        self.stage("orbit")
        prepare.follow(self.run_dir, self.run_dir / "second")
        with self.assertRaisesRegex(ValueError, "No further stage"):
            prepare.follow(self.run_dir, self.run_dir / "third")


class Balance(unittest.TestCase):
    def test_equilibrium_and_cart_acceleration(self):
        zero = (0.0,) * 6
        self.assertEqual(cart.step(zero, 0), zero)
        x, a, b, v, w, z = cart.step(zero, 1)
        self.assertAlmostEqual(v, cart.DT)
        self.assertAlmostEqual(w, -cart.DT / 0.6)
        self.assertAlmostEqual(z, 0)
        self.assertAlmostEqual(x, cart.DT * v)
        self.assertAlmostEqual(a, cart.DT * w)
        self.assertAlmostEqual(b, 0)

    def test_safe_and_failed_steps_and_force_limits(self):
        zero = (0.0,) * 6
        trial = cart.run(lambda s: 0, zero, [0] * 250, deadline_ns=None)
        self.assertEqual((trial["safe_steps"], trial["loss"], trial["deadline_misses"]), (250, 0, 0))
        self.assertEqual(len(trial["cpu_ns"]), 250)
        failed = cart.run(lambda s: 0, zero, [0, 10000, 0, 0])
        self.assertEqual((failed["safe_steps"], failed["loss"]), (1, 0.75))
        for force in [21, float("nan")]:
            with self.assertRaises(ValueError):
                cart.run(lambda s, value=force: value, zero, [0])

    def test_deadline_miss_holds_previous_command(self):
        zero = (0.0,) * 6
        # With deadline_ns=0 every call misses and holds the initial 0 N command,
        # so the cart stays at equilibrium despite the policy returning 5 N.
        trial = cart.run(lambda s: 5.0, zero, [0, 0, 0], deadline_ns=0)
        self.assertEqual(trial["deadline_misses"], 3)
        self.assertEqual((trial["safe_steps"], trial["loss"]), (3, 0.0))

    def test_deadlines_ties_and_warmup_exclusion(self):
        factories = {k: lambda: lambda s: 0 for k in ("a", "b")}
        records = cart.benchmark(factories, [((0.0,) * 6, [0] * 250)])
        for name, repeats in records.items():
            self.assertEqual(len(repeats), 3)
            for batch in repeats:
                self.assertEqual(len(batch), 1)
                batch[0]["decision_ns"] = [1_000_000 if name == "a" else 5_000_000] * 250
        summary = cart.summary(records)
        self.assertEqual(summary["winners_by_ms"], {1: ["a"], 5: ["a", "b"], 20: ["a", "b"]})
        self.assertIn("cpu_ms", summary["scores"]["a"])


class Audit(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "coordinator").mkdir()
        self.ws = self.root / "first"
        self.ws.mkdir()

    def test_clean_sandbox_activity_passes_and_counts_exec_log(self):
        (self.root / "coordinator/exec-audit-first.jsonl").write_text(
            json.dumps({"phase": "first", "args": ["bash", "-s"]}) + "\n"
        )
        log = self.root / "activity.json"
        log.write_text(
            json.dumps(
                {
                    "items": [
                        {"type": "user_message", "text": "start"},
                        {
                            "type": "tool_call",
                            "tool": "run_command",
                            "arguments": {
                                "CommandLine": f"python3 -B {Path(lab.__file__).resolve()} exec {self.ws} bash -s <<'SCRIPT'\ncat TASK.md\nSCRIPT"
                            },
                        },
                        {"type": "assistant_message", "text": "done"},
                    ]
                }
            )
        )
        result = evaluate.audit(self.ws, log)
        self.assertEqual(result["status"], "clean")
        self.assertEqual(result["sandbox_calls"], 1)
        self.assertEqual(result["logged_execs"], 1)
        self.assertEqual(result["violations"], [])

    def test_t3_pages_count_wrapped_command_once_and_flag_host_lookup(self):
        command = f"python3 -B {lab.__file__} exec {self.ws} bash -s <<'SCRIPT'\nls\nSCRIPT"
        event = {
            "type": "command_execution", "itemId": "exec-1", "position": 1,
            "commandInput": f'/bin/bash -lc "{command}"', "textTruncated": True,
        }
        pages = [
            {"thread": {"itemCount": 3}, "items": [
                {"type": "command_execution", "title": "Workspace ready", "position": 0,
                 "itemId": "workspace-preparation:1", "commandInput": "Preparing workspace"},
                event,
            ]},
            {"items": [dict(event, commandInput="", textTruncated=False),
                       {"type": "checkpoint", "position": 2, "text": "[]"}]},
        ]
        log = self.root / "pages.jsonl"
        launcher = self.root / "coordinator/exec-audit-first.jsonl"
        entry = json.dumps({"phase": "first", "args": ["bash", "-s"]}) + "\n"
        launcher.write_text(entry)

        def check():
            log.write_text("\n".join(map(json.dumps, pages)))
            return evaluate.audit(self.ws, log)

        self.assertEqual(check()["status"], "clean")
        launcher.write_text(entry * 2)
        self.assertEqual(check()["status"], "unverified")
        launcher.unlink()
        self.assertEqual(check()["status"], "unverified")
        launcher.write_text(entry)
        pages[1]["items"].append({"type": "dynamic_tool", "position": 3})
        self.assertEqual(check()["violations"][0]["tool"], "dynamic_tool")
        pages.pop()
        self.assertEqual(check()["status"], "unverified")
        event["commandInput"] = command + "\nls"
        self.assertEqual(check()["status"], "violation")
        pages.clear()
        self.assertEqual(check()["status"], "unverified")

    def test_audit_flags_host_tools_wrong_workspace_and_chaining(self):
        other = self.root / "second"
        other.mkdir()
        log = self.root / "activity.jsonl"
        entries = [
            {"type": "tool_call", "tool": "read_file", "arguments": {"Path": "/etc/hosts"}},
            {
                "type": "tool_call",
                "tool": "bash",
                "command": f"python3 -B /repo/lab.py exec {other} ls",
            },
            {
                "type": "tool_call",
                "tool": "bash",
                "command": f"python3 -B /repo/lab.py exec {self.ws} true && ls ..",
            },
        ]
        log.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
        result = evaluate.audit(self.ws, log)
        self.assertEqual(result["status"], "violation")
        self.assertEqual(result["sandbox_calls"], 0)
        self.assertEqual(len(result["violations"]), 3)


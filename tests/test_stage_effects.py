"""Explain the scope of plan blocking without rerunning the plan."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client as px
from praxic_evidence.store import Store
from tests.cli import run_cli


def copy(name, source, **other):
    return px.Stage(
        name,
        {
            "name": name,
            "argv": ["/bin/cp", "data", "out"],
            "inputs": {"data": source, **other},
            "outputs": ["out"],
        },
    )


def output(name):
    return {"step": name, "output": "out"}


class StageEffects(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = px.open(self.home / "project", study="lab")
        path = self.home / "data"
        path.write_text("same bytes")
        self.july = self.p.capture(path, scope="trial")
        self.january = self.p.capture(path, scope="trial")
        self.assertNotEqual(self.july.artifact.id, self.january.artifact.id)
        self.plan = self.p.plan(
            "Seasonal readings",
            scope="trial",
            cwd=self.home,
            stages=[
                copy("weather", self.july),
                copy("train", output("weather")),
                copy("evaluate", output("weather")),
                copy("january", self.january),
                copy("compare", output("train"), test=output("evaluate"), other=output("january")),
                copy("raw", self.july.artifact),
            ],
            jobs=2,
        )
        self.change = px.Retraction(self.july, reason="bad units", replacement=self.january)

    def test_saved_and_checked_fork_join(self):
        p = self.p
        pin = p.snapshot()
        (effect,) = p.preview_change(self.change, snapshot=pin).stage_effects
        self.assertIsNone(effect.run)
        self.assertEqual(effect.basis, "saved_plan")
        self.assertTrue(effect.plan_blocked)
        self.assertEqual(effect.stages.weather.inputs[0].path, "data")
        self.assertEqual(effect.stages.weather.effect, "direct")
        self.assertEqual(effect.stages.train.effect, "downstream")
        self.assertEqual(effect.stages.evaluate.effect, "downstream")
        self.assertEqual(effect.stages.compare.dependencies, ["evaluate", "january", "train"])
        self.assertEqual(
            effect.stages.compare.path, [self.july.id, "weather", "evaluate", "compare"]
        )
        self.assertEqual(effect.stages.january.effect, "plan_only")
        self.assertEqual(effect.stages.raw.effect, "plan_only")
        self.assertEqual(effect, p.what_if([self.july]).stage_effects[0])
        (reach,) = p.impact(self.july).stage_effects
        self.assertIsNone(reach.plan_blocked)
        self.assertEqual(effect.stages, reach.stages)
        (artifact_effect,) = p.impact(self.january.artifact).stage_effects
        self.assertEqual(artifact_effect.stages.january.effect, "direct")
        self.assertEqual(artifact_effect.stages.weather.effect, "plan_only")
        run = self.plan.run("weather")
        independent = run.file("january", "out")
        self.assertEqual(p.status(independent).status, "available")
        pin = p.snapshot()
        with patch("subprocess.Popen", side_effect=AssertionError):
            preview = p.preview_change(self.change, snapshot=pin)
            (entry,) = preview.stage_effects
            self.assertEqual(entry.basis, "checked_run")
            self.assertEqual(entry.run, run.id)
            self.assertEqual(entry.stages.compare.path, effect.stages.compare.path)
            self.assertIn(independent.id, preview.newly_blocked_interpretations)
            self.assertEqual(p.snapshot(), pin)
            decision = px.Discredit(self.july, reason="bad sensor")
            (global_effect,) = p.preview_change(decision, snapshot=pin).stage_effects
            self.assertEqual(global_effect.stages.january.effect, "plan_only")
            self.assertEqual(global_effect.stages.raw.effect, "direct")
            self.assertEqual(global_effect.stages.compare.effect, "downstream")
        cli = run_cli(
            p.root,
            "--json",
            "preview-change",
            "retract",
            self.july.id,
            "--reason",
            self.change.reason,
            "--replacement",
            self.january.id,
            "--snapshot",
            pin,
        )
        self.assertEqual(json.loads(cli.stdout)["result"]["stage_effects"], [entry])
        p.retract(self.july, reason=self.change.reason, replacement=self.january, snapshot=pin)
        self.assertEqual(p.status(independent).status, "unavailable")
        self.assertEqual(self.plan.preview().stage_effects, [effect])
        self.assertEqual(p.preview_change(self.change, snapshot=p.snapshot()).stage_effects, [])

    def test_missing_receipt_never_proves_independence(self):
        run = self.plan.run("weather")
        store = Store(self.p.root)
        (store.path / "blobs" / store.get(run.id)["native"]).unlink()
        (effect,) = self.p.preview_change(self.change, snapshot=self.p.snapshot()).stage_effects
        self.assertEqual(effect.basis, "saved_plan")
        self.assertTrue(effect.uncertainty)
        self.assertEqual(effect.stages.weather.effect, "direct")
        self.assertEqual(effect.stages.january.effect, "unknown")

    def test_discredit_one_output_not_its_inputs(self):
        run = self.plan.run("weather")
        reading = run.file("weather", "out")
        preview = self.p.preview_change(
            px.Discredit(reading, reason="bad result"), snapshot=self.p.snapshot()
        )
        (effect,) = preview.stage_effects
        self.assertFalse(effect.plan_blocked)
        self.assertEqual(effect.stages.weather.effect, "no_path")
        self.assertEqual(effect.stages.train.effect, "direct")
        self.assertEqual(effect.stages.compare.effect, "downstream")
        self.assertEqual(effect.stages.january.effect, "no_path")

    def test_explicit_plan_withdrawal(self):
        preview = self.p.preview_change(
            px.Retraction(self.plan, reason="wrong design"), snapshot=self.p.snapshot()
        )
        (effect,) = preview.stage_effects
        self.assertEqual({s.effect for s in effect.stages.values()}, {"plan_only"})

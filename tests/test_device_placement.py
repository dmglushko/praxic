"""Device placement, recording, identity and visibility are separate checks."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import capture, dispatch
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science
from praxic_evidence.store import Error, parse

DEVICE = "GPU-12345678-9abc-4def-9012-3456789abcde"
OTHER = "GPU-87654321-9abc-4def-9012-3456789abcde"


def visible(*items):
    return {"cuda": {"visible_uuids": list(items), "devices": [{"uuid": k} for k in items]}}


class PlacementTest(unittest.TestCase):
    def test_device_visibility_requires_full_identifiers_and_never_accepts_env(self):
        for value in (None, "", 0, "0", "gpu", [DEVICE], "GPU-0000", DEVICE + ",0", DEVICE + "\n"):
            with self.subTest(value=value), self.assertRaises(Error):
                Policy(placement={"cuda_device": value})
        for mask in ("", DEVICE, [DEVICE, DEVICE], ["0"], [], {"PATH": "/tmp"}):
            if mask == []:
                self.assertEqual(capture.worker_environment(mask)["CUDA_VISIBLE_DEVICES"], "-1")
            else:
                with self.subTest(mask=mask), self.assertRaises(Error):
                    capture.worker_environment(mask)
        self.assertEqual(capture.worker_environment(), capture.ENVIRONMENT)
        self.assertEqual(
            capture.worker_environment([DEVICE, OTHER]),
            {
                **capture.ENVIRONMENT,
                "CUDA_VISIBLE_DEVICES": DEVICE + "," + OTHER,
            },
        )

    def test_record_or_select_or_both(self):
        facts = visible(DEVICE, OTHER)
        self.assertIsNone(Policy().cuda_devices({}))
        chosen = Policy(placement={"cuda_device": OTHER})
        self.assertEqual(chosen.cuda_devices({}), [OTHER])
        self.assertEqual(Policy(record=["cuda"]).cuda_devices(facts), [DEVICE, OTHER])
        strict = chosen.override(record=["cuda"])
        self.assertEqual(strict.cuda_devices(facts), [OTHER])
        for observed in (
            {},
            visible(),
            visible(DEVICE),
            visible(OTHER, OTHER),
            {
                "cuda": {
                    "visible_uuids": [OTHER],
                    "devices": [{"uuid": DEVICE}],
                }
            },
        ):
            with self.subTest(observed=observed), self.assertRaises(Error):
                strict.cuda_devices(observed)

    def test_no_visible_devices_is_not_a_known_device_for_reuse(self):
        policy = Policy(
            record=["cuda"], reuse={"solve": {"mode": "content", "match": ["cuda.visible_uuids"]}}
        )
        self.assertEqual(policy.cuda_devices(visible()), [])
        self.assertEqual(policy.decision("solve", visible())["cache"], "off")
        self.assertEqual(policy.decision("solve", visible(DEVICE))["cache"], "use")

    def test_manager_cannot_override_an_inherited_mask(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        stage = dispatch.Stage("one", {"name": "one", "argv": ["/usr/bin/true"]})
        plan = Science(home).plan("One", cwd=home, scope="trial", stages=[stage])
        with (
            patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": ""}),
            self.assertRaisesRegex(Error, "inherited CUDA mask"),
        ):
            plan.run("widen", env={"CUDA_VISIBLE_DEVICES": DEVICE})
        with (
            patch.dict(
                os.environ, {"CUDA_VISIBLE_DEVICES": "0", "CUDA_DEVICE_ORDER": "PCI_BUS_ID"}
            ),
            self.assertRaisesRegex(Error, "inherited CUDA mask"),
        ):
            plan.run("renumber", env={"CUDA_DEVICE_ORDER": "FASTEST_FIRST"})


@unittest.skipUnless(os.getenv("PRAXIC_TEST_CUDA") == "1", "requires a visible CUDA device")
class DeviceDispatchTest(unittest.TestCase):
    def setUp(self):
        from praxic_evidence.instruments.cuda import collect

        self.uuid = collect()["visible_uuids"][0]
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.g = Science(self.work / "study")
        (self.work / "show.py").write_text(
            "import json, os\n"
            "with open('readout.json','w') as f:\n"
            "    json.dump({'case_id':'environment','mask':os.getenv('CUDA_VISIBLE_DEVICES')},f)\n"
        )
        self.stage = dispatch.Stage(
            "probe",
            {
                "name": "probe",
                "argv": [sys.executable, "-I", "-B", "-S", "show.py"],
                "code": ["show.py"],
                "outputs": ["readout.json"],
            },
        )
        self.base = Policy(record=[], reuse={"*": {"mode": "content"}})

    def plan(self, policy):
        return self.g.plan(
            "Read the program environment",
            policy=policy,
            scope="test",
            stages=[self.stage],
            cwd=self.work,
        )

    def output(self, plan, name, **kwargs):
        run = plan.run(name, **kwargs)
        node = plan.report(run)["nodes"]["probe"]
        data = plan.file(run, node="probe", output="readout.json", text="Device mask")
        return parse(self.g.read_file(data))["mask"], node

    def test_changing_only_placement_changes_cache_identity_without_recording(self):
        active = self.plan(self.base.override(placement={"cuda_device": self.uuid}))
        mask, first = self.output(active, "selected")
        self.assertEqual(mask, self.uuid)
        self.assertEqual(first["allocation"], {})
        mask, second = self.output(self.plan(self.base), "base")
        self.assertIsNone(mask)
        self.assertNotEqual(first["key"], second["key"])
        self.assertTrue(second["fresh"])
        _, hit = self.output(active, "repeat")
        self.assertTrue(hit["cached"])
        self.assertEqual(first["execution"], hit["execution"])

    def test_command_receives_the_checked_uuid_and_cannot_widen_hidden_mask(self):
        active = self.plan(
            self.base.override(record=["cuda"], placement={"cuda_device": self.uuid})
        )
        mask, node = self.output(active, "declared")
        self.assertEqual(mask, self.uuid)
        self.assertIn(self.uuid, node["allocation"]["cuda"]["visible_uuids"])
        with self.assertRaisesRegex(Error, "exited"):
            active.run("restricted", env={"CUDA_VISIBLE_DEVICES": "-1"})
        recorder = self.plan(self.base.override(record=["cuda"]))
        mask, none = self.output(recorder, "none", env={"CUDA_VISIBLE_DEVICES": "-1"})
        self.assertEqual(mask, "-1")
        self.assertEqual(none["allocation"]["cuda"]["devices"], [])
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected driver probe")):
            key = next(
                entry["runs"][0] for entry in active.history() if entry["name"] == "declared"
            )
            self.assertEqual(active.report(key)["nodes"]["probe"], node)

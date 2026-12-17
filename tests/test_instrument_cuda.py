"""Default tests require neither CUDA nor h5py. Opt in for the real driver and P2 field."""

import io
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from examples.instruments.cuda import demo, field
from praxic_evidence.graph import View
from praxic_evidence.instruments import cuda
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science
from praxic_evidence.store import Error, canonical, parse

_GPU_TEST = os.getenv("PRAXIC_TEST_CUDA") == "1"
_HANDOFF = os.getenv("PRAXIC_CUDA_HANDOFF")
_SOURCE = "3ef90fbe8ad3cf7d118043180a6728d4f8fd5c98d3c67b5ca7561af9fe1410a6"
_ABSENT = "GPU-00000000-0000-0000-0000-000000000000"


class CudaTest(unittest.TestCase):
    def test_refuse_noncanonical_requests_before_discovery(self):
        with patch.object(cuda, "collect", side_effect=AssertionError("unexpected driver probe")):
            for name in (None, 0, "0", "", "GPU-0000", _ABSENT + "\n", _ABSENT + ",0", "MIG-1"):
                with self.subTest(name=name), self.assertRaises(Error) as caught:
                    cuda.select(name)
                self.assertEqual(caught.exception.code, "cuda_placement")

    def test_missing_driver_is_distinct_from_no_visible_devices(self):
        failed = subprocess.CompletedProcess([], 2, b"", b"libcuda.so.1 missing")
        with patch.object(subprocess, "run", return_value=failed), self.assertRaises(Error) as err:
            cuda.collect()
        self.assertEqual(err.exception.code, "cuda_unavailable")
        with (
            patch.object(subprocess, "run", side_effect=OSError()),
            self.assertRaises(Error) as err,
        ):
            cuda.collect()
        self.assertEqual(err.exception.code, "cuda_failed")

    def test_mig_is_refused_without_loading_the_driver(self):
        with (
            patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "MIG-GPU-123/1/1"}),
            self.assertRaisesRegex(Error, "whole GPUs"),
        ):
            cuda.collect()

    def test_explicit_argument_without_a_worker_mask_fails_before_reading_input(self):
        with patch.object(field, "os") as system:
            system.environ = {}
            with self.assertRaisesRegex(ValueError, "requires CUDA placement or recording"):
                field.main(_ABSENT)

    def test_cpu_reference_rejects_copy_truncation_and_one_bit_change(self):
        values = [0.0, -0.5, 1.0]
        expected = struct.pack("<3d", 0.0, 0.25, 1.0)
        self.assertEqual(field.check(values, expected)["nonzero_squares"], 2)
        for data in (struct.pack("<3d", *values), expected[:-1], b"\x01" + expected[1:]):
            with self.assertRaisesRegex(ValueError, "squares differ"):
                field.check(values, data)


@unittest.skipUnless(_GPU_TEST, "set PRAXIC_TEST_CUDA=1 on a CUDA worker")
class InstalledCudaTest(unittest.TestCase):
    def test_real_inventory_and_narrowing(self):
        original = os.environ.get("CUDA_VISIBLE_DEVICES")
        observed = cuda.collect()
        self.assertEqual(parse(canonical(observed)), observed)
        self.assertGreater(observed["driver_version"], 0)
        visible = observed["visible_uuids"]
        self.assertTrue(visible, "Test requires an allocated CUDA GPU")
        self.assertEqual(visible, [d["uuid"] for d in observed["devices"]])
        self.assertEqual(len(set(visible)), len(visible))
        chosen = cuda.select(visible[0])
        device = observed["devices"][0]
        self.assertTrue(device["model"])
        self.assertGreater(device["memory_bytes"], 0)
        major, minor = device["compute_capability"]
        self.assertGreaterEqual(major, 1)
        self.assertGreaterEqual(minor, 0)
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": chosen}):
            self.assertEqual(cuda.collect()["devices"], [device])
            with self.assertRaisesRegex(Error, "not visible"):
                cuda.select(_ABSENT)
        # A previous cuInit or a cached inventory must not defeat a later mask.
        for mask in ("", "-1"):
            with self.subTest(mask=mask), patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": mask}):
                hidden = cuda.collect()
                self.assertEqual((hidden["visible_uuids"], hidden["devices"]), ([], []))
                with self.assertRaisesRegex(Error, "not visible"):
                    cuda.select(chosen)
                self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], mask)
        self.assertEqual(os.environ.get("CUDA_VISIBLE_DEVICES"), original)

    @unittest.skipUnless(_HANDOFF, "set PRAXIC_CUDA_HANDOFF to a copy of the corroborated handoff")
    def test_p2_stage_real_kernel_and_negative_controls(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = shutil.copytree(_HANDOFF, work / "project")
        gpu = cuda.collect()["visible_uuids"][0]
        report = demo.run(project, _SOURCE, gpu, "cuda-check")
        graph = Science(project, study="cuda-p2")
        plan = graph.open_experiment(report["plan"])
        node = plan.report(report["run"])["nodes"]["square"]
        self.assertTrue(report["fresh"])
        self.assertIn(gpu, node["allocation"]["cuda"]["visible_uuids"])
        self.assertEqual(graph[node["request"]]["environment"]["CUDA_VISIBLE_DEVICES"], gpu)
        check = report["check"]
        self.assertEqual(check["context_uuid"], gpu)
        self.assertEqual(check["count"], 2136)
        self.assertEqual(graph[report["result"]]["value"], 1983)
        self.assertEqual(
            check["gpu_sha256"], "1d94f49a9f649143890bf9d21124be43352aceeb3a8c234fecf821b590164fa2"
        )
        values = field.read_field(io.BytesIO(graph.read_file(report["field"])))
        data = graph.read_file(report["squares"])
        self.assertEqual(field.check(values, data)["cpu_sha256"], check["gpu_sha256"])
        with self.assertRaisesRegex(ValueError, "squares differ"):
            field.check(values, bytes([data[0] ^ 1]) + data[1:])
        with patch.object(cuda, "collect", side_effect=AssertionError("unexpected driver probe")):
            trace = graph.trace(report["result"])["records"]
            for key in (_SOURCE, report["field"], plan.id, report["run"], node["worker"]):
                self.assertIn(key, trace)

        resumed = plan.report(plan.run("cuda-check"))["nodes"]["square"]
        self.assertFalse(resumed["fresh"])
        self.assertEqual(resumed["execution"], node["execution"])

        # Allocate the real device but ask the staged program for a different one.
        wrong = graph.plan(
            "Reject a mistaken program UUID.",
            scope=plan.record["scope"],
            cwd=demo.ROOT,
            stages=[demo.stage(report["field"], _ABSENT)],
            policy=Policy(**plan.record["policy"]),
        )
        with self.assertRaises(Error) as err:
            wrong.run("wrong-uuid")
        self.assertEqual(err.exception.code, "manager_failed")
        failures = [
            row
            for row in View(graph.store).by_kind["execution"]
            if row["study"] == "cuda-p2/stage/square" and row["status"] == "failed"
        ]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["outputs"], {})
        self.assertIn(b"only visible CUDA device", graph.store.blob(failures[0]["stderr_blob"]))
        graph.retract(report["field"], reason="Test withdrawal in the disposable copy")
        self.assertEqual(graph.status(report["result"])["status"], "unavailable")

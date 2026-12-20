"""Optional physical CUDA and kernel memory-pressure controls for the native pool."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.instruments import cuda
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Resources, Task, WorkerClass, prepare
from praxic_evidence.store import Store, parse

ROOT = Path(__file__).resolve().parents[1]
KERNEL = """
from pathlib import Path
import json, os, sys
sys.path.insert(0, ".")
from examples.instruments.cuda import field
driver = field._Driver()
mask = os.environ["CUDA_VISIBLE_DEVICES"]
if mask == "-1":
    assert not driver.inventory()["devices"]
    result = {"hidden": True}
else:
    samples = [0.0, -0.5, 1.0, 3.125] * 512
    data, actual, _ = field.square(driver, mask, samples)
    result = dict(field.check(samples, data), uuid=actual)
Path("out").write_text(json.dumps(result))
"""


class NativeHardware(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    @unittest.skipUnless(os.getenv("PRAXIC_TEST_CUDA") == "1", "requires a visible CUDA device")
    def test_driver_order_command_visibility_and_context_agree(self):
        uuid = cuda.collect()["visible_uuids"][0]
        step = {
            "name": "probe",
            "argv": [sys.executable, "-I", "-B", "-S", "-c", KERNEL],
            "code": ["examples/instruments/cuda/field.py", "praxic_evidence/instruments/cuda.py"],
            "outputs": ["out"],
        }
        pool = prepare(
            self.store,
            "device",
            "real",
            [Task("device", step, Resources(gpu=1)), Task("hidden", step)],
            cwd=ROOT,
            directory=self.root / "shared",
            classes=[WorkerClass("gpu", 1, 512, gpu=1)],
            allocation_limit=1,
            policy=Policy(record=["affinity", "cuda"]),
        )
        with patch.dict(
            os.environ, {"CUDA_VISIBLE_DEVICES": uuid, "CUDA_DEVICE_ORDER": "PCI_BUS_ID"}
        ):
            self.assertEqual(pool.run_local()["status"], "succeeded")
        with patch("subprocess.Popen", side_effect=AssertionError("device queried on replay")):
            saved = pool.publish(self.store)
        gpu, cpu = saved["nodes"]["device"], saved["nodes"]["hidden"]
        self.assertEqual(gpu["facts"]["cuda"]["visible_uuids"], [uuid])
        self.assertEqual(cpu["facts"]["cuda"]["devices"], [])
        self.assertEqual(gpu["allocation"]["devices"], [uuid])
        self.assertEqual(
            self.store.get(gpu["request"])["environment"]["CUDA_DEVICE_ORDER"], "PCI_BUS_ID"
        )
        rows = pool.collect()["tasks"]
        result = parse(pool.blob(rows["device"]["outputs"]["out"]))
        self.assertEqual(result["uuid"], uuid)
        self.assertEqual(result["count"], 2048)
        self.assertEqual(result["cpu_sha256"], result["gpu_sha256"])
        self.assertEqual(parse(pool.blob(rows["hidden"]["outputs"]["out"])), {"hidden": True})

    @unittest.skipUnless(os.getenv("PRAXIC_TEST_OOM") == "1", "needs systemd user memory scopes")
    def test_real_cgroup_oom_learns_and_retries_with_a_larger_reservation(self):
        marker = self.root / "first"
        program = (
            "from pathlib import Path\n"
            f"p=Path({str(marker)!r})\n"
            "if not p.exists():\n p.touch()\n data=bytearray(256*1024**2)\n"
            "Path('out').write_text('ok')"
        )
        step = {"name": "solver", "argv": [sys.executable, "-c", program], "outputs": ["out"]}
        pool = prepare(
            self.store,
            "pressure",
            "real",
            [Task("task", step, repeatable=True)],
            cwd=self.root,
            directory=self.root / "shared",
            classes=[WorkerClass("cpu", 1, 192)],
            allocation_limit=1,
            max_attempts=2,
        )
        subprocess.run(
            [
                "systemd-run",
                "--user",
                "--scope",
                "-q",
                "-p",
                "MemoryMax=192M",
                "-p",
                "MemorySwapMax=0",
                "-p",
                "OOMPolicy=continue",
                sys.executable,
                "-B",
                "-m",
                "praxic_evidence",
                "--json",
                "pool",
                "worker",
                str(pool.directory),
                "--class",
                "cpu",
            ],
            cwd=ROOT,
            timeout=60,
            check=True,
            stdout=subprocess.PIPE,
        )
        first, retry = pool.collect()["tasks"]["task"]["attempts"]
        self.assertEqual(first["status"], "oom")
        self.assertTrue(first["result"]["oom"])
        before, after = first["result"]["oom_kills"]
        self.assertGreater(after, before)
        self.assertGreaterEqual(retry["memory"], 2 * first["memory"])
        self.assertEqual(retry["status"], "succeeded")
        report = pool.publish(self.store)
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(len(report["nodes"]["task"]["attempts"]), 2)

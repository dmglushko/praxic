"""Interrupt a live CLI flow, then resume the same run in another process."""

import json
import os
import select
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.capture import read_artifact
from praxic_evidence.graph import View
from praxic_evidence.store import Store

ROOT = Path(__file__).resolve().parents[1]

JOB = """import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
with (root / "launches").open("a") as log:
    print(os.getppid(), os.getpid(), file=log)
deadline = time.monotonic() + 15
while not (root / "release").exists():
    if time.monotonic() >= deadline:
        sys.exit(1)
    time.sleep(0.01)
Path("result").write_bytes(b"finished")
"""


class FlowRecoveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(root)
        self.store.init()
        self.launches = root / "launches"
        self.release = root / "release"
        (root / "job.py").write_text(JOB)
        step = {
            "name": "job",
            "argv": [sys.executable, "job.py", str(root)],
            "code": ["job.py"],
            "outputs": ["result"],
        }
        plan = root / "plan.json"
        plan.write_text(json.dumps({"steps": [step]}))
        cli = [sys.executable, "-B", "-m", "praxic_evidence", "--root", root, "--json"]
        self.command = [*cli, "flow", "run", plan, "--run-id", "interrupted"]
        self.coordinator = self.enterContext(
            subprocess.Popen(
                self.command,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        )
        self.addCleanup(self.coordinator.kill)
        self.addCleanup(self.release.touch)
        deadline = time.monotonic() + 10
        while not (self.launches.exists() and self.launches.stat().st_size):
            if self.coordinator.poll() is not None:
                self.fail(self.coordinator.communicate(timeout=5))
            if time.monotonic() >= deadline:
                self.fail("job did not start")
            time.sleep(0.01)

        self.marker = self.launches.read_text()
        worker_pid, job_pid = map(int, self.marker.split())
        # Pin the processes before verifying the worker so PID reuse cannot redirect a signal.
        self.worker = os.pidfd_open(worker_pid)
        self.addCleanup(os.close, self.worker)
        self.job = os.pidfd_open(job_pid)
        self.addCleanup(os.close, self.job)
        self.staging = Path(f"/proc/{job_pid}/cwd").readlink()
        (worker,) = View(self.store).by_kind["worker"]
        self.assertEqual(worker["pid"], worker_pid)
        self.attempt = worker["attempt"]
        proc = Path("/proc") / str(worker_pid)
        self.assertIn(f"PPid:\t{self.coordinator.pid}", (proc / "status").read_text().splitlines())
        self.assertTrue((proc / "exe").samefile(sys.executable))
        self.assertIn(self.attempt.encode(), (proc / "cmdline").read_bytes().split(b"\0"))
        self.assertIsNone(self.coordinator.poll())

    def resume(self, code):
        result = subprocess.run(
            self.command, cwd=ROOT, capture_output=True, timeout=15, check=False
        )
        self.assertEqual(result.returncode, code, result)
        (step,) = json.loads(result.stdout)["result"]["steps"]
        self.assertEqual(step["attempt"], self.attempt)
        self.assertTrue(step["duplicate"])
        self.assertEqual(self.launches.read_text(), self.marker)
        return step

    def test_coordinator_killed_worker_publishes_original_result(self):
        self.coordinator.kill()
        self.assertEqual(self.coordinator.wait(timeout=5), -signal.SIGKILL)
        self.release.touch()
        self.assertTrue(select.select([self.worker], [], [], 10)[0], "worker did not exit")
        (execution,) = View(self.store).by_kind["execution"]
        self.assertEqual(execution["status"], "succeeded")
        step = self.resume(0)
        self.assertEqual(step["status"], "succeeded")
        self.assertEqual(step["execution"], execution["id"])
        artifact = self.store.get(step["outputs"]["result"])
        self.assertEqual(read_artifact(self.store, artifact), b"finished")

    def test_worker_killed_outcome_stays_unknown(self):
        signal.pidfd_send_signal(self.worker, signal.SIGKILL)
        self.assertTrue(select.select([self.worker], [], [], 10)[0], "worker did not exit")
        self.release.touch()
        self.assertTrue(select.select([self.job], [], [], 10)[0], "job did not exit")
        # SIGKILL bypasses the worker's temporary directory cleanup.
        if self.staging.exists():
            self.assertTrue(self.staging.name.startswith("praxic-step-"))
            self.assertEqual((self.staging / "job.py").read_text(), JOB)
            (self.staging / "job.py").unlink()
            (self.staging / "result").unlink(missing_ok=True)
            self.staging.rmdir()
        stdout, stderr = self.coordinator.communicate(timeout=10)
        self.assertEqual(self.coordinator.returncode, 1, (stdout, stderr))
        self.assertEqual(json.loads(stdout)["causes"][0]["code"], "unknown_outcome")
        (original,) = json.loads(stdout)["result"]["steps"]
        for step in (original, self.resume(1)):
            self.assertEqual(step["status"], "unknown_outcome")
            self.assertEqual(step["attempt"], self.attempt)
            self.assertIsNone(step["execution"])
        self.assertFalse(View(self.store).by_kind["execution"])

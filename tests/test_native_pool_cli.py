"""Public pool entry points including the actual script given to fake Slurm."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.pool import Pool
from tests.cli import cli_process, run_cli

_SBATCH = """
import os, subprocess, sys
from pathlib import Path
options = dict(arg.split('=',1) for arg in sys.argv[1:] if '=' in arg)
job = '412'
root = Path(options['--chdir'])
log = root / options['--output'].replace('%j', job)
env = dict(os.environ, SLURM_JOB_ID=job, SLURM_JOB_NAME=options['--job-name'],
           SLURM_CPUS_PER_TASK=options['--cpus-per-task'], SLURM_MEM_PER_NODE='512')
with log.open('x') as out:
    subprocess.run(['/bin/sh'], input=sys.stdin.read(), text=True, env=env, cwd=root,
                   stdout=out, stderr=subprocess.STDOUT, timeout=30, check=True)
Path(__file__).with_name('account').write_text(
    f"{job}|{options['--job-name']}|COMPLETED|0:0")
print(job)
"""

_SACCT = """
from pathlib import Path
print(Path(__file__).with_name('account').read_text())
"""

_EXPAND = """
from praxic_evidence.pool import Task

def expand(task, outputs):
    assert outputs["answer"] == b"42"
    inputs = {"prior": {"step": task.id, "output": "answer"}}
    yield Task("child", dict(task.step, inputs=inputs))
"""


def _snapshot(folder):
    return {p: p.stat().st_mtime_ns for p in folder.rglob("*")}


class PoolCommands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pool's files ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project, self.spool = self.root / "project", self.root / "shared"
        self.src = self.root / "src"
        self.src.mkdir()
        self.plan = self.src / "plan.json"
        self.config = {
            "run_id": "trial",
            "classes": [{"name": "cpu", "cores": 1, "memory": 512}],
            "allocation_limit": 1,
            "tasks": [
                {
                    "id": "first",
                    "step": {
                        "name": "write",
                        "argv": [sys.executable, "-B", "work.py"],
                        "code": ["work.py"],
                        "outputs": ["answer"],
                    },
                }
            ],
        }
        (self.src / "work.py").write_text(
            "from pathlib import Path\n"
            "p = Path('prior')\n"
            "Path('answer').write_bytes(p.read_bytes()+b'!' if p.exists() else b'42')\n"
        )
        self.assertEqual(run_cli(self.project, "init").returncode, 0)

    def cli(self, *args, code=0):
        proc = run_cli(self.project, "--json", "--study", "trial", "pool", *args)
        self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return json.loads(proc.stderr if code == 2 else proc.stdout)

    def prepare(self):
        self.plan.write_text(json.dumps(self.config))
        return self.cli("prepare", self.plan, self.spool)

    def test_extend_snapshot_and_cancel_without_launch(self):
        self.prepare()
        raised = self.cli("extend", self.spool, "--max-allocations", "9", "--reason", "rerun")
        self.assertEqual(raised["budget"]["max_allocations"], 9)
        early = self.cli("publish", self.spool, "--partial")
        self.assertEqual(early["status"], "partial")
        stopped = self.cli("cancel", self.spool, "--reason", "study ended", "--force")
        self.assertTrue(stopped["cancellation"]["force"])
        self.assertEqual(self.cli("publish", self.spool)["status"], "cancelled")
        self.assertEqual(self.cli("inspect", early["id"]), early)

    def test_invalid_memory_mode_cannot_prepare_a_submission(self):
        self.config["slurm_memory"] = "auto"
        self.plan.write_text(json.dumps(self.config))
        result = self.cli("prepare", self.plan, self.spool, code=2)
        self.assertIn("Invalid Slurm memory mode", str(result))
        self.assertFalse(self.spool.exists())

    def test_class_python_is_used_by_local_workers_and_replayed_offline(self):
        python = self.root / "python for workers"
        python.symlink_to(sys.executable)
        self.config["classes"][0]["python"] = str(python)
        self.prepare()
        with patch.object(Pool, "journal", autospec=True, side_effect=Pool.journal) as opened:
            self.cli("local", self.spool)
        opened.assert_called_once()
        self.assertFalse((self.spool / "slurm").exists())
        report = self.cli("publish", self.spool)
        (worker,) = report["workers"].values()
        self.assertEqual(worker["python"], str(python))
        python.unlink()
        self.assertEqual(self.cli("inspect", report["id"]), report)

    def test_class_python_requires_an_absolute_path(self):
        for invalid in ("python", True, "/x\ny", ""):
            with self.subTest(python=invalid):
                self.config["classes"][0]["python"] = invalid
                self.plan.write_text(json.dumps(self.config))
                error = self.cli("prepare", self.plan, self.spool, code=2)
                self.assertIn("absolute Python path", str(error))

    def test_batch_worker_dynamic_collection_and_offline_publication(self):
        python = self.root / "cluster's python"
        python.symlink_to(sys.executable)
        self.config["classes"][0]["python"] = str(python)
        self.config["tasks"][0]["expand"] = True
        self.config.update(expand="choose.py", policy={"reuse": {"*": {"mode": "content"}}})
        (self.src / "choose.py").write_text(_EXPAND)
        for name, body in (("sbatch", _SBATCH), ("sacct", _SACCT)):
            command = self.root / name
            command.write_text(f"#!{sys.executable}\n" + body)
            command.chmod(0o700)
        saved = self.prepare()
        self.assertEqual(saved["plan"]["launch"], ["cpu"])

        # Only the spool remains at its original path during cluster operations.
        hidden = self.root / "disconnected"
        self.project.rename(hidden)
        self.src.rename(self.root / "offline")
        with (
            patch.dict(os.environ, {"PATH": str(self.root)}, clear=True),
            patch("sqlite3.connect", side_effect=AssertionError("database used during submission")),
            patch.object(Pool, "journal", autospec=True, side_effect=Pool.journal) as opened,
        ):
            report = self.cli("submit", self.spool, "--follow", "--poll-seconds", "0.01")
        opened.assert_called_once()
        self.assertEqual(report["reason"], "complete")
        self.assertEqual(report["status"], "succeeded")
        (job,) = report["jobs"]
        self.assertEqual(job["worker_command"][0], str(python))
        self.assertEqual((job["job_id"], job["completed"]), (412, 2))
        worker = json.loads((self.spool / "slurm/412.log").read_text())
        self.assertEqual(job["worker_tokens"], [worker["worker"]])
        self.assertFalse(self.project.exists())
        self.assertFalse((self.spool / ".praxic").exists())

        expected = self.root / "expected.json"
        expected.write_text('["first","child"]')
        before = _snapshot(self.spool)
        with (
            patch("subprocess.Popen", side_effect=AssertionError("process on read")),
            patch("sqlite3.connect", side_effect=AssertionError("database on read")),
        ):
            self.assertEqual(self.cli("plan", self.spool)["launch"], [])
            self.assertEqual(self.cli("status", self.spool)["slurm"]["jobs"], [job])
            result = self.cli("collect", self.spool, "--expected", expected)
            self.assertEqual(result["tasks"]["first"]["children"], ["child"])
            expected.write_text('["first"]')
            error = self.cli("collect", self.spool, "--expected", expected, code=2)
            self.assertEqual(error["error"], "incomplete_graph")
        self.assertEqual(_snapshot(self.spool), before)

        hidden.rename(self.project)
        published = self.cli("publish", self.spool)
        self.assertEqual(published["submission"], saved["submission"])
        self.spool.rename(self.root / "no-spool")
        before = _snapshot(self.project)
        with patch("subprocess.Popen", side_effect=AssertionError("process on inspection")):
            self.assertEqual(self.cli("inspect", published["id"]), published)
        self.assertEqual(_snapshot(self.project), before)
        artifact = published["nodes"]["child"]["outputs"]["answer"]
        self.assertEqual(cli_process(self.project, "read", artifact).stdout, "42!")

    def test_unknown_task_needs_explicit_retry_before_local_continuation(self):
        marker = self.root / "started"
        (self.src / "work.py").write_text(
            "import os, signal\nfrom pathlib import Path\n"
            f"marker = Path({str(marker)!r})\n"
            "if not marker.exists():\n"
            "    marker.touch()\n"
            "    os.kill(os.getpid(),signal.SIGKILL)\n"
            "Path('answer').write_text('ok')\n"
        )
        self.prepare()
        worker = ["--class", "cpu", "--cpus", str(min(os.sched_getaffinity(0)))]
        proc = cli_process(
            self.project,
            "--json",
            "pool",
            "worker",
            self.spool,
            *worker,
            "--seconds",
            "20",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["failed_attempts"], 1)
        self.assertEqual(self.cli("recover", self.spool)["status"], "unknown_outcome")
        self.assertEqual(self.cli("local", self.spool, code=1)["status"], "unknown_outcome")
        report = self.cli("retry", self.spool, "first", "--reason", "No external effects")
        self.assertEqual(report["statuses"]["first"], "ready")
        self.assertEqual(self.cli("local", self.spool, *worker)["status"], "succeeded")
        history = self.cli("collect", self.spool)["tasks"]["first"]["attempts"]
        self.assertEqual(len(history), 2)

    def test_reconcile_requires_explicit_disposition(self):
        self.prepare()
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("sbatch", 60)):
            report = self.cli("submit", self.spool, code=1)
        held = self.cli("plan", self.spool)
        self.assertEqual(held["launch"], [])
        self.assertEqual(held["remaining_allocations"], 2)
        args = ["reconcile", self.spool, report["unknown"][0], "--reason", "Job never accepted"]
        self.assertEqual(self.cli(*args, code=2)["error"], "usage")
        self.assertEqual(self.cli(*args, "--not-submitted")["state"], "NOT_SUBMITTED")
        self.assertEqual(self.cli("plan", self.spool)["launch"], ["cpu"])

    def test_malformed_plan_fails_before_launch(self):
        self.plan.write_text('{"run_id":"missing"}')
        result = self.cli("prepare", self.plan, self.spool, code=2)
        self.assertEqual(result["error"], "invalid_plan")
        self.assertFalse(self.spool.exists())

    def test_device_assignment_is_verifiable_without_gpu_access(self):
        self.config["classes"][0].update(name="gpu", gpu=1)
        self.config["tasks"][0]["resources"] = {"gpu": 1}
        (self.src / "work.py").write_text(
            "import os\nfrom pathlib import Path\n"
            "Path('answer').write_text(os.environ['CUDA_VISIBLE_DEVICES'])\n"
        )
        self.prepare()
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "2,4"}):
            result = self.cli("local", self.spool, "--class", "gpu", "--devices", "4")
        self.assertEqual(result["status"], "succeeded")
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "-1"}):
            published = self.cli("publish", self.spool)
            saved = self.cli("inspect", published["id"])
        first = saved["nodes"]["first"]
        self.assertEqual(first["allocation"]["devices"], ["4"])
        self.assertEqual(cli_process(self.project, "read", first["outputs"]["answer"]).stdout, "4")

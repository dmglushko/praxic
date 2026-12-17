"""The default suite checks guards. Opt in to real Slurm with PRAXIC_SLURM_ROOT."""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.engines.slurm.client import summarize
from examples.engines.slurm.local import controller_fields

FIXTURE = Path(__file__).resolve().parents[1] / "examples/engines/slurm"
LAUNCH = [sys.executable, "-B", FIXTURE / "local.py"]


class GuardTests(unittest.TestCase):
    def test_bad_arguments_never_launch(self):
        with TemporaryDirectory() as work:
            output = Path(work) / "new"
            for args in (
                [output, "--", "python3"],
                [work, "--", "/bin/true"],
                ["relative", "--", "/bin/true"],
                ["--writable", "relative", output, "--", "/bin/true"],
                [output, "--", "/bin/true"],
            ):
                with self.subTest(args=args):
                    result = subprocess.run(
                        [*LAUNCH, *args],
                        check=False,
                        capture_output=True,
                        timeout=5,
                        env={**os.environ, "PRAXIC_SLURM_ROOT": work},
                    )
                    self.assertEqual(result.returncode, 2)
                    self.assertFalse(output.exists())

    def test_client_refuses_to_contact_host_slurm(self):
        proc = subprocess.run(
            [sys.executable, "-B", FIXTURE / "client.py", "submit", "/bin/true"],
            text=True,
            check=False,
            capture_output=True,
            timeout=5,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("local.py --session", proc.stderr)

    def test_reject_ambiguous_or_unrelated_controller_reply(self):
        receipt = {"cluster": "praxic", "name": "this-run", "job_id": 1}
        for jobs in ([], [receipt, receipt], [{**receipt, "name": "different-run"}]):
            with self.assertRaises(ValueError):
                summarize(receipt, {"errors": [], "jobs": jobs})

    def test_refuse_missing_or_clamped_retention(self):
        for config in ("", "MinJobAge               = 2 sec\n"):
            with self.assertRaisesRegex(ValueError, "MinJobAge"):
                controller_fields(config)


@unittest.skipUnless(os.environ.get("PRAXIC_SLURM_ROOT"), "requires extracted Slurm")
class LocalSlurmTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.output = self.work / "batch %j with spaces"
        self.logs = self.output / "slurm"

    def launch(self, *command, options=(), expected=0):
        proc = subprocess.run(
            [*LAUNCH, *options, self.output, "--", *command],
            timeout=60,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, expected, proc.stderr)
        result = json.loads((self.logs / "result.json").read_text())
        self.assertEqual(json.loads(proc.stdout), result)
        return result

    def test_batch_argv_allocation_and_isolation(self):
        writable = self.work / "manager"
        writable.mkdir()
        program = """
import json, os, socket, sys
from pathlib import Path
Path(sys.argv[1]).write_text('worker output')
print(json.dumps(dict(
    argv=sys.argv[2:], cwd=os.getcwd(), uid=os.getuid(), affinity=sorted(os.sched_getaffinity(0)),
    job_id=int(os.environ["SLURM_JOB_ID"]), net=os.readlink("/proc/self/ns/net"),
    interfaces=[n for _, n in socket.if_nameindex()], libraries=os.getenv("LD_LIBRARY_PATH"),
)))
"""
        args = ["a b", "", "é", "line\nbreak", '";$(touch bad)', "--help", "*", "'"]
        command = ["/usr/bin/python3", "-B", "-c", program, str(writable / "file"), *args]
        result = self.launch(*command, options=("--writable", writable))
        submission = json.loads((self.logs / "submission.json").read_text())
        worker = json.loads((self.logs / "stdout").read_text())
        self.assertEqual(submission["argv"], command)
        self.assertEqual(worker["argv"], args)
        self.assertEqual(worker["uid"], os.getuid())
        self.assertEqual(worker["cwd"], str(self.output))
        self.assertEqual(worker["interfaces"], ["lo"])
        self.assertNotEqual(worker["net"], os.readlink("/proc/self/ns/net"))
        self.assertIsNone(worker["libraries"])
        self.assertFalse((self.output / "bad").exists())
        self.assertEqual((writable / "file").read_text(), "worker output")
        for key in ("job_id", "name", "cluster"):
            self.assertEqual(result[key], submission[key])
        self.assertEqual(worker["job_id"], result["job_id"])
        self.assertEqual(result["job_state"], ["COMPLETED"])
        self.assertEqual(result["batch_host"], "praxic")
        self.assertEqual(result["cpus"], 1)
        self.assertEqual(worker["affinity"], [min(os.sched_getaffinity(0))])

    def test_worker_failure_propagates_exit_code(self):
        result = self.launch("/bin/sh", "-c", "echo failure >&2; exit 23", expected=23)
        self.assertEqual(result["job_state"], ["FAILED"])
        self.assertEqual(result["exit_code"], 23)
        self.assertEqual((self.logs / "stderr").read_text(), "failure\n")

    def test_native_cancellation_propagates_signal(self):
        session = """
slurm-job submit /bin/sh -eu -c 'echo "$SLURM_JOB_ID" >started; exec sleep 120' >submitted
until test -s started; do sleep 0.1; done
scancel "$(cat started)"
slurm-job wait
"""
        result = self.launch("/bin/sh", "-eu", "-c", session, options=("--session",), expected=143)
        self.assertEqual(result["job_state"], ["CANCELLED"])
        self.assertEqual(result["signal"], 15)

    def test_kill_waiter_then_recover_the_live_job(self):
        session = """
slurm-job submit "$@" >submitted
if slurm-job submit /bin/false 2>duplicate; then exit 90; fi
slurm-job wait >first-client &
client=$!
until test -s started; do sleep 0.1; done
kill -KILL "$client"
wait "$client" || test "$?" -eq 137
test ! -e slurm/result.json
slurm-job status >running
touch release
slurm-job wait
slurm-job wait >again
"""
        job = """
echo "$SLURM_JOB_ID" >>started
until test -e release; do sleep 0.1; done
echo recovered >answer
"""
        result = self.launch(
            "/bin/sh",
            "-eu",
            "-c",
            session,
            "session",
            "/bin/sh",
            "-eu",
            "-c",
            job,
            options=("--session",),
        )
        running = json.loads((self.output / "running").read_text())
        self.assertEqual(running["job_state"], ["RUNNING"])
        self.assertIsNone(running["end_time"])
        self.assertIsNone(running["exit_code"])
        self.assertIn("one submission", (self.output / "duplicate").read_text())
        self.assertEqual(result["job_state"], ["COMPLETED"])
        self.assertEqual(result["restart_cnt"], 0)
        for key in ("job_id", "name", "sluid"):
            self.assertTrue(result[key])
            self.assertEqual(running[key], result[key])
        self.assertEqual(json.loads((self.output / "again").read_text()), result)
        self.assertEqual((self.output / "started").read_text(), f"{result['job_id']}\n")
        self.assertEqual((self.output / "answer").read_text(), "recovered\n")

    def test_reattach_after_controller_has_retained_completed_job(self):
        # With the old value the controller reported 2 sec and purged the job
        # before the next client arrived. No waiter writes a local result here.
        session = """
scontrol show config >effective
slurm-job submit /bin/sh -eu -c 'echo "$SLURM_JOB_ID" >> started; echo recovered >answer' >submitted
until test "$(squeue --noheader --states=COMPLETED --format=%T)" = COMPLETED; do sleep 0.25; done
slurm-job status >completed
sleep 15
test ! -e slurm/result.json
date +%s >reattached
slurm-job wait
"""
        result = self.launch("/bin/sh", "-eu", "-c", session, options=("--session",))
        effective = (self.output / "effective").read_text()
        self.assertRegex(effective, r"(?m)^MinJobAge\s*=\s*3600 sec$")
        recorded = (self.logs / "controller.conf").read_text().splitlines()
        self.assertIn("MinJobAge = 3600 sec", recorded)
        self.assertIn(f"SLURM_VERSION = {result['version']}", recorded)
        before = json.loads((self.output / "completed").read_text())
        self.assertEqual(before["job_state"], ["COMPLETED"])
        self.assertTrue(before["sluid"])
        self.assertEqual(result, before)
        self.assertGreaterEqual(
            int((self.output / "reattached").read_text()) - result["end_time"], 15
        )
        self.assertEqual(result["restart_cnt"], 0)
        self.assertEqual((self.output / "started").read_text(), f"{result['job_id']}\n")
        self.assertEqual((self.output / "answer").read_text(), "recovered\n")
        self.assertEqual((self.logs / "stderr").read_text(), "")
        for log, marker in (
            ("slurmctld.log", "_slurm_rpc_submit_batch_job:"),
            ("slurmd.log", "Launching batch JobId="),
        ):
            content = (self.logs / log).read_text()
            self.assertEqual(content.count(marker), 1, content)
            self.assertNotRegex(content, r"(?i)\b(?:error|warning|fatal):")

    def test_stopping_owner_tears_down_live_job_and_daemons(self):
        def descendants(pid):
            ids = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
            for child in ids:
                try:
                    yield child, Path(f"/proc/{child}/comm").read_text().strip()
                    yield from descendants(child)
                except FileNotFoundError:
                    pass  # Short-lived scontrol process.

        expected = {"slurmctld-wlm", "slurmd-wlm", "slurmstepd-wlm", "sleep"}
        with subprocess.Popen(
            [
                *LAUNCH,
                self.output,
                "--",
                "/bin/sh",
                "-c",
                "touch started; exec /bin/sleep 120",
            ]
        ) as owner:
            try:
                deadline = time.monotonic() + 30
                children = {}
                while time.monotonic() < deadline:
                    self.assertIsNone(owner.poll())
                    if (self.output / "started").exists():
                        children = dict(descendants(owner.pid))
                        if expected.issubset(children.values()):
                            break
                    time.sleep(0.1)
                self.assertTrue(expected.issubset(children.values()), children)
            finally:
                owner.kill()
                owner.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not any(Path(f"/proc/{pid}/ns/net").exists() for pid in children):
                return
            time.sleep(0.1)
        self.fail(f"fixture processes survived forced teardown: {children}")

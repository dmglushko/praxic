"""No cluster required. The fake scheduler records exactly what was submitted."""

import concurrent.futures
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.pool import slurm
from praxic_evidence.store import Error

_SBATCH = """
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
manifest = root / 'slurm/jobs.json'
intent = json.loads(manifest.read_text())["jobs"][-1]
args = sys.argv[1:]
assert intent['state'] == 'UNKNOWN' and intent['job_id'] is None
assert '--job-name=' + intent['name'] in args
assert not any(k.startswith('SBATCH_') for k in os.environ)
with (root / 'calls').open('a') as f:
    print(json.dumps([args, sys.stdin.read()]), file=f)
ident = len((root / 'calls').read_text().splitlines()) + 100
if not os.environ.get('REJECT'):
    with (root / 'queue').open('a') as f:
        print(f"{ident}|{intent['name']}|RUNNING|0:0", file=f)
else:
    raise SystemExit(1)
print('?' if os.environ.get('LOSE_ID') else str(ident) + ';cluster')
"""

_SACCT = """
import os, sys
from pathlib import Path

root = Path(__file__).parent
with (root / 'lookups').open('a') as f:
    print(' '.join(sys.argv[1:]), file=f)
if os.environ.get('BROKEN'):
    raise SystemExit(1)
if (root / 'queue').exists():
    data = (root / 'queue').read_text()
    if os.environ.get('FINISH'):
        data = data.replace('RUNNING', 'COMPLETED')
    print(data)
"""


class Pool:
    def __init__(self, path):
        self.directory = path
        self.submission = "a" * 64
        self.manifest = {
            "allocation_limit": 2,
            "max_allocations": 4,
            "classes": {
                "cpu": {"cores": 2, "memory": 8192, "walltime": 7200, "gpu": 0},
                "gpu": {"cores": 8, "memory": 65536, "walltime": 601, "gpu": 2},
            },
            "partitions": {"gpu": "accelerated"},
        }
        self.done = False
        self.workers = {}
        self.pending = []
        self.finished = set()

    def journal(self):
        return self

    def refresh(self, *, check=False):
        self.complete, self.stopped = self.done, False
        return self

    def status(self, *, _journal=None):
        return {
            "complete": self.done,
            "workers": self.workers,
            "status": "succeeded" if self.done else "running",
        }

    def recover(self, *, finished_jobs, _journal=None):
        self.finished = finished_jobs
        for worker in self.workers.values():
            if (worker["slurm"] or {}).get("job_id") in finished_jobs and worker["state"] in (
                "active",
                "draining",
            ):
                worker["state"] = "lost"

    def plan(self, *, pending, _journal=None):
        self.pending = pending
        # The submitter must enforce hard budgets even on optimistic retirements.
        return {"launch": ["cpu", "gpu", "cpu"], "retire": list(self.workers)}


class Submission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pool's jobs ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, body in (("sbatch", _SBATCH), ("sacct", _SACCT)):
            cmd = self.root / name
            cmd.write_text(f"#!{sys.executable}\n" + body)
            cmd.chmod(0o700)
        env = patch.dict(os.environ, {"PATH": str(self.root), "SBATCH_ARRAY_INX": "1-100"})
        env.start()
        self.addCleanup(env.stop)
        self.pool = Pool(self.root)
        self.queue = self.root / "queue"

    @property
    def calls(self):
        return [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]

    def controller(self, jobs, *, accounting_disabled=False):
        replies = {}
        for job in jobs:
            ident = job["job_id"]
            row = {
                "job_id": ident,
                "name": job["name"],
                "user_id": os.getuid(),
                "cluster": "cluster",
                "job_state": ["COMPLETED"],
                "exit_code": {
                    "return_code": {"set": True, "number": 0},
                    "signal": {"id": {"set": False, "number": 0}},
                },
            }
            replies[ident] = {"jobs": [row]}

        self.plain = {}
        self.commands = []

        def run(args, **kwargs):
            self.commands.append(args)
            if args[0] == "sacct":
                if accounting_disabled:
                    return subprocess.CompletedProcess(args, 1, "", "Accounting disabled")
                raise FileNotFoundError("sacct unavailable")
            if args[0] in ("squeue", "scancel"):
                raise FileNotFoundError(f"{args[0]} unavailable")
            if "--oneliner" in args:
                text = self.plain.get(int(args[-1]))
                if text is None:
                    return subprocess.CompletedProcess(args, 1, "", "Invalid job id")
                return subprocess.CompletedProcess(args, 0, text, "")
            self.assertEqual(args[:-1], ["scontrol", "--clusters=cluster", "--json", "show", "job"])
            reply = replies[int(args[-1])]
            if reply is None:
                return subprocess.CompletedProcess(args, 1, "", "Invalid job id")
            return subprocess.CompletedProcess(args, 0, json.dumps(reply), "")

        self.enterContext(patch("subprocess.run", side_effect=run))
        return replies

    def test_ledger_binds_to_the_submission_without_reserializing_the_plan(self):
        self.pool.manifest["cache"] = object()  # not JSON serializable
        jobs = slurm.submit(self.pool)["jobs"]
        self.assertEqual(len(jobs), 2)
        self.pool.submission = "b" * 64
        with self.assertRaisesRegex(Error, "ledger"):
            slurm.accounting(self.pool)

    def test_local_supplier_blocks_launch_but_not_ledger_operations(self):
        with slurm.supplier(self.pool, local=True):
            with self.assertRaisesRegex(Error, "supplier"):
                slurm.submit(self.pool)
            self.assertFalse((self.root / "slurm").exists())
            self.assertEqual(slurm.sync(self.pool)["workers"], {})
            self.assertFalse(slurm.cancel(self.pool)["requested"])
        self.assertEqual(slurm.submit(self.pool)["reason"], "submitted")

    def test_only_one_controller_host_wins_even_with_node_local_locks(self):
        names = threading.local()
        start = threading.Barrier(2)

        def claim(host):
            names.host = host
            start.wait(timeout=5)
            try:
                slurm.check_controller(self.pool, claim=True)
            except Error as exc:
                self.assertEqual(exc.code, "pool_busy")
                return None
            return host

        with (
            patch.object(slurm.socket, "gethostname", side_effect=lambda: names.host),
            concurrent.futures.ThreadPoolExecutor(2) as executor,
        ):
            owners = list(executor.map(claim, ("login1", "login2")))
            (names.host,) = [h for h in owners if h]
            jobs = slurm.submit(self.pool)["jobs"]
            names.host = "login3"
            with patch.object(slurm.fcntl, "flock", side_effect=AssertionError("foreign lock")):
                # Remote workers can still read the ledger for admission and recovery.
                self.assertEqual(slurm.accounting(self.pool)["jobs"], jobs)
                self.assertEqual(slurm.pending(self.pool, {})[0], ["cpu", "gpu"])
                for operation in (slurm.submit, slurm.sync, slurm.cancel):
                    with self.subTest(operation=operation), self.assertRaisesRegex(Error, "login"):
                        operation(self.pool)
                with self.assertRaisesRegex(Error, "login"), slurm.supplier(self.pool, local=True):
                    pass
        self.assertEqual(len(self.calls), 2)

    def test_submitter_checks_its_deadline_between_jobs(self):
        with patch.object(slurm, "time", wraps=slurm.time) as clock:
            clock.monotonic.return_value = 0
            launch = slurm._launch

            def slow_launch(*args):
                clock.monotonic.return_value = 2
                return launch(*args)

            with patch.object(slurm, "_launch", side_effect=slow_launch):
                result = slurm.submit(self.pool, follow=True, timeout=1)
        self.assertEqual(result["reason"], "timeout")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(result["outstanding"]), 1)

    def test_memory_per_cpu_covers_the_class_once(self):
        self.pool.manifest["slurm_memory"] = "per_cpu"
        self.pool.manifest["classes"]["cpu"]["memory"] = 8193
        slurm.submit(self.pool)
        for (args, _), mib in zip(self.calls, (4097, 8192), strict=True):
            self.assertIn(f"--mem-per-cpu={mib}M", args)
            self.assertFalse(any(arg.startswith("--mem=") for arg in args))

    def test_submit_race_cap_restart_and_resources(self):
        with concurrent.futures.ThreadPoolExecutor(4) as executor:
            reports = list(executor.map(slurm.submit, [self.pool] * 4))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual([r["reason"] for r in reports].count("submitted"), 1)
        self.assertEqual(self.pool.pending, ["cpu", "gpu"])
        self.assertEqual(slurm.pending(self.pool, self.pool.workers), (["cpu", "gpu"], 2))
        args, script = self.calls[1]
        self.assertTrue(
            {
                "--mem=65536M",
                "--cpus-per-task=8",
                "--gpus=2",
                "--partition=accelerated",
                "--time=11",
                "--signal=B:USR1@60",
                "--no-requeue",
                "--parsable",
                f"--chdir={self.pool.directory}",
                "--output=slurm/%j.log",
            }
            <= set(args)
        )
        self.assertNotIn("--gpus=0", self.calls[0][0])
        self.assertEqual(
            shlex.split(script.splitlines()[1])[-6:],
            [
                "--json",
                "pool",
                "worker",
                str(self.root),
                "--class",
                "gpu",
            ],
        )
        self.pool.workers["one"] = {
            "state": "draining",
            "slurm": {"job_id": 101},
            "completed": 2,
        }
        self.pool.workers["two"] = {
            "state": "exited",
            "slurm": {"job_id": 102},
            "completed": 2,
        }
        slurm.submit(self.pool)
        self.assertEqual(self.pool.pending, ["gpu"])
        self.assertEqual(slurm.pending(self.pool, self.pool.workers), (["gpu"], 2))
        self.assertEqual(len(self.calls), 2)
        self.assertIn("--jobs=101,102", (self.root / "lookups").read_text())
        self.queue.write_text(self.queue.read_text().replace("RUNNING", "TIMEOUT", 1))
        report = slurm.submit(self.pool)
        self.assertEqual(self.pool.finished, {101})
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(report["outstanding"]), 2)
        self.assertEqual(len(report["failed"]), 1)

    def test_automatic_continuation_counts_zero_work_and_keeps_failures_visible(self):
        self.pool.manifest.update(allocation_limit=1, max_allocations=3)
        slurm.submit(self.pool)
        self.pool.workers["worker"] = {
            "slurm": {"job_id": 101},
            "state": "exited",
            "completed": 0,
            "failed_attempts": 2,
        }
        self.pool.workers["next"] = {
            "slurm": {"job_id": 102},
            "state": "exited",
            "completed": 4,
            "failed_attempts": 1,
        }
        with patch.dict(os.environ, {"FINISH": "1"}):
            report = slurm.submit(self.pool, follow=True, poll_seconds=0.001)
        self.assertEqual(report["reason"], "budget_exhausted")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.pool.finished, {101, 102, 103})
        a, b, c = report["jobs"]
        self.assertEqual(report["zero_work"], [a["name"], c["name"]])
        self.assertEqual(report["failed"], [a["name"]])
        self.assertEqual(b["failed_attempts"], 1)
        self.assertEqual(b["completed"], 4)
        self.assertEqual(report["outstanding"], [])
        self.assertTrue(all(j["state"] == "COMPLETED" for j in report["jobs"]))

    def test_successful_job_keeps_terminal_task_failure_visible_alongside_success(self):
        slurm.submit(self.pool)
        self.pool.workers["worker"] = {
            "slurm": {"job_id": 101},
            "state": "exited",
            "completed": 3,
            "failed_attempts": 1,
            "failed_tasks": ["failed_analysis"],
        }
        self.pool.done = True
        with patch.dict(os.environ, {"FINISH": "1"}):
            report = slurm.submit(self.pool, follow=True, poll_seconds=0.001)
        first = report["jobs"][0]
        self.assertEqual(first["state"], "COMPLETED")
        self.assertEqual(report["failed"], [first["name"]])
        self.assertNotIn(first["name"], report["zero_work"])

    def test_read_only_reports_and_done_do_not_submit(self):
        self.assertEqual(slurm.accounting(self.pool)["jobs"], [])
        self.assertFalse((self.root / "slurm").exists())
        slurm.submit(self.pool)
        self.pool.done = True
        with patch.dict(os.environ, {"FINISH": "1"}):
            report = slurm.submit(self.pool, follow=True, poll_seconds=0.001)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(report["reason"], "complete")
        ledger = self.root / "slurm/jobs.json"
        previous = ledger.stat().st_mtime_ns
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            self.assertEqual(slurm.accounting(self.pool)["jobs"], report["jobs"])
        self.assertEqual(ledger.stat().st_mtime_ns, previous)

    def test_lost_reply_reattaches_by_name(self):
        self.pool.manifest["allocation_limit"] = 1
        with patch.dict(os.environ, {"LOSE_ID": "1"}):
            report = slurm.submit(self.pool, follow=True, poll_seconds=0.001)
        self.assertEqual(report["reason"], "unknown_outcome")
        self.assertEqual(len(report["unknown"]), 1)
        self.assertEqual(len(self.calls), 1)
        recovered = slurm.submit(self.pool)
        self.assertIn("--name=" + report["unknown"][0], (self.root / "lookups").read_text())
        self.assertEqual(recovered["jobs"][0]["job_id"], 101)
        self.assertEqual(recovered["unknown"], [])
        self.assertEqual(len(self.calls), 1)

    def test_unknown_submission_requires_a_decision(self):
        with patch.dict(os.environ, {"REJECT": "1"}):
            report = slurm.submit(self.pool)
        self.assertEqual(slurm.submit(self.pool)["reason"], "unknown_outcome")
        self.assertEqual(len(self.calls), 1)
        name = report["unknown"][0]
        with self.assertRaises(Error):
            slurm.reconcile(self.pool, name, reason="")
        slurm.reconcile(self.pool, name, reason="Scheduler operator confirmed failure")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(slurm.submit(self.pool)["failed"], [name])
        self.assertEqual(len(self.calls), 3)

    def test_missing_or_unrelated_scheduler_evidence_never_frees_slots(self):
        result = slurm.submit(self.pool)
        name = result["jobs"][0]["name"]
        for lines in ("", "101|other|COMPLETED|0:0", f"999|{name}|COMPLETED|0:0"):
            self.queue.write_text(lines)
            report = slurm.submit(self.pool)
            self.assertEqual(report["reason"], "unconfirmed")
            self.assertEqual(len(report["outstanding"]), 2)
            self.assertFalse(self.pool.finished)
        with patch.dict(os.environ, {"BROKEN": "1"}), self.assertRaisesRegex(Error, "sacct"):
            slurm.submit(self.pool)
        self.assertEqual(len(self.calls), 2)

    def test_controller_sync_and_signal_failure(self):
        jobs = slurm.submit(self.pool)["jobs"]
        replies = self.controller(jobs, accounting_disabled=True)
        second = replies[102]["jobs"][0]
        second["job_state"] = ["FAILED", "COMPLETING"]
        slurm.sync(self.pool)
        self.assertEqual(self.pool.finished, {101})
        self.assertEqual(slurm.pending(self.pool, {}), (["gpu"], 2))
        self.assertEqual(slurm.accounting(self.pool)["outstanding"], [jobs[1]["name"]])
        second.update(
            job_state=["FAILED"],
            exit_code={
                "return_code": {"set": False, "number": 0},
                "signal": {"id": {"set": True, "number": 9}},
            },
        )
        self.pool.done = True
        report = slurm.submit(self.pool)
        self.assertEqual(report["reason"], "complete")
        self.assertEqual(self.pool.finished, {101, 102})
        self.assertEqual(report["failed"], [jobs[1]["name"]])
        self.assertEqual(report["outstanding"], [])
        self.assertEqual(report["jobs"][1]["exit_code"], "0:9")
        self.assertTrue(all(j["observed_by"] == "scontrol" for j in report["jobs"]))
        self.assertEqual(len(self.calls), 2)

    def test_controller_requires_a_single_matching_job(self):
        self.pool.manifest["allocation_limit"] = 1
        jobs = slurm.submit(self.pool)["jobs"]
        replies = self.controller(jobs)
        row = replies[101]["jobs"][0]
        for invalid in (
            None,
            {"jobs": []},
            {"jobs": [row, row]},
            {"jobs": [row], "errors": ["not authorized"]},
            {"jobs": [dict(row, job_id=102)]},
            {"jobs": [dict(row, name="unrelated")]},
            {"jobs": [dict(row, user_id=os.getuid() + 1)]},
            {"jobs": [dict(row, cluster="other")]},
            {"jobs": [dict(row, job_state=["COMPLETED unexpected"])]},
            {"jobs": [dict(row, exit_code={})]},
        ):
            with self.subTest(reply=invalid):
                replies[101] = invalid
                report = slurm.submit(self.pool)
                self.assertEqual(report["reason"], "unconfirmed")
                self.assertFalse(self.pool.finished)
                self.assertEqual(slurm.pending(self.pool, {}), (["cpu"], 3))
        self.assertEqual(len(self.calls), 1)

    def test_json_without_cluster_evidence_can_fall_back_to_scoped_plain_query(self):
        self.pool.manifest["allocation_limit"] = 1
        jobs = slurm.submit(self.pool)["jobs"]
        replies = self.controller(jobs)
        del replies[101]["jobs"][0]["cluster"]
        self.plain[101] = (
            f"JobId=101 JobName={jobs[0]['name']} UserId=me({os.getuid()}) "
            "JobState=COMPLETED ExitCode=0:0"
        )
        slurm.sync(self.pool)
        self.assertEqual(self.pool.finished, {101})
        self.assertEqual(
            [args[0] for args in self.commands], ["sacct", "squeue", "scontrol", "scontrol"]
        )
        self.assertTrue(all("--clusters=cluster" in args for args in self.commands))

    def test_controller_does_not_guess_a_lost_job_id(self):
        with patch.dict(os.environ, {"LOSE_ID": "1"}):
            unknown = slurm.submit(self.pool)["unknown"]
        self.controller([])
        self.assertEqual(slurm.submit(self.pool)["unknown"], unknown)
        self.assertEqual(len(self.calls), 1)

    def test_numeric_id_collision_across_clusters_keeps_both_seats(self):
        replies = [
            subprocess.CompletedProcess([], 0, f"101;{host}", "") for host in ("east", "west")
        ]
        with patch("subprocess.run", side_effect=replies):
            report = slurm.submit(self.pool)
        first, second = report["jobs"]
        self.assertEqual(report["reason"], "unknown_outcome")
        self.assertEqual((first["job_id"], second["job_id"]), (101, None))
        self.assertEqual(second["cluster"], "west")
        self.assertIn("already tracked", second["error"])
        self.queue.write_text(f"101|{second['name']}|RUNNING|0:0")
        slurm.sync(self.pool)
        self.assertEqual(slurm.accounting(self.pool)["unknown"], [second["name"]])
        self.assertEqual(slurm.pending(self.pool, {}), (["cpu", "gpu"], 2))
        self.assertIn("--clusters=west", (self.root / "lookups").read_text())

    def test_published_accounting_must_agree_with_worker_identity(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        facts = {"job_id": 101, "name": job["name"], "cluster": "cluster"}
        self.pool.workers["one"] = {
            "class": "cpu",
            "slurm": facts,
            "state": "exited",
            "completed": 1,
        }
        self.pool.done = True
        with patch.dict(os.environ, {"FINISH": "1"}):
            report = slurm.submit(self.pool)
        self.assertEqual(report["reason"], "complete")
        for change in ({}, {"cluster": "other"}, {"job_id": 102}, {"name": "other"}):
            with self.subTest(change=change), patch.dict(facts, change):
                result = slurm.accounting(self.pool)
                args = (result, self.pool.workers, self.pool.manifest, self.root)
                if change:
                    with self.assertRaises(Error):
                        slurm.verify(*args)
                else:
                    slurm.verify(*args)

    def test_malformed_or_ambiguous_accounting_never_releases_capacity(self):
        self.pool.manifest["allocation_limit"] = 1
        name = slurm.submit(self.pool)["jobs"][0]["name"]
        for fields in (
            "COMPLETED|",
            "COMPLETED|0",
            "COMPLETED|0:-1",
            "FAILED|999:0",
            "TIMEOUT|0:0|extra",
            "CANCELLED by unknown|0:0",
            "COMPLETED COMPLETING|0:0",
            "COMPLETED+|0:0",
            "COMPLETED|0:0\n101|other|RUNNING|0:0",
            f"COMPLETED|0:0\n102|{name}|PENDING|0:0",
        ):
            with self.subTest(fields=fields):
                self.queue.write_text(f"101|{name}|{fields}")
                report = slurm.submit(self.pool)
                self.assertEqual(report["reason"], "unconfirmed")
                self.assertEqual(report["outstanding"], [name])
                self.assertFalse(self.pool.finished)
        self.assertEqual(len(self.calls), 1)

    def test_ambiguous_submission_must_agree_with_worker_already_in_journal(self):
        self.pool.manifest["allocation_limit"] = 1
        with patch.dict(os.environ, {"LOSE_ID": "1"}):
            name = slurm.submit(self.pool)["unknown"][0]
        self.pool.workers["worker"] = {
            "slurm": {"job_id": 101, "name": name},
            "state": "active",
            "completed": 0,
        }
        self.assertEqual(slurm.pending(self.pool, self.pool.workers), ([], 3))
        self.queue.write_text(f"102|{name}|COMPLETED|0:0")
        self.assertEqual(slurm.submit(self.pool)["unknown"], [name])
        for ident in (None, 102):
            with self.assertRaisesRegex(Error, "contradicts"):
                slurm.reconcile(self.pool, name, job_id=ident, reason="Conflicting evidence")
        slurm.reconcile(self.pool, name, job_id=101, reason="Verified by operator")
        self.assertEqual(slurm.accounting(self.pool)["jobs"][0]["worker_tokens"], ["worker"])
        self.assertEqual(len(self.calls), 1)

    def test_submitter_crash_after_acceptance_recovers_without_resubmitting(self):
        self.pool.manifest["allocation_limit"] = 1
        save = slurm._save

        def disk_full(pool, jobs):
            if jobs and jobs[-1]["job_id"]:
                raise OSError("disk full")
            save(pool, jobs)

        with patch.object(slurm, "_save", disk_full), self.assertRaisesRegex(OSError, "disk full"):
            slurm.submit(self.pool)
        self.assertEqual(len(slurm.accounting(self.pool)["unknown"]), 1)
        local = {"other": {"state": "active", "slurm": None}}
        self.assertEqual(slurm.pending(self.pool, local), (["cpu"], 2))
        report = slurm.submit(self.pool)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(report["jobs"][0]["job_id"], 101)
        self.assertEqual(report["reason"], "waiting")

    def test_reattachment_requires_a_confirmed_terminal_job_to_release_capacity(self):
        self.pool.manifest["allocation_limit"] = 1
        with patch.dict(os.environ, {"LOSE_ID": "1"}):
            name = slurm.submit(self.pool)["unknown"][0]
        with self.assertRaises(Error):
            slurm.reconcile(self.pool, name, job_id=-1, reason="Invalid ID")
        slurm.reconcile(self.pool, name, job_id=101, reason="Job found by operator")
        self.assertEqual(slurm.submit(self.pool)["reason"], "waiting")
        self.assertEqual(len(self.calls), 1)
        self.queue.write_text(self.queue.read_text().replace("RUNNING", "CANCELLED by 1000"))
        report = slurm.submit(self.pool)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(report["failed"], [name])
        self.assertEqual(report["jobs"][0]["reconciliation"], "Job found by operator")

    def test_ledger_damage_must_not_reset_an_allocation_budget(self):
        slurm.submit(self.pool)
        path = self.root / "slurm/jobs.json"
        ledger = json.loads(path.read_text())
        ledger["jobs"].clear()
        path.write_text(json.dumps(ledger))
        with self.assertRaisesRegex(Error, "ledger"):
            slurm.submit(self.pool)
        path.unlink()
        with self.assertRaisesRegex(Error, "ledger"):
            slurm.submit(self.pool)
        self.assertEqual(len(self.calls), 2)

    def test_manual_workers_count_toward_both_budgets(self):
        self.pool.manifest["max_allocations"] = 2
        self.pool.workers["local"] = {"state": "active", "slurm": None, "completed": 0}
        self.assertEqual(len(slurm.submit(self.pool)["jobs"]), 1)
        self.pool.workers["local"]["state"] = "exited"
        with patch.dict(os.environ, {"FINISH": "1"}):
            report = slurm.submit(self.pool)
        self.assertEqual(report["reason"], "budget_exhausted")
        self.assertEqual(len(self.calls), 1)

    def test_uncertain_task_leaves_independent_work_to_the_pool_policy(self):
        for mode, launches in (("fail_fast", 0), ("continue_on_error", 2)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                pool = Pool(Path(tmp))
                pool.manifest["failure_mode"] = mode
                pool.status = lambda **kwargs: {
                    "status": "unknown_outcome",
                    "complete": False,
                    "workers": {},
                }
                with patch.object(slurm, "_launch", return_value="SUBMITTED") as launch:
                    report = slurm.submit(pool)
                self.assertEqual(launch.call_count, launches)
                self.assertEqual(report["status"], "unknown_outcome")

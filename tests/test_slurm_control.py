"""Slurm request options, class caps, fallback queries and cancellation. No cluster required."""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.pool import Pool as RealPool
from praxic_evidence.pool import Task, WorkerClass, prepare, slurm
from praxic_evidence.store import Error, Store, canonical, digest
from tests.fake_slurm import Pool, install

# Old Slurm without a JSON data parser. Plain replies come from files.
_SCONTROL = """
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
assert 'SLURM_CLUSTERS' not in os.environ
with (root / 'controller').open('a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
if '--json' in sys.argv:
    print("scontrol: unrecognized option '--json'", file=sys.stderr)
    raise SystemExit(1)
reply = root / ('plain-' + sys.argv[-1])
if not reply.exists():
    print('slurm_load_jobs error: Invalid job id specified', file=sys.stderr)
    raise SystemExit(1)
print(reply.read_text())
"""

_SQUEUE = """
import os, sys
from pathlib import Path

root = Path(__file__).parent
assert not any(k.startswith('SQUEUE_') for k in os.environ)
with (root / 'squeue-calls').open('a') as f:
    print(' '.join(sys.argv[1:]), file=f)
rows = root / 'squeue-rows'
if not rows.exists():
    raise SystemExit(1)
print(rows.read_text())
"""

_SCANCEL = """
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
args = sys.argv[1:]
assert not any(k.startswith('SCANCEL_') for k in os.environ)
ident = int(args[-1])
jobs = json.loads((root / 'slurm/jobs.json').read_text())['jobs']
job = next(j for j in jobs if j['job_id'] == ident)
action = (
    'withdraw' if '--state=PENDING' in args
    else 'signal' if '--signal=USR1' in args
    else 'force'
)
# The request is durable before scancel runs.
assert any(r['action'] == action and 'exit' not in r for r in job['cancellations'])
with (root / 'cancels').open('a') as f:
    print(json.dumps(args), file=f)
if os.environ.get('CANCEL_FAILS'):
    print('scancel: error: Access/permission denied', file=sys.stderr)
    raise SystemExit(1)
"""


def _plain(ident, name, state, code="0:0", uid=None):
    uid = os.getuid() if uid is None else uid
    return (
        f"JobId={ident} JobName={name} UserId=me({uid}) GroupId=me({uid}) "
        f"Priority=1 JobState={state} Reason=None ExitCode={code} Comment=none"
    )


class Control(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        install(self.root, execute=False, scontrol=_SCONTROL, squeue=_SQUEUE, scancel=_SCANCEL)
        env = {
            "PATH": str(self.root),
            "SCANCEL_INTERACTIVE": "1",
            "SQUEUE_STATES": "PENDING",
            "SLURM_CLUSTERS": "elsewhere",
        }
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pool = Pool(self.root)
        self.queue = self.root / "queue"

    def lines(self, name):
        path = self.root / name
        return path.read_text().splitlines() if path.exists() else []

    @property
    def calls(self):
        return [json.loads(line)[0] for line in self.lines("calls")]

    @property
    def cancels(self):
        return [json.loads(line) for line in self.lines("cancels")]

    def account(self, *rows):
        self.queue.write_text("\n".join(rows))

    def verify(self):
        report = slurm.accounting(self.pool)
        slurm.verify(report, self.pool.workers, self.pool.manifest, self.root)
        return report


class Options(Control):
    def test_typed_devices_per_task(self):
        self.pool.manifest["classes"]["gpu"].update(gpus_per_task=True, gpu_type="tesla_v100s")
        command = slurm._arguments(self.pool.manifest, self.root, "gpu", "px-0")
        self.assertIn("--gpus-per-task=tesla_v100s:2", command)
        self.assertFalse(any(arg.startswith("--gpus=") for arg in command))
        with self.assertRaisesRegex(Error, "gpus_per_task"):
            slurm.check_class(WorkerClass("cpu", 1, 64, gpus_per_task=True))

    def test_class_options_become_sbatch_arguments(self):
        self.pool.manifest["classes"]["gpu"].update(
            account="proj-42",
            qos="high",
            gpu_type="a100",
            constraint="[rack1*2&rack2*4]|(ib&intel)",
            exclusive_node=True,
        )
        self.pool.manifest["classes"]["cpu"].update(account=None, exclusive_node=False)
        jobs = slurm.submit(self.pool)["jobs"]
        cpu, gpu = self.calls
        self.assertTrue(
            {
                "--account=proj-42",
                "--qos=high",
                "--gpus=a100:2",
                "--constraint=[rack1*2&rack2*4]|(ib&intel)",
                "--exclusive",
                "--partition=accelerated",
            }
            <= set(gpu)
        )
        self.assertNotIn("--gpus=2", gpu)
        self.assertFalse(
            [a for a in cpu if a.split("=")[0] in ("--account", "--qos", "--constraint")]
        )
        self.assertNotIn("--exclusive", cpu)
        self.assertEqual(jobs[1]["command"], ["sbatch", *gpu])
        # Published accounting must reproduce the arguments from the manifest.
        self.account(*(f"{j['job_id']}|{j['name']}|COMPLETED|0:0" for j in jobs))
        self.pool.done = True
        slurm.submit(self.pool)
        report = self.verify()
        self.pool.manifest["classes"]["gpu"]["qos"] = "low"
        with self.assertRaisesRegex(Error, "Inconsistent Slurm submission"):
            slurm.verify(report, self.pool.workers, self.pool.manifest, self.root)

    def test_replay_checks_allocation_without_current_submitter_code(self):
        jobs = slurm.submit(self.pool)["jobs"]
        self.account(*(f"{j['job_id']}|{j['name']}|COMPLETED|0:0" for j in jobs))
        self.pool.done = True
        slurm.sync(self.pool)
        with (
            patch.object(slurm, "_arguments", side_effect=AssertionError("formatted again")),
            patch.object(slurm, "_BOOTSTRAP", "different code"),
        ):
            report = self.verify()
        job = report["jobs"][0]
        job["command"][1:] = reversed(job["command"][1:])
        job["worker_command"][4] += " # old entry point"

        def seal():
            job["launch_digest"] = digest(canonical([job["command"], job["worker_command"]]))

        def check():
            slurm.verify(report, self.pool.workers, self.pool.manifest, self.root)

        with self.assertRaisesRegex(Error, "Inconsistent Slurm submission"):
            check()
        seal()
        check()
        # Even with a new transcript digest, mismatched resources and extra
        # options that could spend more than one allocation must be rejected.
        for change in ("--array=1-20", "--nodes=2"):
            with self.subTest(change=change):
                job["command"].append(change)
                seal()
                with self.assertRaisesRegex(Error, "Inconsistent Slurm submission"):
                    check()
                job["command"].pop()
        job["command"].remove("--nodes=1")
        job["command"].append("--nodes=2")
        seal()
        with self.assertRaisesRegex(Error, "Inconsistent Slurm submission"):
            check()

    def test_invalid_options_are_rejected_by_the_pool_config(self):
        good = WorkerClass(
            "gpu",
            1,
            64,
            gpu=1,
            account="a_b.c",
            qos="normal",
            gpu_type="h100_80gb",
            constraint="intel&(ib|eth)",
            exclusive_node=True,
        )
        slurm.check_class(good)
        for change in (
            {"account": ""},
            {"account": "-A"},
            {"account": "two words"},
            {"qos": 5},
            {"qos": "a\nb"},
            {"gpu_type": "a100", "gpu": 0},
            {"gpu_type": "a100:2"},
            {"gpus_per_task": 1},
            {"constraint": ""},
            {"constraint": "-x"},
            {"constraint": "a b"},
            {"constraint": "a;b"},
            {"exclusive_node": 1},
            {"installed": 1},
        ):
            with self.subTest(change=change), self.assertRaises(Error):
                slurm.check_class(WorkerClass(**{**good.__dict__, **change}))
        (self.root / "store").mkdir()
        store = Store(self.root / "store")
        store.init()
        step = {"name": "t", "argv": [sys.executable, "-c", "pass"], "outputs": []}
        with self.assertRaisesRegex(Error, "Slurm qos"):
            prepare(
                store,
                "study",
                "run",
                [Task("t", step)],
                cwd=self.root,
                directory=self.root / "rejected",
                classes=[WorkerClass("cpu", 1, 256, walltime=30, qos="bad qos")],
                allocation_limit=1,
            )
        pool = prepare(
            store,
            "study",
            "run",
            [Task("t", step)],
            cwd=self.root,
            directory=self.root / "pool",
            classes=[WorkerClass("cpu", 1, 256, walltime=30, account="proj", exclusive_node=True)],
            allocation_limit=1,
        )
        self.assertIsInstance(pool, RealPool)
        self.assertEqual(pool.manifest["classes"]["cpu"]["account"], "proj")
        self.assertIn("--exclusive", slurm._arguments(pool.manifest, self.root, "cpu", "px-0"))


class Limits(Control):
    def test_class_cap_counts_pending_and_running_allocations(self):
        self.pool.manifest["allocation_limit"] = 3
        self.pool.manifest["classes"]["cpu"]["max_concurrent"] = 1
        self.pool.manifest["classes"]["gpu"]["max_concurrent"] = 1
        slurm.submit(self.pool)
        # The planner asks for two cpu workers. Only one fits the class cap.
        self.assertEqual([j["class"] for j in slurm.accounting(self.pool)["jobs"]], ["cpu", "gpu"])
        # A running worker still occupies the class.
        cpu = slurm.accounting(self.pool)["jobs"][0]
        self.pool.workers["w"] = {
            "class": "cpu",
            "state": "active",
            "slurm": {"job_id": cpu["job_id"], "name": cpu["name"]},
            "completed": 0,
        }
        slurm.submit(self.pool)
        self.assertEqual(len(self.calls), 2)
        # Only a confirmed end frees the class slot.
        self.pool.workers["w"]["state"] = "exited"
        slurm.submit(self.pool)
        self.assertEqual(len(self.calls), 2)
        self.account(
            f"101|{cpu['name']}|COMPLETED|0:0",
            *self.lines("queue")[1:],
        )
        slurm.submit(self.pool)
        self.assertEqual(len([c for c in self.calls if "--cpus-per-task=2" in c]), 2)
        self.assertEqual(len(self.calls), 3)

    def test_manual_admission_respects_the_class_cap(self):
        self.pool.manifest["allocation_limit"] = 4
        self.pool.manifest["max_allocations"] = 6
        self.pool.manifest["classes"]["cpu"]["max_concurrent"] = 1
        self.pool.plan = lambda **kwargs: {"launch": ["cpu"]}
        job = slurm.submit(self.pool)["jobs"][0]
        budget = types.SimpleNamespace(max_allocations=6)
        state = types.SimpleNamespace(live={}, workers={}, budget=budget)
        manual = {"class": "cpu", "slurm": None}
        with self.assertRaisesRegex(Error, "cpu class limit"):
            slurm.check_admission(self.pool, state, manual)
        slurm.check_admission(self.pool, state, {"class": "gpu", "slurm": None})
        # The tracked job itself was already counted at submission.
        facts = {"job_id": job["job_id"], "name": job["name"], "cluster": "cluster"}
        tracked = {"class": "cpu", "slurm": facts}
        slurm.check_admission(self.pool, state, tracked)
        # Running workers count too, whoever started them. Ended ones do not.
        manifest = self.pool.manifest
        for worker_state, allowed in (("active", []), ("draining", []), ("exited", ["cpu"])):
            worker = {"class": "cpu", "state": worker_state}
            self.assertEqual(slurm.limit_classes(manifest, ["cpu"], [], [worker]), allowed)
        self.assertEqual(
            slurm.limit_classes(manifest, ["cpu", "gpu", "cpu"], [], []), ["cpu", "gpu"]
        )


class Fallback(Control):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"SUFFIX": ""}))

    def test_missing_accounting_rows_use_squeue_then_plain_scontrol(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        name = job["name"]
        job_id = job["job_id"]
        # Accounting lags behind the controller.
        self.account("")
        self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
        (self.root / "squeue-rows").write_text(f"{job_id}|{name}|RUNNING|{os.getuid()}\n")
        report = slurm.submit(self.pool)
        self.assertEqual(report["reason"], "waiting")
        self.assertEqual(
            (report["jobs"][0]["state"], report["jobs"][0]["exit_code"]), ("RUNNING", None)
        )
        self.assertEqual(report["jobs"][0]["observed_by"], "squeue")
        self.assertIn(f"--jobs={job_id}", self.lines("squeue-calls")[-1])
        # squeue reports no exit code, so it never frees a slot.
        (self.root / "squeue-rows").write_text(f"{job_id}|{name}|COMPLETED|{os.getuid()}\n")
        self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
        self.assertFalse(self.pool.finished)
        (self.root / f"plain-{job_id}").write_text(_plain(job_id, name, "COMPLETED"))
        self.pool.done = True
        report = slurm.submit(self.pool)
        self.assertEqual(report["reason"], "complete")
        self.assertEqual(report["jobs"][0]["observed_by"], "scontrol")
        self.assertEqual(self.pool.finished, {job_id})
        # The JSON form failed first.
        json_call, plain_call = (json.loads(c) for c in self.lines("controller")[-2:])
        self.assertEqual(json_call, ["--json", "show", "job", str(job_id)])
        self.assertEqual(plain_call, ["--oneliner", "show", "job", str(job_id)])
        self.verify()

    def test_recorded_cluster_is_queried_on_that_cluster(self):
        self.pool.manifest["allocation_limit"] = 1
        with patch.dict(os.environ, {"SUFFIX": ";cluster"}):
            job = slurm.submit(self.pool)["jobs"][0]
        ident = job["job_id"]
        self.account("")
        (self.root / "squeue-rows").write_text(f"{ident}|{job['name']}|RUNNING|{os.getuid()}")
        result = slurm.submit(self.pool)
        self.assertEqual(result["reason"], "waiting")
        self.assertEqual(result["jobs"][0]["observed_by"], "squeue")
        self.assertIn("--clusters=cluster", self.lines("lookups")[-1])
        self.assertIn("--clusters=cluster", self.lines("squeue-calls")[-1])
        (self.root / "squeue-rows").unlink()
        (self.root / f"plain-{ident}").write_text(_plain(ident, job["name"], "RUNNING"))
        self.assertEqual(slurm.submit(self.pool)["reason"], "waiting")
        self.assertEqual(
            [json.loads(c) for c in self.lines("controller")],
            [
                ["--clusters=cluster", "--json", "show", "job", str(ident)],
                ["--clusters=cluster", "--oneliner", "show", "job", str(ident)],
            ],
        )

    def test_cluster_banner_must_match_the_scoped_query(self):
        self.pool.manifest["allocation_limit"] = 1
        with patch.dict(os.environ, {"SUFFIX": ";east"}):
            job = slurm.submit(self.pool)["jobs"][0]
        self.account("")
        ident, name = job["job_id"], job["name"]
        queue = self.root / "squeue-rows"
        plain = self.root / f"plain-{ident}"
        for header in ("CLUSTER: west", "CLUSTER: east\nCLUSTER: east", "CLUSTER: east extra"):
            with self.subTest(header=header):
                queue.write_text(f"{header}\n{ident}|{name}|RUNNING|{os.getuid()}")
                plain.write_text(header + "\n" + _plain(ident, name, "COMPLETED"))
                self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
                self.assertFalse(self.pool.finished)
        queue.write_text(f"CLUSTER: east\n{ident}|{name}|RUNNING|{os.getuid()}")
        self.assertEqual(slurm.submit(self.pool)["jobs"][0].get("observed_by"), "squeue")
        queue.unlink()
        plain.write_text("CLUSTER: east\n" + _plain(ident, name, "COMPLETED"))
        self.pool.done = True
        slurm.sync(self.pool)
        self.assertEqual(self.verify()["jobs"][0]["observed_by"], "scontrol")
        self.assertEqual(self.pool.finished, {ident})

    def test_queries_are_batched_and_matched_within_each_cluster(self):
        first, second = slurm.submit(self.pool)["jobs"]
        jobs = slurm._read(self.pool)
        jobs[0]["cluster"] = "east"
        jobs[1]["cluster"] = "west"
        slurm._save(self.pool, jobs)

        # A stray row for the other cluster cannot close its job.
        def observe(args):
            if "--clusters=east" in args:
                return {second["name"]: [(102, "COMPLETED", "0:0", "sacct")]}, None, True
            self.assertIn("--clusters=west", args)
            return {}, None, True

        with patch.object(slurm, "_sacct", side_effect=observe):
            self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
        self.assertFalse(self.pool.finished)
        queries = self.lines("squeue-calls")
        self.assertEqual(len(queries), 2)
        for cluster, job in (("east", first), ("west", second)):
            self.assertTrue(
                any(
                    f"--clusters={cluster}" in q and f"--jobs={job['job_id']}" in q for q in queries
                )
            )

    def test_accounting_failure_still_requires_the_controller(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        (self.root / f"plain-{job['job_id']}").write_text(
            _plain(job["job_id"], job["name"], "FAILED", "1:0")
        )
        with patch.dict(os.environ, {"BROKEN": "1"}):
            report = slurm.submit(self.pool)
        self.assertEqual(report["failed"], [job["name"]])
        self.assertEqual(report["jobs"][0]["exit_code"], "1:0")
        self.assertEqual(len(self.calls), 2)
        (self.root / "scontrol").unlink()
        (self.root / "squeue").unlink()
        with patch.dict(os.environ, {"BROKEN": "1"}), self.assertRaisesRegex(Error, "scontrol"):
            slurm.submit(self.pool)

    def test_ambiguous_fallback_replies_keep_slots(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        ident, name = job["job_id"], job["name"]
        self.account("")
        uid = os.getuid()
        for squeue in (
            f"CLUSTER: east\n{ident}|{name}|RUNNING|{uid}",
            f"{ident}|{name}|RUNNING|{uid + 1}",
            f"{ident}|other|RUNNING|{uid}",
            f"{ident}|{name}|RUNNING|{uid}\n{ident}|{name}|PENDING|{uid}",
            f"{ident}|{name}|RUNNING",
            f"999|{name}|RUNNING|{uid}",
            f"{ident}|{name}|BOGUS|{uid}",
        ):
            with self.subTest(squeue=squeue):
                (self.root / "squeue-rows").write_text(squeue)
                self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
        (self.root / "squeue-rows").unlink()
        good = _plain(ident, name, "COMPLETED")
        for plain in (
            _plain(ident, name, "COMPLETED", uid=uid + 1),
            _plain(ident, "other", "COMPLETED"),
            _plain(ident + 1, name, "COMPLETED"),
            _plain(ident, name, "COMPLETED", code="0:-1"),
            _plain(ident, name, "DONE"),
            "CLUSTER: east\n" + good,
            good + " JobState=RUNNING",
            good + "\n" + good,
            good.replace("UserId=me", "UserId=me me"),
            good.replace(" ExitCode=0:0", ""),
        ):
            with self.subTest(plain=plain):
                (self.root / f"plain-{ident}").write_text(plain)
                self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
                self.assertFalse(self.pool.finished)
        self.assertEqual(len(self.calls), 1)

    def test_contradictory_accounting_is_not_overridden_by_the_controller(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        (self.root / f"plain-{job['job_id']}").write_text(
            _plain(job["job_id"], job["name"], "COMPLETED")
        )
        self.account(f"{job['job_id']}|{job['name']}|COMPLETED|0:0|extra")
        self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
        self.account(f"999|{job['name']}|COMPLETED|0:0")
        self.assertEqual(slurm.submit(self.pool)["reason"], "unconfirmed")
        self.assertFalse(self.pool.finished)
        self.assertEqual(self.lines("controller"), [])


class Cancel(Control):
    def submit_two(self):
        jobs = slurm.submit(self.pool)["jobs"]
        first, second = jobs
        self.account(
            f"{first['job_id']}|{first['name']}|PENDING|0:0",
            f"{second['job_id']}|{second['name']}|RUNNING|0:0",
        )
        return first, second

    def test_nothing_to_cancel_takes_no_lock(self):
        with patch.object(slurm, "_locked", side_effect=AssertionError("locked")):
            self.assertEqual(slurm.cancel(self.pool)["requested"], [])
        self.account()
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        self.account(f"{job['job_id']}|{job['name']}|COMPLETED|0:0")
        slurm.sync(self.pool)
        with patch.object(slurm, "_locked", side_effect=AssertionError("locked")):
            self.assertEqual(slurm.cancel(self.pool)["requested"], [])
        self.assertEqual(self.cancels, [])

    def test_clock_correction_does_not_invalidate_ordered_cancel_requests(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        self.account(f"101|{job['name']}|PENDING|0:0")
        with patch.object(slurm, "time", wraps=slurm.time) as clock:
            clock.time_ns.side_effect = [200, 100]
            slurm.cancel(self.pool)
        self.account(f"101|{job['name']}|CANCELLED|0:0")
        slurm.sync(self.pool)
        report = self.verify()
        requests = report["jobs"][0]["cancellations"]
        self.assertEqual(
            [(r["action"], r["at"]) for r in requests], [("withdraw", 200), ("signal", 100)]
        )

    def test_withdraw_pending_and_drain_running_jobs(self):
        first, second = self.submit_two()
        report = slurm.cancel(self.pool)
        self.assertEqual(report["requested"], [first["name"], second["name"]])
        withdraw, race, drain = self.cancels
        identity = ["--user=" + str(os.getuid()), "--clusters=cluster"]
        self.assertEqual(
            withdraw,
            [f"--name={first['name']}", *identity, "--state=PENDING", "101"],
        )
        # The pending job may start before scancel. It then gets the drain signal.
        self.assertEqual(
            race,
            [
                f"--name={first['name']}",
                *identity,
                "--state=RUNNING",
                "--batch",
                "--signal=USR1",
                "101",
            ],
        )
        self.assertEqual(drain[-1], "102")
        self.assertIn("--signal=USR1", drain)
        self.assertNotIn("--state=PENDING", drain)
        jobs = report["jobs"]
        self.assertEqual(
            [(r["action"], r["observed"], r["exit"]) for r in jobs[0]["cancellations"]],
            [("withdraw", "PENDING", 0), ("signal", "PENDING", 0)],
        )
        self.assertEqual([r["action"] for r in jobs[1]["cancellations"]], ["signal"])
        # A request never frees a slot by itself.
        self.assertEqual(report["outstanding"], [first["name"], second["name"]])
        self.assertEqual(slurm.pending(self.pool, {})[0], ["cpu", "gpu"])
        self.account(
            f"101|{first['name']}|CANCELLED by {os.getuid()}|0:0",
            f"102|{second['name']}|COMPLETED|0:0",
        )
        self.pool.done = True
        self.pool.workers["w"] = {
            "class": "gpu",
            "state": "exited",
            "slurm": {"job_id": 102, "name": second["name"], "cluster": "cluster"},
            "completed": 1,
        }
        report = slurm.submit(self.pool)
        self.assertEqual(report["reason"], "complete")
        self.assertEqual(report["cancelled"], [first["name"]])
        self.assertEqual(report["failed"], [])
        self.assertEqual(report["zero_work"], [first["name"]])
        self.verify()
        self.assertEqual(slurm.cancel(self.pool)["requested"], [])
        self.assertEqual(len(self.cancels), 3)

    def test_force_cancels_without_a_state_filter(self):
        first, second = self.submit_two()
        slurm.cancel(self.pool, force=True)
        self.assertEqual(len(self.cancels), 2)
        for args, job in zip(self.cancels, (first, second), strict=True):
            self.assertEqual(
                args,
                [
                    f"--name={job['name']}",
                    f"--user={os.getuid()}",
                    "--clusters=cluster",
                    str(job["job_id"]),
                ],
            )
        with self.assertRaises(Error):
            slurm.cancel(self.pool, force="yes")

    def test_failed_request_is_recorded_and_retried_later(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        self.account(f"{job['job_id']}|{job['name']}|RUNNING|0:0")
        with patch.dict(os.environ, {"CANCEL_FAILS": "1"}):
            report = slurm.cancel(self.pool)
        (entry,) = report["jobs"][0]["cancellations"]
        self.assertEqual(entry["exit"], 1)
        self.assertIn("permission denied", entry["error"])
        self.assertEqual(report["outstanding"], [job["name"]])
        report = slurm.cancel(self.pool)
        self.assertEqual([r["exit"] for r in report["jobs"][0]["cancellations"]], [1, 0])
        (self.root / "scancel").unlink()
        report = slurm.cancel(self.pool)
        self.assertIsNone(report["jobs"][0]["cancellations"][-1].get("exit"))
        self.assertIn("scancel", report["jobs"][0]["cancellations"][-1]["error"])

    def test_lost_job_id_stays_unresolved(self):
        self.pool.manifest["allocation_limit"] = 1
        with patch.dict(os.environ, {"LOSE_ID": "1"}):
            name = slurm.submit(self.pool)["unknown"][0]
        self.account()
        report = slurm.cancel(self.pool)
        self.assertEqual(report["unresolved"], [name])
        self.assertEqual(report["requested"], [])
        self.assertEqual(report["unknown"], [name])
        self.assertEqual(self.cancels, [])

    def test_cancellation_proceeds_when_the_scheduler_cannot_be_queried(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        (self.root / "scontrol").unlink()
        (self.root / "squeue").unlink()
        with patch.dict(os.environ, {"BROKEN": "1"}):
            report = slurm.cancel(self.pool)
        # The state is unknown, so both requests go out. The filters keep them harmless.
        self.assertEqual(
            [r["action"] for r in report["jobs"][0]["cancellations"]], ["withdraw", "signal"]
        )
        self.assertEqual(report["jobs"][0]["cancellations"][0]["observed"], "SUBMITTED")
        self.assertEqual(report["outstanding"], [job["name"]])

    def test_operator_cancellation_and_tampered_history_stay_visible(self):
        self.pool.manifest["allocation_limit"] = 1
        job = slurm.submit(self.pool)["jobs"][0]
        self.account(f"{job['job_id']}|{job['name']}|PENDING|0:0")
        slurm.cancel(self.pool)
        self.account(f"{job['job_id']}|{job['name']}|CANCELLED|0:0")
        self.pool.done = True
        slurm.submit(self.pool)
        report = self.verify()
        self.assertEqual(report["cancelled"], [job["name"]])
        path = self.root / "slurm/jobs.json"
        saved = json.loads(path.read_text())
        requests = saved["jobs"][0]["cancellations"]
        for change in (
            lambda r: r[0].update(action="nuke"),
            lambda r: r[0].update(at=0),
            lambda r: r[1].update(at=False),
            lambda r: r[0].update(observed="COMPLETED"),
            lambda r: r[0].update(exit="0"),
            lambda r: r[0].update(extra=True),
        ):
            with self.subTest(change=change):
                jobs = json.loads(json.dumps(saved["jobs"]))
                change(jobs[0]["cancellations"])
                tampered = slurm._report(jobs, self.pool.workers)
                with self.assertRaisesRegex(Error, "cancellation"):
                    slurm.verify(tampered, self.pool.workers, self.pool.manifest, self.root)
        self.assertEqual(len(requests), 2)
        # Without our own request, a CANCELLED job is a failure, not a withdrawal.
        jobs = json.loads(json.dumps(saved["jobs"]))
        del jobs[0]["cancellations"]
        report = slurm._report(jobs, self.pool.workers)
        self.assertEqual((report["cancelled"], report["failed"]), ([], [job["name"]]))


if __name__ == "__main__":
    unittest.main()

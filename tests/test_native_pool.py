"""Distributed pool invariants using real processes and deliberate races on a local disk."""

from __future__ import annotations

import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch, worker
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Pool, Resources, Task, WorkerClass, planning, prepare
from praxic_evidence.pool.journal import commit
from praxic_evidence.store import Error, Store, canonical, parse

CPUS = sorted(os.sched_getaffinity(0))
OK = 'open("out", "w").write("ok")'
CPU = WorkerClass("cpu", 1, 256, walltime=30)


def task(name, command=OK, *, deps=(), kind=None, **options):
    return Task(
        name,
        {
            "name": kind or name,
            "argv": [sys.executable, "-c", command],
            "inputs": {k: {"step": k, "output": "out"} for k in deps},
            "outputs": ["out"],
        },
        **options,
    )


def wait_until(predicate):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.01)
    raise AssertionError("Worker did not reach expected state")


def inventory(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}


class NativePool(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root)
        self.store.init()

    def pool(self, tasks, *, classes=(CPU,), limit=1, run="trial", **kw):
        return prepare(
            self.store,
            "experiment",
            run,
            tasks,
            cwd=self.root,
            directory=self.root / run,
            classes=classes,
            allocation_limit=limit,
            **kw,
        )

    def launch(self, pool, cpu=0, **options):
        process = pool.start_worker("cpu", cpus=[CPUS[cpu]], **options)

        def stop():
            if process.poll() is None:
                process.kill()
                process.wait()

        self.addCleanup(stop)
        return process

    def test_validate_graph_before_admission(self):
        bad = [
            [task("a", deps=("later",)), task("later")],
            [task("a", deps=("a",))],
            [task("a"), task("a")],
            [task("a", resources=Resources(cores=2))],
            [task("a", resources=Resources(memory=257))],
            [task("a", resources=Resources(gpu=1))],
            [task("a", resources=Resources(seconds=31))],
            [task("a", resources=Resources(cores=True))],
            [task("a", expand=True)],
        ]
        for graph in bad:
            with self.subTest(graph=graph), self.assertRaises(Error):
                self.pool(graph)
        for limit in (0, True, -2):
            with self.assertRaises(Error):
                self.pool([task("a")], limit=limit)
        self.assertFalse((self.root / "trial").exists())
        self.assertFalse(View(self.store).inventory)

    def test_mixed_class_plan_and_cap_are_read_only(self):
        tasks = [
            task("cpu"),
            task("gpu", resources=Resources(gpu=1)),
            task("ram", resources=Resources(memory=512)),
        ]
        classes = [CPU, WorkerClass("ram", 1, 512), WorkerClass("gpu", 1, 256, 1)]
        pool = self.pool(tasks, limit=3, classes=classes)
        before = inventory(self.root)
        self.assertEqual(set(pool.plan()["launch"]), {"ram", "cpu", "gpu"})
        self.assertEqual(set(pool.plan(["cpu", "ram"])["launch"]), {"gpu"})
        self.assertFalse(pool.plan(["cpu", "ram", "gpu"])["launch"])
        self.assertEqual(set(pool.status()["outstanding"]), {"cpu", "ram", "gpu"})
        self.assertEqual(pool.collect()["status"], "incomplete")
        with self.assertRaisesRegex(Error, "inventory"):
            pool.collect(expected=["cpu", "ram"])
        with self.assertRaisesRegex(Error, "outstanding"):
            pool.publish(self.store)
        self.assertEqual(inventory(self.root), before)
        with self.assertRaisesRegex(Error, "worker count"):
            pool.run_local(["cpu"] * 4)

    def test_loss_before_outcome_requires_deliberate_retry(self):
        marker = self.root / "marker"
        code = (
            f"from pathlib import Path\nimport time\np=Path({str(marker)!r})\n"
            "if not p.exists():\n p.touch()\n time.sleep(30)\n" + OK
        )
        pool = self.pool([task("paid", code), task("child", deps=("paid",))])
        first = self.launch(pool)
        wait_until(marker.exists)
        first.kill()
        first.wait(timeout=10)
        # The isolated child may still be writing a result as it dies. The
        # reader must neither reconcile the owner nor modify the project.
        events = pool.directory / "events"
        before = inventory(events), inventory(self.store.path)
        self.assertEqual(pool.status()["statuses"]["paid"], "running")
        self.assertEqual((inventory(events), inventory(self.store.path)), before)
        pool.recover()
        self.assertEqual(pool.run_local()["status"], "unknown_outcome")
        saved = pool.publish(self.store)
        self.assertEqual(saved["nodes"]["child"]["status"], "blocked")
        self.assertEqual(len(saved["nodes"]["paid"]["attempts"]), 1)
        with self.assertRaises(Error):
            pool.retry("paid", reason="")
        pool.retry("paid", reason="Operator confirmed no submission at the scheduler")
        self.assertEqual(pool.run_local()["status"], "succeeded")
        retried = pool.publish(self.store)
        self.assertEqual(len(retried["nodes"]["paid"]["attempts"]), 2)
        self.assertEqual(dispatch.inspect_run(self.store, saved["id"])["status"], "unknown_outcome")

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent allocations")
    def test_healthy_peer_takes_over_when_allocation_is_killed(self):
        marker = self.root / "worker"
        code = (
            f"from pathlib import Path\nimport time\np=Path({str(marker)!r})\n"
            "if not p.exists():\n p.touch()\n time.sleep(30)\n" + OK
        )
        pool = self.pool([task("safe", code, repeatable=True)], limit=2)
        old = self.launch(pool)
        wait_until(marker.exists)
        peer = self.launch(pool, 1)
        wait_until(lambda: len(pool.status()["workers"]) == 2)
        old.kill()
        old.wait(timeout=10)
        self.assertEqual(peer.wait(timeout=15), 0)
        report = pool.publish(self.store)
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(report["peak_allocations"], 2)
        self.assertEqual(sorted(w["state"] for w in report["workers"].values()), ["exited", "lost"])
        self.assertEqual(len(report["nodes"]["safe"]["attempts"]), 2)
        self.assertEqual(len(report["zero_work"]), 1)
        self.assertEqual(len(View(self.store).by_kind["attempt"]), 2)

    def test_finished_sidecar_is_recovered_without_second_launch(self):
        entered, release = self.root / "entered", self.root / "release"
        code = (
            f"from pathlib import Path\nimport time\nPath({str(entered)!r}).touch()\n"
            f"while not Path({str(release)!r}).exists(): time.sleep(0.01)\n" + OK
        )
        pool = self.pool([task("once", code)])
        proc = self.launch(pool)
        wait_until(entered.exists)
        proc.send_signal(signal.SIGSTOP)
        release.touch()
        wait_until(lambda: list((pool.directory / "results").glob("[0-9a-f]*")))
        proc.kill()
        proc.wait(timeout=10)
        pool.recover()
        self.assertEqual(pool.status()["status"], "succeeded")
        self.assertEqual(pool.run_local()["status"], "succeeded")
        saved = pool.publish(self.store)
        self.assertEqual(len(saved["nodes"]["once"]["attempts"]), 1)
        self.assertTrue(saved["nodes"]["once"]["fresh"])

    def test_recovery_rejects_success_if_its_output_went_missing_before_acceptance(self):
        marker, gate = self.root / "entered", self.root / "release"
        script = (
            f"from pathlib import Path\nimport time\nPath({str(marker)!r}).touch()\n"
            f"while not Path({str(gate)!r}).exists(): time.sleep(0.01)\n" + OK
        )
        pool = self.pool([task("external", script)])
        proc = self.launch(pool)
        wait_until(marker.exists)
        proc.send_signal(signal.SIGSTOP)
        running = pool.status()["running"]["external"]
        self.assertEqual(running["cpus"], [CPUS[0]])
        gate.touch()
        receipt = pool.result(running["token"])
        wait_until(receipt.exists)
        result = parse(receipt.read_bytes())
        (pool.directory / "blobs" / result["execution"]["outputs"]["out"]).unlink()
        proc.kill()
        proc.wait(timeout=10)
        pool.recover()
        self.assertEqual(pool.collect()["failures"], {"external": "invalid_receipt"})
        self.assertEqual(pool.publish(self.store)["status"], "unknown_outcome")

    def test_lost_link_reply_is_recognized_only_for_the_winning_inode(self):
        pool = self.pool([task("once")])
        journal = pool.journal()
        link = os.link

        def lose_reply(source, target):
            link(source, target)
            raise FileExistsError

        me = worker._identity(os.getpid())
        wid = "f" * 32
        info = {
            "host": "example",
            "pid": 42,
            "class": "cpu",
            "slurm": None,
            "cpus": [0],
            "numa": [[0, [0]]],
            "devices": [],
            "memory": 256,
            "boot_id": me["boot_id"],
            "start_ticks": 1,
            "facts": {},
            "start_mono": time.monotonic_ns(),
            "duration_ns": 10**10,
        }
        journal.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
        claim = planning.proposal(journal.state, wid)
        rival = pool.journal()
        rival.refresh()
        with patch("os.link", side_effect=lose_reply):
            self.assertTrue(journal.append(claim))
        self.assertFalse(rival.append(claim))
        self.assertEqual(pool.status()["running"]["once"]["token"], claim["token"])

    def test_plan_requires_startup_time_in_the_chosen_class(self):
        too_short = WorkerClass("short", 1, 128, walltime=2)
        pool = self.pool([task("a", resources=Resources(seconds=2))], classes=[too_short, CPU])
        self.assertEqual(pool.plan()["launch"], ["cpu"])
        self.assertEqual(pool.run_local()["status"], "succeeded")

    def test_invalid_claims_and_completions_are_rejected_before_publication(self):
        pool = self.pool([task("one")])
        journal = pool.journal()
        wid = "1" * 32
        info = {
            "host": "example",
            "pid": 42,
            "class": "cpu",
            "slurm": None,
            "cpus": [0],
            "numa": [[0, [0]]],
            "devices": [],
            "memory": 256,
            "boot_id": "test",
            "start_ticks": 1,
            "facts": {},
            "start_mono": time.monotonic_ns(),
            "duration_ns": 10**10,
        }
        journal.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
        claim = planning.proposal(journal.state, wid)
        for defect in (
            {"cpus": [1]},
            {"memory": -1},
            {"token": "?"},
            {"key": "1" * 64},
            {"op": "reuse", "source": {"task": "invented"}},
        ):
            with self.assertRaises(Error):
                journal.append(claim | defect)
            self.assertFalse(journal.next.exists())
            self.assertEqual(pool.status()["statuses"]["one"], "ready")
        self.assertTrue(journal.append(claim))
        invalid = [
            {"op": "leave", "worker": wid, "at": time.time_ns(), "reason": "busy"},
            {
                "op": "finish",
                "worker": wid,
                "at": time.time_ns(),
                "task": "one",
                "token": claim["token"],
                "outcome": "succeeded",
                "result": None,
            },
        ]
        for event in invalid:
            with self.assertRaises(Error):
                journal.append(event)
            self.assertFalse(journal.next.exists())
            self.assertEqual(pool.status()["running"]["one"]["token"], claim["token"])

    def test_busy_producer_excludes_all_followers_in_one_scheduling_pass(self):
        from praxic_evidence.engines import scheduling

        tasks = [task(f"a{i}", kind="same") for i in range(500)]
        tasks.append(task("z", OK + "\n# independent"))
        pool = self.pool(
            tasks,
            classes=[WorkerClass("cpu", 2, 256)],
            policy=Policy(reuse={"same": {"mode": "content"}}),
        )
        log = pool.journal()
        wid = "2" * 32
        info = {
            "host": "example",
            "pid": 42,
            "class": "cpu",
            "slurm": None,
            "cpus": [0, 1],
            "numa": [[0, [0, 1]]],
            "devices": [],
            "memory": 256,
            "boot_id": "test",
            "start_ticks": 1,
            "facts": {},
            "start_mono": time.monotonic_ns(),
            "duration_ns": 10**10,
        }
        log.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
        log.append(planning.proposal(log.state, wid))
        with patch.object(scheduling, "decide", wraps=scheduling.decide) as choose:
            offer = planning.proposal(log.state, wid)
            self.assertEqual(offer["task"], "z")
            self.assertEqual(choose.call_count, 1)
        log.append(offer)
        self.assertEqual(log.state.free(wid)[0], [])

    def test_full_length_worker_eviction_retries_on_exactly_one_fresh_allocation(self):
        marker = self.root / "first"
        code = (
            f"from pathlib import Path\nimport time\np=Path({str(marker)!r})\n"
            "if not p.exists():\n p.touch()\n time.sleep(20)\n" + OK
        )
        pool = self.pool(
            [task("safe", code, repeatable=True)],
            classes=[WorkerClass("cpu", 1, 256, walltime=3)],
            max_allocations=3,
        )
        report = pool.run_local()
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual(len(report["workers"]), 2)
        attempts = pool.publish(self.store)["nodes"]["safe"]["attempts"]
        self.assertEqual([a["status"] for a in attempts], ["walltime", "succeeded"])

    def test_drain_and_continue_preserves_completed_work(self):
        path = self.root / "active"
        slow = f"import time\nopen({str(path)!r},'w').close()\ntime.sleep(0.5)\n{OK}"
        pool = self.pool([task("a", slow), task("b", deps=("a",))], max_allocations=2)
        first = self.launch(pool)
        wait_until(path.exists)
        first.send_signal(signal.SIGUSR1)
        self.assertEqual(first.wait(timeout=15), 0)
        self.assertEqual(pool.status()["statuses"], {"a": "succeeded", "b": "ready"})
        self.assertEqual(pool.status()["status"], "incomplete")
        pool = Pool(pool.directory)
        self.assertEqual(pool.run_local()["status"], "succeeded")
        saved = pool.publish(self.store)
        self.assertEqual(len(saved["workers"]), 2)
        self.assertEqual(saved["peak_allocations"], 1)
        self.assertEqual([len(n["attempts"]) for n in saved["nodes"].values()], [1, 1])
        self.assertEqual(pool.publish(self.store)["id"], saved["id"])

    def test_bounded_continuation_does_not_start_overlong_work(self):
        pool = self.pool([task("long", resources=Resources(seconds=4))], max_allocations=1)
        self.assertEqual(self.launch(pool, seconds=2).wait(timeout=10), 0)
        self.assertEqual(pool.run_local()["status"], "incomplete")
        self.assertEqual(pool.plan()["remaining_allocations"], 0)
        self.assertEqual(pool.plan()["launch"], [])
        self.assertEqual(len(pool.collect()["zero_work"]), 1)
        self.assertFalse(pool.collect()["tasks"]["long"]["attempts"])

    def test_repeated_loss_stops_at_attempt_budget_and_preserves_signal(self):
        code = "import os, signal; os.kill(os.getpid(),signal.SIGKILL)"
        pool = self.pool([task("fragile", code, repeatable=True)], max_attempts=2)
        self.assertEqual(pool.run_local()["status"], "failed")
        report = pool.publish(self.store)
        attempts = report["nodes"]["fragile"]["attempts"]
        self.assertEqual([a["status"] for a in attempts], ["killed", "killed"])
        for a in attempts:
            run = self.store.get(a["execution"])
            self.assertEqual(run["signal"], signal.SIGKILL)
            self.assertFalse(run["oom"])

    def test_host_local_inputs_cannot_be_stolen(self):
        pool = self.pool([task("local", resources=Resources(host="other.invalid"))])
        self.assertEqual(self.launch(pool).wait(timeout=10), 0)
        self.assertEqual(pool.collect()["tasks"]["local"]["attempts"], [])
        self.assertEqual(pool.status()["status"], "incomplete")
        self.assertEqual(pool.plan()["unplaced"], ["local"])

    def test_two_workers_race_for_one_task_and_a_stale_completion_is_fenced(self):
        pool = self.pool([task("movable", repeatable=True)], limit=2)
        log = pool.journal()
        now = time.time_ns()
        me = worker._identity(os.getpid())
        owners = ["1" * 32, "2" * 32]
        for i, wid in enumerate(owners):
            info = {
                "host": f"host-{i}",
                "pid": 42,
                "class": "cpu",
                "slurm": None,
                "cpus": [0],
                "numa": [[0, [0]]],
                "devices": [],
                "memory": 256,
                "boot_id": me["boot_id"],
                "start_ticks": 1,
                "facts": {},
                "start_mono": time.monotonic_ns(),
                "duration_ns": 10**10,
            }
            self.assertTrue(log.append({"op": "join", "worker": wid, "at": now, "info": info}))
        barrier = threading.Barrier(2)

        def compete(wid):
            replica = pool.journal()
            event = planning.proposal(replica.refresh(), wid)
            barrier.wait(timeout=5)
            return replica.append(event), replica

        with ThreadPoolExecutor(max_workers=2) as threads:
            results = list(threads.map(compete, owners))
        self.assertEqual(sum(won for won, _ in results), 1)
        stale = next(replica for won, replica in results if won)
        a = log.refresh().running["movable"]
        self.assertTrue(
            log.append(
                {
                    "op": "lost",
                    "worker": a["worker"],
                    "at": time.time_ns(),
                    "reason": "lease expired",
                }
            )
        )
        replacement = next(wid for wid in owners if wid != a["worker"])
        self.assertTrue(log.append(planning.proposal(log.state, replacement)))
        self.assertNotEqual(log.state.running["movable"]["token"], a["token"])
        self.assertTrue(commit(pool.result(a["token"]), canonical({"error": "late report"})))
        self.assertFalse(
            stale.append(
                {
                    "op": "finish",
                    "worker": a["worker"],
                    "task": "movable",
                    "token": a["token"],
                    "outcome": "error",
                    "result": {"error": "late report"},
                    "at": time.time_ns(),
                }
            )
        )
        self.assertEqual(pool._read().running["movable"]["worker"], replacement)

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent CPU masks")
    def test_shared_waiters_do_not_occupy_cores(self):
        flag = self.root / "independent"
        step = (
            f"from pathlib import Path\nimport time\np=Path({str(flag)!r})\n"
            "for i in range(500):\n if p.exists(): break\n time.sleep(0.01)\n"
            "else: raise SystemExit(4)\n" + OK
        )
        tasks = [task(f"a{i}", step, kind="shared") for i in range(3)]
        tasks.append(task("independent", f"open({str(flag)!r},'w').close()\n{OK}"))
        pool = self.pool(
            tasks,
            classes=[WorkerClass("cpu", 2, 256)],
            policy=Policy(reuse={"shared": {"mode": "content"}}),
        )
        self.assertEqual(pool.run_local()["status"], "succeeded")
        report = pool.publish(self.store)
        self.assertEqual(sum(n["fresh"] for n in report["nodes"].values()), 2)
        self.assertEqual(len({report["nodes"][f"a{i}"]["execution"] for i in range(3)}), 1)

    def test_frozen_expansion_and_no_database_on_worker(self):
        branch = self.root / "expand.py"
        branch.write_text("def expand(task, outputs):\n assert outputs['out']==b'ok'\n return []\n")
        pool = self.pool([task("pilot", expand=True)], expand=branch)
        branch.write_text("raise RuntimeError('replacement must never run')\n")
        hidden = self.root / "offline"
        self.store.path.rename(hidden)
        try:
            self.assertEqual(pool.run_local()["status"], "succeeded")
            before = inventory(self.root)
            with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
                self.assertEqual(pool.collect(expected=["pilot"])["status"], "succeeded")
                pool.status()
                pool.plan()
            self.assertEqual(inventory(self.root), before)
            self.assertFalse(self.store.path.exists())
            self.assertFalse(list(pool.directory.rglob("*.db")))
        finally:
            hidden.rename(self.store.path)
        self.assertEqual(pool.publish(self.store)["nodes"]["pilot"]["children"], [])

    def test_impossible_dynamic_branch_is_recorded_and_never_queued(self):
        branch = self.root / "expand.py"
        branch.write_text(
            "from praxic_evidence.pool import Task, Resources\n"
            "def expand(task, outputs):\n"
            " return [Task('too_big', task.step, Resources(cores=100))]\n"
        )
        pool = self.pool([task("pilot", expand=True)], expand=branch)
        self.assertEqual(pool.run_local()["status"], "failed")
        self.assertIn("fits no worker", pool.status()["failures"]["pilot"])
        self.assertEqual(set(pool.publish(self.store)["nodes"]), {"pilot"})

    def test_recovery_rejects_a_decision_receipt_from_another_claim(self):
        entered, release = self.root / "entered", self.root / "release"
        script = self.root / "decision.py"
        script.write_text(
            "from pathlib import Path\nimport time\ndef expand(task, outputs):\n"
            f"    Path({str(entered)!r}).touch()\n"
            f"    while not Path({str(release)!r}).exists(): time.sleep(0.01)\n"
            "    return []\n"
        )
        pool = self.pool([task("seed", expand=True)], expand=script)
        owner = self.launch(pool)
        wait_until(entered.exists)
        owner.send_signal(signal.SIGSTOP)
        claim = pool.status()["running"]["seed"]
        self.assertEqual(claim["action"], "expand")
        # A foreign decision would silently end the branch if its path alone
        # were sufficient to establish ownership.
        bad = {"end": time.monotonic_ns(), "token": "0" * 32, "children": []}
        self.assertTrue(commit(pool.result(claim["token"]), canonical(bad)))
        owner.kill()
        owner.wait(timeout=10)
        pool.recover()
        release.touch()
        self.assertEqual(pool.run_local()["status"], "succeeded")
        seed = pool.collect()["tasks"]["seed"]
        self.assertEqual([d["status"] for d in seed["decisions"]], ["invalid_receipt", "succeeded"])
        self.assertEqual(len(seed["attempts"]), 1)

    def test_bad_receipt_is_quarantined_before_journal_publication(self):
        for i, bad in enumerate((b"broken JSON", b"42", canonical({"end": 1, "affinity": [999]}))):
            pool = self.pool([task("unreconciled")], run=f"bad-{i}")
            journal = pool.journal()
            me = worker._identity(os.getpid())
            wid = "b" * 32
            info = {
                "host": os.uname().nodename,
                "pid": 2**30,
                "class": "cpu",
                "slurm": None,
                "cpus": [0],
                "numa": [[0, [0]]],
                "devices": [],
                "memory": 256,
                "boot_id": me["boot_id"],
                "start_ticks": 1,
                "facts": {},
                "start_mono": time.monotonic_ns(),
                "duration_ns": 10**10,
            }
            journal.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
            journal.append(planning.proposal(journal.state, wid))
            claim = journal.state.running["unreconciled"]
            commit(pool.result(claim["token"]), bad)
            pool.recover()
            self.assertEqual(pool.status()["status"], "unknown_outcome")
            self.assertEqual(pool.collect()["failures"], {"unreconciled": "invalid_receipt"})
            self.assertEqual(pool.publish(self.store)["status"], "unknown_outcome")

    def test_unreconciled_producer_does_not_run_again_under_an_alias(self):
        marker = self.root / "count"
        code = (
            f"from pathlib import Path\nimport os, signal\ncount=Path({str(marker)!r})\n"
            "with count.open('a') as f: f.write('x')\n"
            "if count.read_text()=='x': os.kill(os.getpid(),signal.SIGKILL)\n" + OK
        )
        pool = self.pool(
            [task("a", code), task("b", code), task("c")],
            policy=Policy(reuse={"*": {"mode": "content"}}),
            failure_mode="continue_on_error",
        )
        status = pool.run_local()
        self.assertEqual(
            status["statuses"], {"a": "unknown_outcome", "b": "blocked", "c": "succeeded"}
        )
        self.assertEqual(marker.read_text(), "x")
        blocked = pool.publish(self.store)["nodes"]["b"]
        self.assertEqual(blocked["blocked_by"], "a")
        self.assertFalse(blocked["attempts"])
        pool.retry("a", reason="Verified that no external work is outstanding")
        self.assertEqual(pool.run_local()["status"], "succeeded")
        nodes = pool.publish(self.store)["nodes"]
        self.assertEqual(nodes["b"]["execution"], nodes["a"]["execution"])
        self.assertTrue(nodes["b"]["cached"])
        self.assertEqual(
            nodes["a"]["retries"][0]["reason"], "Verified that no external work is outstanding"
        )
        self.assertEqual(marker.read_text(), "xx")

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent CPU masks")
    def test_retry_on_another_affinity_rechecks_the_waiting_followers_identity(self):
        marker = self.root / "entered"
        code = (
            f"from pathlib import Path\nimport os, signal\np=Path({str(marker)!r})\n"
            "if not p.exists():\n p.touch()\n os.kill(os.getpid(),signal.SIGKILL)\n" + OK
        )
        pool = self.pool(
            [task("a", code), task("b", code)],
            policy=Policy(
                record=["affinity"], reuse={"*": {"mode": "content", "match": ["affinity"]}}
            ),
            failure_mode="continue_on_error",
        )
        self.assertEqual(pool.run_local(cpus=CPUS[:1])["statuses"]["b"], "blocked")
        pool.retry("a", reason="No external submission was accepted")
        self.assertEqual(pool.run_local(cpus=CPUS[1:2])["counts"], {"succeeded": 2})
        nodes = pool.publish(self.store)["nodes"]
        self.assertEqual(nodes["a"]["execution"], nodes["b"]["execution"])
        self.assertEqual(nodes["b"]["facts"]["affinity"], [CPUS[1]])

    def test_command_overrun_is_not_charged_as_class_overhead(self):
        from praxic_evidence.pool.budget import SECOND

        pool = self.pool([task("slow"), task("next", deps=["slow"])])
        self.assertEqual(pool.run_local()["status"], "succeeded")
        replay = pool.journal().state
        for event in pool._read().history:
            if event["op"] == "finish":
                break
            replay.apply(event)
        # Simulate a 20s command despite a 1s estimate, with 100ms of
        # wrapper work. The next task can still use the remaining time.
        start = replay.running["slow"]["mono"]
        run = event["result"]["execution"]
        run.update(started_monotonic_ns=start, elapsed_ns=20 * SECOND)
        end = event["result"]["end"] = start + 20 * SECOND + SECOND // 10
        replay.apply(event)
        self.assertEqual(replay.hints.overheads["cpu"], SECOND // 10)
        with patch("time.monotonic_ns", return_value=end):
            self.assertEqual(planning.proposal(replay, event["worker"])["task"], "next")

    def test_local_supplier_does_not_replan_for_a_running_task_without_demand(self):
        pool = self.pool([task("one", "import time; time.sleep(0.2)\n" + OK)], limit=2)
        plan = planning.plan

        def check_demand(state, *args, **kwargs):
            if "local_classes" in kwargs:
                self.assertTrue(state.ready)
            return plan(state, *args, **kwargs)

        with patch.object(planning, "plan", side_effect=check_demand):
            self.assertEqual(pool.run_local()["status"], "succeeded")

    def test_late_claim_must_cover_observed_wrapper_time_as_well_as_command_estimate(self):
        from praxic_evidence.pool.budget import SECOND

        pool = self.pool([task("first"), task("second", deps=["first"])])
        self.assertEqual(pool.run_local()["status"], "succeeded")
        # Replay up to the second claim. With 1.5 s remaining the one-second
        # estimate alone fits, but it no longer covers measured launch costs.
        replay = pool.journal().state
        for event in pool._read().history:
            if event["op"] == "start" and event["task"] == "second":
                break
            replay.apply(event)
        wid = event["worker"]
        w = replay.workers[wid]
        late = w["start_mono"] + w["duration_ns"] - 3 * SECOND // 2
        self.assertGreater(replay.hints.overheads["cpu"], 0)
        with patch("time.monotonic_ns", return_value=late):
            self.assertIsNone(planning.proposal(replay, wid))
        with self.assertRaisesRegex(Error, "walltime"):
            replay.apply({**event, "mono": late})
        # A previous scheduler could safely have admitted it without a buffer.
        replay.apply({**event, "mono": late, "timeout_ms": 1500})

    def test_argument_too_long_is_a_permanent_launch_failure(self):
        t = task("one", repeatable=True)
        t.step["argv"].append("x" * (32 * os.sysconf("SC_PAGE_SIZE")))
        pool = self.pool([t])
        self.assertEqual(pool.run_local()["status"], "failed")
        (attempt,) = pool.collect()["tasks"]["one"]["attempts"]
        self.assertEqual(attempt["status"], "launch_failed")
        self.assertIn("E2BIG", attempt["result"]["execution"]["error"])
        report = pool.publish(self.store)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_live_payload_enforces_the_prepared_stream_limit(self):
        from praxic_evidence import capture

        with patch.object(capture, "MAX_STREAM_BYTES", 3):
            pool = self.pool([task("one", "print('1234')\n" + OK)])
        self.assertEqual(pool.run_local()["status"], "failed")
        run = pool.collect()["tasks"]["one"]["attempts"][0]["result"]["execution"]
        self.assertEqual(run["status"], "output_error")
        self.assertEqual(run["stdout_bytes"], 5)
        self.assertEqual(pool.blob(run["stdout_blob"]), b"123")
        self.assertIn("exceeded 3 bytes", run["error"])
        report = pool.publish(self.store)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_replay_does_not_depend_on_live_policy_or_later_runner_defaults(self):
        from praxic_evidence import capture
        from praxic_evidence.engines import payload
        from praxic_evidence.pool.budget import Budget

        decision = self.root / "expand.py"
        decision.write_text("def expand(task, outputs): return []")
        pool = self.pool(
            [task("one", expand=True, expand_memory=120, expand_timeout=7)],
            expand=decision,
            max_compute_seconds=15,
        )
        self.assertEqual(pool.run_local()["status"], "succeeded")
        report = pool.publish(self.store)
        expansion = pool.collect()["tasks"]["one"]["decisions"][0]
        self.assertEqual(expansion["memory"], 120)
        self.assertEqual(expansion["timeout_ms"], 7000)
        with (
            patch.object(planning, "Hints", side_effect=AssertionError("live reader only")),
            patch.object(planning, "assign", side_effect=AssertionError("new placement heuristic")),
            patch.object(planning, "memory", side_effect=AssertionError("new OOM policy")),
            patch.object(Budget, "propose_timeout", side_effect=AssertionError("new time share")),
            patch.object(planning, "available_ns", side_effect=AssertionError("new overhead")),
            patch.object(payload, "THREAD_VARIABLES", ("DIFFERENT_THREADS",)),
            patch.object(capture, "MAX_STREAM_BYTES", 1),
            patch.object(capture, "GRACE_NS", 1),
        ):
            self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_historical_claim_can_choose_a_different_safe_assignment(self):
        pool = self.pool([task("one")], classes=[WorkerClass("cpu", 2, 256)])
        journal = pool.journal()
        wid = "1" * 32
        info = {
            "host": "remote",
            "pid": 42,
            "class": "cpu",
            "slurm": None,
            "cpus": [0, 1],
            "numa": [[0, [0, 1]]],
            "devices": [],
            "memory": 256,
            "boot_id": "test",
            "start_ticks": 1,
            "facts": {},
            "start_mono": time.monotonic_ns(),
            "duration_ns": 10**10,
        }
        # The remote wall clock is a day behind. Its own elapsed time is authoritative.
        journal.append(
            {"op": "join", "worker": wid, "at": time.time_ns() - 86400 * 10**9, "info": info}
        )
        self.assertGreater(planning.snapshot(journal.state)[1].slots[0].remaining, 8)
        claim = planning.proposal(journal.state, wid)
        for defect in ({"cpus": [1, 1]}, {"memory": 1}, {"memory": 257}, {"timeout_ms": 10001}):
            with self.assertRaises(Error):
                journal.append(claim | defect)
        self.assertTrue(journal.append(claim | {"cpus": [1], "memory": 180}))
        self.assertEqual(pool._read().free(wid), ([0], [], 76))

    def test_walltime_eviction_and_termination_have_different_retry_estimates(self):
        for reason in ("walltime", "interrupted"):
            with self.subTest(reason):
                marker = self.root / f"{reason}.marker"
                code = (
                    f"from pathlib import Path\nimport time\np=Path({str(marker)!r})\n"
                    "if not p.exists():\n p.touch()\n time.sleep(30)\n" + OK
                )
                pool = self.pool(
                    [task("safe", code, repeatable=True)], run=reason, max_allocations=2
                )
                proc = self.launch(pool, seconds=2 if reason == "walltime" else 20)
                wait_until(marker.exists)
                if reason == "interrupted":
                    proc.terminate()
                self.assertEqual(proc.wait(timeout=10), 0)
                row = pool.collect()["tasks"]["safe"]
                self.assertEqual(row["attempts"][0]["status"], reason)
                self.assertEqual(row["min_runtime"] > 0, reason == "walltime")
                self.assertEqual(pool.run_local()["status"], "succeeded")
                attempts = pool.publish(self.store)["nodes"]["safe"]["attempts"]
                self.assertEqual([a["status"] for a in attempts], [reason, "succeeded"])

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent CPU masks")
    def test_silent_live_owner_is_fenced_and_cannot_replace_the_result(self):
        marker = self.root / "paused"
        code = (
            f"from pathlib import Path\nimport time\np=Path({str(marker)!r})\n"
            "if not p.exists():\n p.touch()\n time.sleep(30)\n" + OK
        )
        pool = self.pool([task("repeat", code, repeatable=True)], limit=2, lease_seconds=1)
        old = self.launch(pool)
        wait_until(marker.exists)
        old.send_signal(signal.SIGSTOP)
        peer = self.launch(pool, 1)
        try:
            self.assertEqual(peer.wait(timeout=12), 0)
            accepted = pool.collect()["tasks"]["repeat"]
            self.assertEqual(accepted["status"], "succeeded")
        finally:
            old.send_signal(signal.SIGCONT)
        self.assertEqual(old.wait(timeout=8), 0)
        self.assertEqual(pool.collect()["tasks"]["repeat"], accepted)
        self.assertEqual(len(pool.publish(self.store)["nodes"]["repeat"]["attempts"]), 2)

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent CPU masks")
    def test_mixed_workers_prefer_constrained_work_and_wait_for_compatible_children(self):
        high = WorkerClass("high", 1, 512)
        tasks = [task("heavy", resources=Resources(memory=384)), task("small", deps=("heavy",))]
        pool = self.pool(tasks, limit=2, classes=[CPU, high])
        ordinary = self.launch(pool)
        wait_until(lambda: pool.status()["workers"])
        time.sleep(0.1)
        self.assertIsNone(ordinary.poll())
        other = pool.start_worker("high", cpus=[CPUS[1]])
        try:
            self.assertEqual(ordinary.wait(timeout=10), 0)
            self.assertEqual(other.wait(timeout=10), 0)
        finally:
            if other.poll() is None:
                other.kill()
                other.wait()
        saved = pool.publish(self.store)
        for name, cls in (("heavy", "high"), ("small", "cpu")):
            token = saved["nodes"][name]["allocation"]["worker"]
            self.assertEqual(saved["workers"][token]["class"], cls)

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent CPU masks")
    def test_measured_memory_peak_reduces_later_concurrency(self):
        work = "buffer = bytearray(48 * 1024**2)\n" + OK
        tasks = [
            task(name, work, deps=deps, kind="solver", resources=Resources(memory=16))
            for name, deps in (("size", ()), ("left", ("size",)), ("right", ("size",)))
        ]
        pool = self.pool(tasks, classes=[WorkerClass("cpu", 2, 96)])
        self.assertEqual(pool.run_local()["status"], "succeeded")
        rows = pool.collect()["tasks"]
        sample, first, second = [rows[k]["attempts"][0] for k in ("size", "left", "right")]
        self.assertGreater(sample["result"]["peak_mib"], 48)
        self.assertGreater(first["memory"], 48)
        self.assertGreater(second["memory"], 48)
        self.assertGreaterEqual(second["mono"], first["result"]["end"])
        self.assertEqual(pool.publish(self.store)["status"], "succeeded")

    def test_auto_plan_can_start_a_matching_host_only_task(self):
        host = os.uname().nodename
        pool = self.pool([task("here", resources=Resources(host=host))])
        self.assertEqual(pool.run_local()["status"], "succeeded")
        self.assertEqual(pool.publish(self.store)["nodes"]["here"]["allocation"]["hostname"], host)

    def test_auto_plan_prefers_a_class_that_fits_the_actual_local_budget(self):
        cheap = WorkerClass("many", 4, 128)
        pool = self.pool([task("one")], classes=[CPU, cheap])
        self.assertEqual(pool.plan()["launch"], ["many"])
        report = pool.run_local(cpus=CPUS[:1])
        self.assertEqual(report["status"], "succeeded")
        self.assertEqual([w["class"] for w in report["workers"].values()], ["cpu"])

    @unittest.skipUnless(len(CPUS) >= 2, "needs two independent CPU masks")
    def test_local_supply_grows_after_fanout_and_respects_host_memory(self):
        code = "import time\ntime.sleep(0.35)\n" + OK
        for memory, peak in ((256, 1), (512, 2)):
            with self.subTest(memory):
                pool = self.pool(
                    [
                        task("seed"),
                        task("one", code, deps=["seed"]),
                        task("two", code, deps=["seed"]),
                    ],
                    run=f"ram-{memory}",
                    limit=2,
                )
                self.assertEqual(pool.plan()["launch"], ["cpu"])
                self.assertEqual(pool.run_local(memory=memory)["peak_allocations"], peak)
                self.assertEqual(pool.publish(self.store)["status"], "succeeded")

    def test_pending_scheduler_job_keeps_its_slot_during_local_resume(self):
        from praxic_evidence.pool import slurm

        pool = self.pool([task("seed")])
        with slurm._locked(pool):
            slurm._save(
                pool, [{"state": "UNKNOWN", "name": "pending", "class": "cpu", "job_id": None}]
            )
        with self.assertRaisesRegex(Error, "Outstanding Slurm"):
            pool.run_local()
        before = os.sched_getaffinity(0)
        with patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "2"}, clear=True):
            with self.assertRaisesRegex(Error, "Slurm submissions already reserve"):
                pool.worker("cpu")
            self.assertEqual(os.environ["CUDA_VISIBLE_DEVICES"], "2")
            self.assertEqual(os.sched_getaffinity(0), before)
        self.assertFalse(pool.status()["workers"])
        self.assertEqual(pool.plan()["launch"], [])

    def test_tighter_lifetime_budget_wins_over_concurrent_cap(self):
        pool = self.pool([task(f"task{i}") for i in range(5)], limit=4, max_allocations=1)
        self.assertEqual(pool.plan()["launch"], ["cpu"])
        self.assertEqual(len(pool.run_local()["workers"]), 1)
        self.assertEqual(pool.collect()["counts"], {"succeeded": 5})

    def test_mixed_class_placement_and_starved_class_turnover_are_live_actions(self):
        from praxic_evidence.pool.budget import SECOND

        pool = self.pool(
            [task("a_plain"), task("z_heavy", resources=Resources(memory=480))],
            limit=2,
            classes=[CPU, WorkerClass("high", 1, 512)],
            starvation_seconds=1,
        )
        log = pool.journal()
        cpu, high = "1" * 32, "2" * 32
        now = time.time_ns()
        for i, (wid, cls, memory) in enumerate(((cpu, "cpu", 256), (high, "high", 512))):
            wc = log.state.classes[cls]
            info = {
                "host": f"host-{i}",
                "pid": 42,
                "class": cls,
                "slurm": None,
                "cpus": [0],
                "numa": [[0, [0]]],
                "devices": [],
                "memory": memory,
                "boot_id": "test",
                "start_ticks": 1,
                "facts": {},
                "start_mono": time.monotonic_ns() - 3 * SECOND,
                "duration_ns": wc.walltime * SECOND,
            }
            log.append({"op": "join", "worker": wid, "at": now - 3 * SECOND, "info": info})
        self.assertEqual(planning.proposal(log.state, high)["task"], "z_heavy")
        self.assertEqual(planning.proposal(log.state, cpu)["task"], "a_plain")
        # A busy worker must see the same turnover decision as the pool planner.
        log.append({"op": "leave", "worker": high, "at": now, "reason": "retired"})
        log.append(planning.proposal(log.state, cpu))
        another = {**info, "class": "cpu", "memory": 256, "duration_ns": 30 * SECOND}
        log.append({"op": "join", "worker": "3" * 32, "at": now - 3 * SECOND, "info": another})
        self.assertEqual(planning.proposal(log.state, "3" * 32)["op"], "drain")

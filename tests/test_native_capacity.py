"""Admission when an allocation still holds a seat but cannot take more work."""

import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.pool import Resources, WorkerClass, planning, prepare, ranks, runtime, slurm
from praxic_evidence.pool.journal import Lease, Spool
from praxic_evidence.store import Error, Store
from tests.test_native_pool import CPU, CPUS, OK, task, wait_until


class WorkerLease(unittest.TestCase):
    def setUp(self):
        spool = Spool(self.enterContext(tempfile.TemporaryDirectory()))
        spool.create()
        self.lease = Lease(spool, "1" * 32)

    def test_start_repairs_empty_directory_and_never_resets_a_marker(self):
        directory = self.lease.directory
        directory.mkdir()
        self.lease.start()
        self.assertEqual(self.lease.generation(), 0)
        self.assertTrue(self.lease.advance(0))
        self.lease.start()
        self.assertEqual(os.listdir(directory), ["1"])
        self.assertTrue(self.lease.advance(1, expire=True))
        self.lease.start()
        self.assertEqual(os.listdir(directory), ["expired"])
        self.assertIsNone(self.lease.generation())

    def test_join_and_expiry_are_durable_even_after_a_lost_reply(self):
        directory = self.lease.directory
        synced = []

        def observe(fd):
            synced.append(Path(os.readlink(f"/proc/self/fd/{fd}")))

        with patch.object(os, "fsync", side_effect=observe):
            self.lease.start()
            self.assertEqual(synced, [directory, directory.parent])
            synced.clear()
            self.assertTrue(self.lease.advance(0))
            self.assertFalse(self.lease.advance(0, expire=True))
            self.assertFalse(synced)
            self.assertTrue(self.lease.advance(1, expire=True))
            self.assertEqual(synced, [directory])
            synced.clear()
            self.assertTrue(self.lease.advance(1, expire=True))
            self.assertEqual(synced, [directory])

    def test_generation_waits_for_visibility_and_a_consistent_listing(self):
        with (
            patch.object(os, "listdir", side_effect=[FileNotFoundError(), [], ["0", "1"], ["1"]]),
            patch.object(time, "sleep") as pause,
        ):
            self.assertEqual(self.lease.generation(), 1)
        self.assertEqual(pause.call_count, 3)
        self.assertTrue(all(call.args[0] > 0 for call in pause.call_args_list))

    def test_one_shot_read_tolerates_directory_lag_beyond_150_ms(self):
        delays = []

        def listing(path):
            if sum(delays) < 0.5:
                raise FileNotFoundError
            return ["4"]

        with (
            patch.object(os, "listdir", side_effect=listing),
            patch.object(time, "sleep", delays.append),
        ):
            self.assertEqual(self.lease.generation(), 4)

    def test_missing_and_malformed_leases_fail_as_corrupt(self):
        for names in (None, [], ["0", "expired"], ["01"]):
            with (
                self.subTest(names=names),
                patch.object(
                    os,
                    "listdir",
                    return_value=names,
                    side_effect=FileNotFoundError if names is None else None,
                ),
                patch.object(time, "sleep") as pause,
                self.assertRaisesRegex(Error, "worker lease") as raised,
            ):
                self.lease.generation()
            self.assertEqual(raised.exception.code, "corrupt")
            self.assertGreater(pause.call_count, 0)


class Capacity(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def pool(self, tasks, classes, *, limit=2, budget=2, **settings):
        return prepare(
            self.store,
            "experiment",
            "trial",
            tasks,
            cwd=self.root,
            directory=self.root / "trial",
            classes=classes,
            allocation_limit=limit,
            max_allocations=budget,
            **settings,
        )

    @unittest.skipUnless(len(CPUS) >= 2, "needs a worker with two CPUs")
    def test_fail_fast_while_an_expiring_worker_finishes_another_command(self):
        release = self.root / "release"
        slow = (
            "from pathlib import Path\nimport time\n"
            f"while not Path({str(release)!r}).exists(): time.sleep(0.01)\n" + OK
        )
        pool = self.pool(
            [
                task("slow", slow, resources=Resources(seconds=10)),
                task("fail", "raise SystemExit(1)"),
            ],
            [WorkerClass("cpu", 2, 256, walltime=30, queue_delay=40)],
        )
        proc = pool.start_worker("cpu", cpus=CPUS[:2])
        try:
            wait_until(lambda: pool.status()["failures"])
            status = pool.status()
            self.assertTrue(status["stopped"])
            self.assertFalse(status["complete"])
            self.assertEqual(list(status["running"]), ["slow"])
            self.assertEqual(pool.plan()["launch"], [])
            with (
                patch.object(slurm, "_launch") as submit,
                patch.object(pool, "start_worker") as start,
            ):
                self.assertEqual(slurm.submit(pool)["reason"], "waiting")
                self.assertTrue(pool.run_local(["cpu"])["stopped"])
                submit.assert_not_called()
                start.assert_not_called()
        finally:
            release.touch()
            proc.wait(timeout=15)
        self.assertEqual(pool.status()["status"], "failed")

    def stop(self, pool):
        pool.journal().append(
            {"op": "cancel", "at": time.time_ns(), "reason": "done", "force": False}
        )

    def test_slurm_stops_between_requests_in_one_batch(self):
        pool = self.pool([task("one"), task("two")], [CPU])

        def stop(*args):
            self.stop(pool)
            return "SUBMITTED"

        with patch.object(slurm, "_launch", side_effect=stop) as launch:
            self.assertEqual(pool.plan()["launch"], ["cpu", "cpu"])
            self.assertEqual(slurm.submit(pool)["reason"], "submitted")
            launch.assert_called_once()

    @unittest.skipUnless(len(CPUS) >= 2, "needs two local workers")
    def test_local_stops_between_requests_in_one_batch(self):
        pool = self.pool([task("one"), task("two")], [CPU])
        start = pool.start_worker

        def stop(*args, **kwargs):
            self.stop(pool)
            return start(*args, **kwargs)

        with patch.object(pool, "start_worker", side_effect=stop) as launch:
            self.assertEqual(pool.run_local(["cpu", "cpu"])["status"], "cancelled")
            launch.assert_called_once()

    def test_local_supplier_binds_a_process_to_its_own_join_before_admission(self):
        pool = self.pool([task("one")], [CPU])
        with patch.object(pool, "start_worker", wraps=pool.start_worker) as launch:
            result = pool.run_local()
        token = launch.call_args.kwargs["_worker_id"]
        self.assertEqual(list(result["workers"]), [token])
        self.assertEqual(result["workers"][token]["completed"], 1)

    def test_foreign_controller_cannot_cancel_before_ledger_check(self):
        pool = self.pool([task("one")], [CPU])
        with (
            slurm.supplier(pool, local=True),
            patch.object(slurm.socket, "gethostname", return_value="other-login-host"),
            self.assertRaisesRegex(Error, "control commands"),
        ):
            pool.cancel(reason="stop early")
        self.assertIsNone(pool.status()["cancellation"])

    def occupied(self, *, delay=0, job=None, flexible=False, second=OK, **settings):
        nodes = (job or {}).get("nodes", 1)
        first = WorkerClass(
            "a", 1, 128, walltime=30, queue_delay=delay, max_concurrent=1, nodes=nodes
        )
        tasks = [task("first", resources=Resources(worker_class="a", nodes=nodes), repeatable=True)]
        tasks.append(
            task("second", second, resources=Resources(worker_class=None if flexible else "cpu"))
        )
        pool = self.pool(tasks, [first, CPU], **settings)
        journal = pool.journal()
        wid = "1" * 32
        info = {
            "class": "a",
            "host": "remote",
            "pid": 42,
            "slurm": job,
            "cpus": [0],
            "numa": [[0, [0]]],
            "devices": [],
            "memory": 128,
            "boot_id": "test",
            "start_ticks": 1,
            "facts": {},
            "start_mono": time.monotonic_ns(),
            "duration_ns": 30 * 10**9,
        }
        if nodes > 1:
            info["launcher"] = {
                "executable": "/test/srun",
                "executable_target": "/test/srun",
                "executable_digest": "a" * 64,
            }
        journal.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
        return pool, journal, wid

    def running_step(self, **settings):
        pool, journal, wid = self.occupied(
            job={"job_id": 42, "cluster": "producer", "nodes": 2}, **settings
        )
        self.assertTrue(journal.append(planning.proposal(journal.state, wid)))
        token = journal.state.running["first"]["token"]
        folder = ranks.step_folder(pool.directory, token)
        (folder / "ranks").mkdir(parents=True)
        (folder / "command.json").write_text("{}")
        seen = {wid: (0, time.monotonic() - pool.manifest["lease_seconds"] - 1)}
        return pool, journal, wid, seen, folder

    def test_sweeps_do_not_sleep_or_expire_a_temporarily_unreadable_lease(self):
        pool, journal, wid = self.occupied(lease_seconds=2)
        seen = {wid: (0, 0.0)}
        with (
            patch.object(time, "monotonic") as clock,
            patch.object(time, "sleep", side_effect=AssertionError("blocked heartbeat")),
            patch.object(
                os,
                "listdir",
                side_effect=[FileNotFoundError(), [], ["0", "1"], ["0"], ["0"], ["0"]],
            ),
        ):
            for now in (10, 10.5, 11, 11.5, 13):
                clock.return_value = now
                runtime.recover(pool, journal, seen=seen)
                self.assertEqual(journal.state.workers[wid]["state"], "active")
            clock.return_value = 13.5
            runtime.recover(pool, journal, seen=seen)
            self.assertEqual(journal.state.workers[wid]["state"], "lost")

    def test_persistent_missing_lease_reports_corruption_without_fencing(self):
        pool, journal, wid = self.occupied(lease_seconds=2)
        seen = {}
        with (
            patch.object(time, "monotonic") as clock,
            patch.object(time, "sleep", side_effect=AssertionError("blocked heartbeat")),
            patch.object(os, "listdir", return_value=[]),
        ):
            clock.return_value = 10
            runtime.recover(pool, journal, seen=seen)
            clock.return_value = 12
            with self.assertRaisesRegex(Error, "worker lease") as raised:
                runtime.recover(pool, journal, seen=seen)
        self.assertEqual(raised.exception.code, "corrupt")
        self.assertEqual(journal.state.workers[wid]["state"], "active")
        self.assertEqual(Lease(pool, wid).generation(), 0)

    def test_recover_finishes_expiry_after_observer_dies_before_recording_loss(self):
        pool, journal, wid = self.occupied()
        lease = runtime.Lease(pool, wid)
        self.assertTrue(lease.advance(0, expire=True))
        self.assertFalse(lease.advance(0))
        self.assertEqual(journal.state.workers[wid]["state"], "active")
        pool.recover()
        self.assertEqual(journal.refresh().workers[wid]["state"], "lost")

    def test_recovery_does_not_journal_loss_until_expiry_is_durable(self):
        pool, journal, wid = self.occupied()
        seen = {wid: (0, time.monotonic() - pool.manifest["lease_seconds"] - 1)}
        with patch.object(os, "fsync", side_effect=OSError("sync failed")):
            with self.assertRaisesRegex(OSError, "sync failed"):
                runtime.recover(pool, journal, seen=seen)
            # A second observer sees the rename and must sync it before proceeding.
            with self.assertRaisesRegex(OSError, "sync failed"):
                pool.recover()
        self.assertEqual(journal.refresh().workers[wid]["state"], "active")
        pool.recover()
        self.assertEqual(journal.refresh().workers[wid]["state"], "lost")

    def test_heartbeat_winning_a_recovery_race_keeps_steps_alive(self):
        pool, journal, wid, seen, folder = self.running_step()
        advance = runtime.Lease.advance

        def race(lease, generation, *, expire):
            self.assertTrue(expire)
            self.assertTrue(advance(lease, generation))
            return advance(lease, generation, expire=True)

        with (
            patch.object(runtime.Lease, "advance", autospec=True, side_effect=race) as fence,
            patch.dict(os.environ, SLURM_CLUSTER_NAME="producer"),
            patch.object(ranks, "_cancel") as cancel,
        ):
            runtime.recover(pool, journal, seen=seen)
            fence.assert_called_once()
            cancel.assert_not_called()
        self.assertEqual(journal.state.workers[wid]["state"], "active")
        self.assertTrue((folder / "command.json").exists())

    def test_login_recovery_targets_the_producer_cluster(self):
        pool, journal, wid, seen, folder = self.running_step()
        with (
            patch.object(ranks, "_cancel", return_value=set()) as cancel,
            patch.dict(os.environ, {}, clear=True),
        ):
            os.environ["SLURM_CLUSTER_NAME"] = "elsewhere"
            runtime.recover(pool, journal, seen=seen)
            self.assertEqual(journal.state.workers[wid]["state"], "lost")
            self.assertFalse((folder / "command.json").exists())
            self.assertTrue((folder / "ranks").is_dir())
            cancel.assert_not_called()
            del os.environ["SLURM_CLUSTER_NAME"]
            pool.recover()
            cancel.assert_called_once()
            self.assertEqual(cancel.call_args.args[1], 42)
            self.assertEqual(cancel.call_args.kwargs["clusters"], ["--clusters=producer"])
            self.assertFalse(folder.exists())

    def test_foreign_follower_never_controls_the_step_even_on_the_same_cluster(self):
        pool, journal, _, seen, folder = self.running_step()
        with (
            patch.object(ranks, "_cancel") as cancel,
            patch.dict(os.environ, SLURM_CLUSTER_NAME="producer"),
        ):
            runtime.recover(pool, journal, seen=seen, foreign=True)
            cancel.assert_not_called()
            self.assertTrue((folder / "command.json").exists())
            pool.recover(finished_jobs={42})
            cancel.assert_not_called()
            self.assertFalse(folder.exists())

    def test_blocked_peer_cancellation_does_not_stall_the_worker_lease(self):
        pool, _, first, _, folder = self.running_step(
            second="import time; time.sleep(1); " + OK, lease_seconds=1
        )
        self.assertTrue(Lease(pool, first).advance(0, expire=True))
        pulse = threading.Event()
        advance = Lease.advance

        def heartbeat(lease, *args, **kwargs):
            result = advance(lease, *args, **kwargs)
            pulse.set()
            return result

        def cancel(*args, **kwargs):
            self.assertTrue(pulse.wait(5), "worker blocked on peer cleanup")
            return set()

        with (
            patch.object(Lease, "advance", heartbeat),
            patch.object(ranks, "_cancel", side_effect=cancel) as cancellation,
            patch.dict(os.environ, SLURM_CLUSTER_NAME="producer"),
        ):
            pool.worker("cpu")
        cancellation.assert_called_once()
        self.assertFalse(folder.exists())

    def test_worker_with_unconfirmed_step_cleanup_drains_before_reusing_cpus(self):
        pool, journal, wid, _, folder = self.running_step()
        token = journal.state.running["first"]["token"]
        processes = {token: ("first", None, None)}
        cleanup = Future()
        cleanup.set_result(False)
        stopping = {token: ("interrupted", cleanup)}
        runtime._poll(pool, journal, processes, None, None, stopping)
        self.assertFalse(processes)
        self.assertEqual(journal.state.workers[wid]["state"], "draining")
        self.assertFalse(journal.state.running)
        self.assertTrue(folder.exists())
        pool.recover(finished_jobs={42})
        self.assertFalse(folder.exists())

    def test_terminal_job_can_be_cleaned_up_without_a_cluster_or_a_cancel(self):
        pool, journal, _, seen, folder = self.running_step()
        with patch.object(ranks, "_cancel") as cancel, patch.dict(os.environ, {}, clear=True):
            runtime.recover(pool, journal, seen=seen, finished_jobs={42})
            cancel.assert_not_called()
            self.assertFalse(folder.exists())

    def check_last_seat(self, pool, journal):
        self.assertEqual(pool.plan()["remaining_allocations"], 1)
        self.assertEqual(pool.plan()["launch"], ["cpu"])
        self.assertEqual(
            planning.plan(journal.state, local_classes={"a", "cpu"})["launch"], ["cpu"]
        )
        with patch.object(slurm, "_launch", return_value="SUBMITTED") as launch:
            self.assertEqual(slurm.submit(pool)["reason"], "submitted")
            self.assertEqual(launch.call_args.args[-1], "cpu")

    def test_draining_worker_holds_its_class_seat(self):
        pool, journal, wid = self.occupied()
        journal.append({"op": "drain", "worker": wid, "at": time.time_ns(), "reason": "signal"})
        self.check_last_seat(pool, journal)

    def test_expiring_worker_holds_its_class_seat_and_can_still_take_work(self):
        pool, journal, wid = self.occupied(delay=40)
        self.assertEqual(pool.plan()["starts"], [[wid, "first"]])
        self.check_last_seat(pool, journal)

    def test_flexible_work_can_use_another_class_while_cheapest_class_drains(self):
        pool, journal, wid = self.occupied(flexible=True)
        journal.append({"op": "drain", "worker": wid, "at": time.time_ns(), "reason": "signal"})
        self.check_last_seat(pool, journal)

    def test_exited_worker_awaiting_accounting_spends_only_one_lifetime_allocation(self):
        job = {"job_id": 321, "name": "a-job"}
        pool, journal, wid = self.occupied(job=job)
        journal.append({"op": "leave", "worker": wid, "at": time.time_ns(), "reason": "signal"})
        pending = {**job, "state": "SUBMITTED", "class": "a"}
        with patch.object(slurm, "_read", return_value=[pending]):
            plan = pool.plan()
            self.assertEqual(pool.plan(["a"]), plan)
            self.assertEqual(pool.plan(["a", "cpu"])["remaining_allocations"], 0)
        self.assertEqual(plan["remaining_allocations"], 1)
        self.assertEqual(plan["launch"], ["cpu"])

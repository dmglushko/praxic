"""NUMA pinning, worker class targeting and same-allocation locality in native pools."""

from __future__ import annotations

import ast
import signal
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch
from praxic_evidence.engines.scheduling import (
    Policy,
    SlotView,
    WorkerClass,
    decide,
    fits_class,
    split,
)
from praxic_evidence.pool import Resources, prepare
from praxic_evidence.pool.state import LOCALITY_CACHED, LOCALITY_LOST
from praxic_evidence.store import METADATA, Error, Store, canonical, parse
from tests.test_native_evidence import CONTENT
from tests.test_native_pool import CPUS, OK, task, wait_until
from tests.test_native_scheduling import run, slot, state
from tests.test_native_scheduling import task as view

AFFINITY = 'import os; open("out", "w").write(repr(sorted(os.sched_getaffinity(0))))'


def numa_slot(sid, domains, *, used=(), running=(), worker_class="cpu", pinned=False):
    """A worker with the given cores per NUMA node, minus ``used`` cores per node."""
    used = list(used) or [0] * len(domains)
    free = tuple(d - u for d, u in zip(domains, used))
    return SlotView(
        sid,
        worker_class,
        (sum(domains), 64, 0),
        (sum(free), 64 - sum(r.memory for r in running), 0),
        not running,
        100.0,
        tuple(running),
        tuple(domains),
        free,
        pinned,
    )


class Split(unittest.TestCase):
    def test_prefers_the_fullest_node_that_holds_the_request(self):
        self.assertEqual(split([4, 2, 3], 2, True), [0, 2, 0])
        self.assertEqual(split([4, 2, 3], 3, True), [0, 0, 3])
        self.assertIsNone(split([2, 2], 3, True))
        # Work without a NUMA rule spreads over the emptiest nodes only when it must.
        self.assertEqual(split([2, 1, 2], 2, False), [2, 0, 0])
        self.assertEqual(split([2, 1, 2], 4, False), [2, 0, 2])
        self.assertIsNone(split([2, 1], 4, False))


class Scheduling(unittest.TestCase):
    def test_numa_request_waits_for_one_node_with_enough_free_cores(self):
        # Two free cores in total, but one on each node.
        fragmented = numa_slot(0, (2, 2), used=(1, 1), running=(run("x", 10, 2),))
        whole = numa_slot(1, (2, 2), used=(2, 0), running=(run("y", 10, 2),))
        ready = [view("local", cores=2, numa=True)]
        self.assertEqual(decide(state(ready, [fragmented, whole])).starts, ((1, "local"),))
        self.assertFalse(decide(state(ready, [fragmented])).starts)
        # Without the rule, the same cores satisfy an ordinary request.
        spread = decide(state([view("spread", cores=2)], [fragmented]))
        self.assertEqual(spread.starts, ((0, "spread"),))

    def test_backfill_must_preserve_a_contiguous_numa_reservation(self):
        # Only node zero can fit three cores once its first task exits.
        # The backfill picker also prefers node zero (one free versus two).
        running = replace(run("busy", 5, cores=2), domains=(2, 0))
        worker = numa_slot(0, (3, 2), used=(2, 0), running=(running,))
        pinned = view("pinned", 10, cores=3, numa=True)
        for duration, starts in ((5, ((0, "backfill"),)), (6, ())):
            with self.subTest(duration=duration):
                ready = [pinned, view("backfill", duration)]
                self.assertEqual(decide(state(ready, [worker])).starts, starts)
        # A long backfill taking the two cores from node one is safe.
        ready = [pinned, view("other", 6, cores=2)]
        self.assertEqual(decide(state(ready, [worker])).starts, ((0, "other"),))

    def test_pinned_work_cannot_use_an_expiring_worker_or_a_new_allocation(self):
        worker = slot(0, remaining=2)
        classes = {"cpu": WorkerClass("cpu", 4, 16, walltime=60)}
        ready = [view("pinned", 3, eligible=frozenset({0})), view("ordinary", 3)]
        decision = decide(state(ready, [worker], classes=classes))
        self.assertEqual(decision.unschedulable, ("pinned",))

    def test_numa_request_larger_than_any_node_is_unschedulable(self):
        ready = [view("wide", cores=3, numa=True)]
        decision = decide(state(ready, [numa_slot(0, (2, 2))]))
        self.assertEqual(decision.unschedulable, ("wide",))
        promised = WorkerClass("numa", 4, 64, numa_cores=4)
        self.assertTrue(fits_class(ready[0], promised))
        self.assertFalse(fits_class(ready[0], WorkerClass("plain", 4, 64)))
        self.assertTrue(fits_class(view("one", numa=True), WorkerClass("plain", 4, 64)))

    def test_simulated_packing_keeps_a_node_free_for_numa_work(self):
        # Single cores fill the busier node first, leaving node 1 whole.
        ready = [view("small"), view("local", cores=2, numa=True)]
        slots = [numa_slot(0, (2, 2), used=(1, 0), running=(run("x", 10),))]
        placed = sorted(k for _, k in decide(state(ready, slots)).starts)
        self.assertEqual(placed, ["local", "small"])

    def test_class_target_limits_live_workers_and_requested_classes(self):
        small = WorkerClass("small", 4, 16, walltime=60)
        large = WorkerClass("large", 8, 64, walltime=60, queue_delay=5)
        ready = [view("targeted", worker_class="large"), view("free")]
        decision = decide(
            state(ready, [slot(0, worker_class="small")], classes={"small": small, "large": large})
        )
        self.assertEqual(decision.starts, ((0, "free"),))
        self.assertEqual(decision.launch, ("large",))
        ghost = [view("ghost", worker_class="absent")]
        none = decide(state(ghost, [slot(0)], classes={"small": small}))
        self.assertEqual(none.unschedulable, ("ghost",))

    def test_pinned_idle_worker_is_neither_retired_nor_given_away(self):
        cpu = WorkerClass("cpu", 4, 16, walltime=60)
        gpu = WorkerClass("gpu", 4, 16, 1, walltime=60)
        classes = {"cpu": cpu, "gpu": gpu}
        ready = [view("needs-gpu", gpu=1)]
        free = numa_slot(0, (4,))
        held = numa_slot(0, (4,), pinned=True)
        for worker, expected in ((free, (0,)), (held, ())):
            with self.subTest(pinned=worker.pinned):
                decision = decide(
                    state(ready, [worker], limit=1, classes=classes),
                    Policy(starvation_wait=0),
                )
                self.assertEqual(decision.retire, expected)


class PoolPlacement(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def pool(self, tasks, *, classes, limit=1, run="trial", **kw):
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

    def launch(self, pool, worker_class, cpus):
        process = pool.start_worker(worker_class, cpus=cpus)

        def stop():
            if process.poll() is None:
                process.kill()
                process.wait()

        self.addCleanup(stop)
        return process

    def outputs(self, report, name):
        artifact = self.store.get(report["nodes"][name]["outputs"]["out"])
        return ast.literal_eval(self.store.blob(artifact["blob"]).decode())

    def test_admission_checks_every_placement_field(self):
        cpu = WorkerClass("cpu", 4, 256, walltime=30)
        bad = [
            [task("a", resources=Resources(cores=2, numa=True))],
            [task("a", resources=Resources(numa=1))],
            [task("a", resources=Resources(worker_class="gpu"))],
            [task("a", resources=Resources(worker_class=""))],
            [task("a"), task("b", resources=Resources(local_to="a"))],
            [task("a", resources=Resources(local_to="a"))],
        ]
        for graph in bad:
            with self.subTest(graph=graph), self.assertRaises(Error):
                self.pool(graph, classes=[cpu])
        for promise in (0, 5, 1.5):
            with self.subTest(promise=promise), self.assertRaises(Error):
                self.pool([task("a")], classes=[WorkerClass("cpu", 4, 256, numa_cores=promise)])
        self.assertFalse((self.root / "trial").exists())

    @unittest.skipUnless(len(CPUS) >= 4, "needs four CPUs to model two NUMA nodes")
    def test_numa_tasks_stay_on_one_node_of_a_spanning_worker(self):
        first, second = CPUS[:2], CPUS[2:4]
        layout = {0: first, 1: second}
        if CPUS[4:]:
            layout[2] = CPUS[4:]
        node = WorkerClass("node", 4, 512, walltime=60, numa_cores=2)
        local = Resources(cores=2, numa=True)
        pool = self.pool(
            [
                task("left", AFFINITY, resources=local),
                task("right", AFFINITY, resources=local),
                task("wide", AFFINITY, resources=Resources(cores=4)),
            ],
            classes=[node],
        )
        with patch("praxic_evidence.pool.runtime.host_numa", return_value=layout):
            self.assertEqual(pool.run_local(cpus=CPUS[:4])["status"], "succeeded")
        report = pool.publish(self.store)
        for name in ("left", "right"):
            used = self.outputs(report, name)
            self.assertIn(used, (first, second))
            self.assertEqual(len(report["nodes"][name]["allocation"]["numa_nodes"]), 1)
        self.assertEqual(self.outputs(report, "wide"), CPUS[:4])
        self.assertEqual(report["nodes"]["wide"]["allocation"]["numa_nodes"], [0, 1])
        worker = next(iter(report["workers"].values()))
        self.assertEqual(worker["numa"], [[0, first], [1, second]])
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    @unittest.skipUnless(len(CPUS) >= 4, "needs four CPUs to model two NUMA nodes")
    def test_worker_refuses_an_allocation_that_breaks_its_class_promise(self):
        split_layout = [[0, CPUS[:2]], [1, CPUS[2:4]]]
        promise = WorkerClass("node", 4, 512, walltime=60, numa_cores=4)
        pool = self.pool([task("a", resources=Resources(cores=4, numa=True))], classes=[promise])
        with self.assertRaises(Error) as caught:
            pool.worker("node", cpus=CPUS[:4], numa=split_layout)
        self.assertEqual(caught.exception.code, "cpu_placement")
        with (
            patch("praxic_evidence.pool.runtime.host_numa", return_value=dict(split_layout)),
            self.assertRaisesRegex(Error, "No planned worker fits"),
        ):
            pool.run_local(cpus=CPUS[:4])
        self.assertFalse(pool.status()["workers"])

    @unittest.skipUnless(len(CPUS) >= 2, "needs two allocations")
    def test_class_target_requests_and_uses_only_that_class(self):
        small = WorkerClass("small", 1, 256, walltime=30)
        large = WorkerClass("large", 1, 512, walltime=30)
        pool = self.pool(
            [task("plain"), task("pinned", resources=Resources(worker_class="large"))],
            classes=[small, large],
            limit=2,
        )
        self.assertEqual(sorted(pool.plan()["launch"]), ["large", "small"])
        self.assertEqual(pool.run_local(cpus=CPUS[:2])["status"], "succeeded")
        report = pool.publish(self.store)
        self.assertEqual(report["nodes"]["pinned"]["allocation"]["class"], "large")
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    @unittest.skipUnless(len(CPUS) >= 2, "needs two allocations")
    def test_local_to_follows_the_allocation_of_each_upstream(self):
        slow = "import time; time.sleep(0.5); " + OK
        cpu = WorkerClass("cpu", 1, 256, walltime=30)
        tasks = [task("a1", slow), task("a2", slow)]
        for parent in ("a1", "a2"):
            for i in range(2):
                tasks.append(
                    task(f"{parent}_{i}", deps=(parent,), resources=Resources(local_to=parent))
                )
        pool = self.pool(tasks, classes=[cpu], limit=2, idle_seconds=0)
        self.assertEqual(pool.run_local(cpus=CPUS[:2])["status"], "succeeded")
        report = pool.publish(self.store)
        nodes = report["nodes"]
        for parent in ("a1", "a2"):
            for i in range(2):
                child = nodes[f"{parent}_{i}"]["allocation"]["worker"]
                self.assertEqual(child, nodes[parent]["allocation"]["worker"])
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_dynamic_child_runs_where_its_parent_ran(self):
        decision = self.root / "branch.py"
        decision.write_text(
            "from praxic_evidence.pool import Resources, Task\n"
            "def expand(task, outputs):\n"
            "    inputs = {'in': {'step': task.id, 'output': 'out'}}\n"
            "    step = dict(task.step, name='child', inputs=inputs)\n"
            "    return [Task('child', step, Resources(local_to=task.id))]\n"
        )
        cpu = WorkerClass("cpu", 1, 256, walltime=30)
        pool = self.pool([task("parent", expand=True)], classes=[cpu], expand=decision)
        self.assertEqual(pool.run_local(cpus=CPUS[:1])["status"], "succeeded")
        report = pool.publish(self.store)
        self.assertEqual(report["nodes"]["child"]["origin"], "parent")
        self.assertEqual(
            report["nodes"]["child"]["allocation"]["worker"],
            report["nodes"]["parent"]["allocation"]["worker"],
        )

    def test_imported_hit_cannot_supply_allocation_local_state(self):
        cpu = WorkerClass("cpu", 1, 256)
        first = self.pool([task("seed")], classes=[cpu], run="first", policy=CONTENT)
        first.run_local()
        first.publish(self.store)
        child = task("after", deps=("seed",), resources=Resources(local_to="seed"))
        warm = self.pool([task("seed"), child], classes=[cpu], policy=CONTENT)
        self.assertEqual(warm.run_local()["failures"], {"after": LOCALITY_CACHED})
        report = warm.publish(self.store)
        self.assertTrue(report["nodes"]["seed"]["cached"])
        self.assertFalse(report["nodes"]["after"]["attempts"])
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_worker_does_not_hold_a_local_cpu_needed_by_its_other_parent(self):
        x, y = (WorkerClass(k, 1, 256, walltime=30) for k in ("x", "y"))
        pool = self.pool(
            [
                task("a", resources=Resources(worker_class="x")),
                task("c", deps=("a",), resources=Resources(worker_class="y")),
                task("b", deps=("a", "c"), resources=Resources(local_to="a")),
            ],
            classes=[x, y],
            limit=2,
            idle_seconds=0,
        )
        report = pool.run_local(cpus=CPUS[:1], timeout=10)
        self.assertEqual(report["failures"], {"b": LOCALITY_LOST})
        self.assertEqual(report["statuses"]["c"], "succeeded")

    def test_standalone_worker_does_not_wait_until_walltime_for_an_absent_submitter(self):
        x, y = (WorkerClass(k, 1, 256, walltime=30) for k in ("x", "y"))
        pool = self.pool(
            [
                task("a", resources=Resources(worker_class="x")),
                task("c", deps=("a",), resources=Resources(worker_class="y")),
                task("b", deps=("a", "c"), resources=Resources(local_to="a")),
            ],
            classes=[x, y],
            limit=2,
            idle_seconds=0,
            lease_seconds=1,
        )
        first = self.launch(pool, "x", CPUS[:1])
        self.assertEqual(first.wait(timeout=8), 0)
        self.assertEqual(pool.status()["statuses"]["a"], "succeeded")
        self.assertEqual(pool.plan()["launch"], ["y"])

    @unittest.skipUnless(len(CPUS) >= 2, "needs two allocations")
    def test_pin_survives_gap_before_the_next_allocation_is_requested(self):
        x, y = (WorkerClass(k, 1, 256, walltime=30) for k in ("x", "y"))
        pool = self.pool(
            [
                task("a", resources=Resources(worker_class="x")),
                task("c", deps=("a",), resources=Resources(worker_class="y")),
                task("b", deps=("a", "c"), resources=Resources(local_to="a")),
            ],
            classes=[x, y],
            limit=2,
            idle_seconds=0,
        )
        first = self.launch(pool, "x", CPUS[:1])
        wait_until(lambda: pool.status()["statuses"]["a"] == "succeeded")
        # No worker or scheduler is running c yet.
        time.sleep(0.35)
        self.assertIsNone(first.poll())
        self.assertEqual(pool.plan()["launch"], ["y"])
        second = self.launch(pool, "y", CPUS[1:2])
        for proc in (first, second):
            self.assertEqual(proc.wait(timeout=10), 0)
        report = pool.publish(self.store)
        self.assertEqual(report["status"], "succeeded")
        placed = {k: v["allocation"]["worker"] for k, v in report["nodes"].items()}
        self.assertEqual(placed["a"], placed["b"])
        self.assertNotEqual(placed["b"], placed["c"])

    @unittest.skipUnless(len(CPUS) >= 2, "needs two allocations")
    def test_pin_to_same_pool_alias_follows_actual_producer(self):
        x, y = (WorkerClass(k, 1, 256, walltime=30) for k in ("x", "y"))
        pool = self.pool(
            [
                task("a", resources=Resources(worker_class="x")),
                task("alias", resources=Resources(worker_class="y")),
                task("b", deps=("alias",), resources=Resources(local_to="alias")),
            ],
            classes=[x, y],
            limit=2,
            policy=CONTENT,
            idle_seconds=0,
        )
        first = self.launch(pool, "x", CPUS[:1])
        wait_until(lambda: pool.status()["statuses"]["a"] == "succeeded")
        # The alias has not been looked up yet. Its child will need x.
        time.sleep(0.25)
        self.assertIsNone(first.poll())
        second = self.launch(pool, "y", CPUS[1:2])
        for proc in (first, second):
            self.assertEqual(proc.wait(timeout=10), 0)
        report = pool.publish(self.store)
        self.assertTrue(report["nodes"]["alias"]["cached"])
        placed = {k: v["allocation"]["worker"] for k, v in report["nodes"].items()}
        self.assertEqual(placed["a"], placed["b"])
        self.assertNotEqual(placed["alias"], placed["b"])

    def gated(self, *, idle_seconds):
        """``b`` needs the allocation of ``a`` and the output of ``c``, which waits for a file."""
        release = self.root / "release"
        hold = (
            f"from pathlib import Path\nimport time\n"
            f"while not Path({str(release)!r}).exists(): time.sleep(0.01)\n" + OK
        )
        x = WorkerClass("x", 1, 256, walltime=60)
        y = WorkerClass("y", 1, 256, walltime=60)
        pool = self.pool(
            [
                task("a", resources=Resources(worker_class="x")),
                task("c", hold, resources=Resources(worker_class="y")),
                task("b", deps=("a", "c"), resources=Resources(local_to="a")),
            ],
            classes=[x, y],
            limit=2,
            idle_seconds=idle_seconds,
            failure_mode="continue_on_error",
        )
        first = self.launch(pool, "x", [CPUS[0]])
        second = self.launch(pool, "y", [CPUS[1]])
        wait_until(lambda: pool.status()["statuses"]["a"] == "succeeded")
        wait_until(lambda: pool.status()["statuses"]["c"] == "running")
        return pool, release, first, second

    @unittest.skipUnless(len(CPUS) >= 2, "needs two allocations")
    def test_idle_worker_stays_for_pinned_work_behind_another_parent(self):
        pool, release, first, second = self.gated(idle_seconds=0)
        time.sleep(1)
        owner = pool.status()["running"]["c"]["worker"]
        live = {k for k, w in pool.status()["workers"].items() if w["state"] == "active"}
        self.assertEqual(len(live), 2, "the pinned worker retired while its work was pending")
        release.touch()
        self.assertEqual(first.wait(timeout=20), 0)
        self.assertEqual(second.wait(timeout=20), 0)
        report = pool.publish(self.store)
        self.assertEqual(report["status"], "succeeded")
        self.assertNotEqual(report["nodes"]["b"]["allocation"]["worker"], owner)
        placed = {k: report["nodes"][k]["allocation"]["worker"] for k in ("a", "b")}
        self.assertEqual(placed["a"], placed["b"])

    @unittest.skipUnless(len(CPUS) >= 2, "needs two allocations")
    def test_lost_upstream_allocation_fails_pinned_task_instead_of_hanging(self):
        pool, release, first, second = self.gated(idle_seconds=60)
        first.send_signal(signal.SIGKILL)
        first.wait(timeout=10)
        wait_until(lambda: "lost" in {w["state"] for w in pool.status()["workers"].values()})
        release.touch()
        # The healthy peer finishes c, finds b unplaceable and the run completes.
        self.assertEqual(second.wait(timeout=20), 0)
        status = pool.status()
        self.assertTrue(status["complete"])
        self.assertEqual(status["statuses"]["c"], "succeeded")
        self.assertEqual(status["statuses"]["b"], "failed")
        self.assertEqual(status["failures"], {"b": LOCALITY_LOST})
        report = pool.publish(self.store)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    @unittest.skipUnless(len(CPUS) >= 4, "needs four CPUs to model two NUMA nodes")
    def test_offline_verifier_rejects_moved_or_spread_placements(self):
        layout = {0: CPUS[:2], 1: CPUS[2:4]}
        if CPUS[4:]:
            layout[2] = CPUS[4:]
        node = WorkerClass("node", 4, 512, walltime=60, numa_cores=2)
        pool = self.pool(
            [
                task("a"),
                task("b", deps=("a",), resources=Resources(cores=2, numa=True, local_to="a")),
            ],
            classes=[node],
            limit=2,
        )
        with patch("praxic_evidence.pool.runtime.host_numa", return_value=layout):
            pool.run_local(cpus=CPUS[:4])
        report = pool.publish(self.store)
        run_row = self.store.get(report["id"])
        original = self.store.blob(run_row["native"])
        defects = {
            "spread": "Resource or walltime",
            "layout": "Invalid NUMA layout",
            "promise": "NUMA promise",
            "moved": "Placement violation",
        }
        for defect, message in defects.items():
            with self.subTest(defect):
                receipt = parse(original)
                events = receipt["events"]
                join = next(e for e in events if e["op"] == "join")
                start = next(e for e in events if e["op"] == "start" and e["task"] == "b")
                if defect == "spread":
                    start["cpus"] = [CPUS[1], CPUS[2]]
                elif defect == "layout":
                    join["info"]["numa"] = [[0, CPUS[:3]]]
                elif defect == "promise":
                    join["info"]["numa"] = [[n, [c]] for n, c in enumerate(CPUS[:4])]
                elif defect == "moved":
                    # A valid second allocation that b is not local to.
                    peer = dict(join, worker="e" * 32)
                    # CPU numbers are local to a host. No second physical
                    # allocation is needed to exercise offline verification.
                    info = peer["info"] = dict(join["info"], host="peer", boot_id="peer-boot")
                    if "hostname" in info["facts"]:
                        info["facts"] = dict(info["facts"], hostname="peer")
                    events.insert(events.index(join) + 1, peer)
                    start.update(worker=peer["worker"])
                fields = {k: v for k, v in run_row.items() if k not in METADATA}
                fields["native"] = self.store.put_blob(canonical(receipt))
                fake = self.store.add(
                    "manager_run", run_row["study"], fields, parents=run_row["parents"]
                )
                with self.assertRaisesRegex(Error, message) as caught:
                    dispatch.inspect_run(self.store, fake["id"])
                self.assertEqual(caught.exception.code, "corrupt")
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)


if __name__ == "__main__":
    unittest.main()

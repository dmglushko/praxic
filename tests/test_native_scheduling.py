"""The native pool scheduler on hand-built snapshots and every simulated workload."""

import unittest

from examples.workflow_evaluation import scheduling as sim
from praxic_evidence.engines.scheduling import (
    Decision,
    Policy,
    RunningTask,
    SlotView,
    State,
    TaskView,
    WorkerClass,
    decide,
)


def task(key, estimate=1.0, cores=1, memory=1, gpu=0, *, exclusive=False, **extra):
    extra.setdefault("released_at", 0.0)
    return TaskView(
        key, extra.pop("kind", key), estimate, cores, memory, gpu, exclusive, (), **extra
    )


def run(key, end, cores=1, memory=1, gpu=0, *, exclusive=False, started=0.0, kind=None):
    return RunningTask(key, kind or key, started, end - started, end, cores, memory, gpu, exclusive)


def slot(sid, total=(4, 16, 0), *, running=(), remaining=100.0, worker_class="cpu"):
    free = list(total)
    for item in running:
        free = (
            [0, 0, 0]
            if item.exclusive
            else [f - n for f, n in zip(free, (item.cores, item.memory, item.gpu))]
        )
    return SlotView(sid, worker_class, total, tuple(free), not running, remaining, tuple(running))


def state(ready, slots, *, now=0.0, graph=None, limit=8, pending=(), classes=None, observed=None):
    ready = {t.id: t for t in ready}
    graph = {k: t.parents for k, t in ready.items()} if graph is None else graph
    estimates = {k: t.estimate for k, t in ready.items()}
    return State(
        now,
        ready,
        {s.id: s for s in slots},
        graph,
        estimates,
        limit,
        len(slots),
        tuple(pending),
        classes or {},
        observed or {},
    )


def started(decision):
    return {key: sid for sid, key in decision.starts}


CPU = WorkerClass("cpu", 4, 16, walltime=60, queue_delay=2)
GPU = WorkerClass("gpu", 4, 16, 1, walltime=60, queue_delay=5)
BIG = WorkerClass("highmem", 4, 64, walltime=60, queue_delay=4)


class Placement(unittest.TestCase):
    def test_respects_cores_memory_gpus_and_eligibility(self):
        ready = [
            task("wide", cores=3),
            task("fat", memory=12),
            task("gpu", gpu=1),
            task("pinned", eligible=frozenset({1})),
            task("nowhere", eligible=frozenset({7})),
        ]
        workers = [slot(0), slot(1, (4, 16, 1), worker_class="gpu")]
        decision = decide(state(ready, workers))
        placed = started(decision)
        self.assertEqual(placed["gpu"], 1)
        self.assertEqual(placed["pinned"], 1)
        self.assertNotIn("nowhere", placed)
        self.assertEqual(decision.unschedulable, ("nowhere",))
        needs = {t.id: (t.cores, t.memory, t.gpu) for t in ready}
        for worker in workers:
            use = [sum(needs[k][i] for k, w in placed.items() if w == worker.id) for i in range(3)]
            self.assertTrue(all(u <= c for u, c in zip(use, worker.total)), (worker.id, use))

    def test_cpu_work_avoids_special_workers(self):
        decision = decide(
            state(
                [task("plain")],
                [slot(0, (4, 64, 1), worker_class="gpu"), slot(1, (4, 64, 0)), slot(2)],
            )
        )
        self.assertEqual(decision.starts, ((2, "plain"),))

    def test_exclusive_needs_an_idle_worker_and_blocks_it(self):
        busy = slot(0, running=(run("other", 5),))
        decision = decide(state([task("alone", exclusive=True), task("small")], [busy, slot(1)]))
        self.assertEqual(started(decision), {"alone": 1, "small": 0})
        blocked = slot(0, running=(run("excl", 5, exclusive=True),))
        self.assertEqual(decide(state([task("small")], [blocked])).starts, ())

    def test_walltime_uses_effective_estimates(self):
        short = slot(0, remaining=5)
        self.assertEqual(decide(state([task("t", 5)], [short])).starts, ((0, "t"),))
        self.assertEqual(decide(state([task("t", 6)], [short])).starts, ())
        # An eviction after 4 seconds means at least 6 next time.
        retry = task("t", 2, min_runtime=4, attempts=1)
        self.assertEqual(decide(state([retry], [short, slot(1, remaining=6)])).starts, ((1, "t"),))
        classes = {"cpu": CPU}
        self.assertEqual(
            decide(state([retry], [slot(1, remaining=5.5)], classes=classes)).starts, ()
        )
        # Growth stops at the longest walltime available, so the retry is not stranded.
        self.assertEqual(decide(state([retry], [short])).starts, ((0, "t"),))
        # Every completed run of this kind took longer than any estimate.
        learned = state([task("t", 2, kind="heavy")], [short], observed={"heavy": (9.0, 11.0)})
        self.assertEqual(decide(learned).starts, ())
        self.assertEqual(
            decide(
                state(
                    [task("t", 2, kind="heavy")],
                    [slot(0, remaining=11)],
                    observed={"heavy": (9.0, 11.0)},
                )
            ).starts,
            ((0, "t"),),
        )
        # Accurate but varied history leaves estimates alone.
        varied = state([task("t", 2, kind="cpu")], [short], observed={"cpu": (1.0, 5.0)})
        self.assertEqual(decide(varied).starts, ((0, "t"),))

    def test_only_compatible_classes_bound_learned_and_retry_estimates(self):
        classes = {"cpu": CPU, "long": WorkerClass("long", 1, 16, walltime=200)}
        for request in (
            task("retry", 2, cores=2, min_runtime=45, attempts=1),
            task("peer", 2, kind="heavy", worker_class="cpu"),
        ):
            with self.subTest(request=request.id):
                snapshot = state([request], [], classes=classes, observed={"heavy": (96.0,)})
                self.assertEqual(decide(snapshot).launch, ("cpu",))
                self.assertEqual(decide(snapshot).unschedulable, ())
        # The lower bound from this task's own eviction still applies.
        too_long = task("evicted", 2, cores=2, min_runtime=61, attempts=1)
        self.assertEqual(decide(state([too_long], [], classes=classes)).unschedulable, ("evicted",))

    def test_float_seconds(self):
        decision = decide(
            state(
                [task("a", 0.25, released_at=0.5), task("b", 2.5, released_at=0.5)],
                [slot(0, (1.5, 2.0, 0), remaining=2.75)],
                now=0.75,
            )
        )
        self.assertEqual(started(decision), {"b": 0})

    def test_critical_path_goes_first(self):
        tasks = [task("short"), task("head", 2)]
        graph = {"short": (), "head": (), "tail": ("head",)}
        decision = decide(
            State(
                0.0,
                {t.id: t for t in tasks},
                {0: slot(0, (1, 1, 0))},
                graph,
                {"short": 3.0, "head": 2.0, "tail": 2.0},
                1,
                1,
            )
        )
        self.assertEqual(decision.starts, ((0, "head"),))


class Reservations(unittest.TestCase):
    def test_backfill_cannot_delay_a_blocked_request(self):
        machine = slot(0, (4, 16, 0), running=(run("first", 5),))
        ready = [
            task("big", 8, cores=4),
            task("fits_before", 4, released_at=0.0),
            task("too_long", 6, released_at=0.0),
        ]
        decision = decide(state(ready, [machine], now=1.0))
        self.assertEqual(decision.starts, ((0, "fits_before"),))

    def test_starving_request_overtakes_a_higher_priority_stream(self):
        # The stream is longer, so critical path alone would always run it first.
        machine = slot(0, (4, 16, 0), running=(run("s0", 70, started=60),))
        ready = [task("big", 1, cores=4, released_at=0.0), task("s1", 10, released_at=61.0)]
        fresh = decide(state(ready, [machine], now=61.0, graph={}), Policy(starvation_wait=60))
        late = decide(state(ready, [machine], now=61.0, graph={}), Policy(starvation_wait=1000))
        self.assertEqual(fresh.starts, ())  # s1 would end after big's reservation at 70.
        self.assertEqual(late.starts, ((0, "s1"),))
        # A continuing stream is still ahead by path length at the instant
        # the worker becomes free. The aged reservation must actually start.
        released = decide(state(ready, [slot(0)], now=70.0), Policy(starvation_wait=60))
        self.assertEqual(released.starts, ((0, "big"),))

    def test_every_blocked_task_may_reserve_one_worker(self):
        workers = [slot(i, running=(run(f"r{i}", 2, cores=3),)) for i in range(2)]
        ready = [task("a", 4, cores=4), task("b", 4, cores=4), task("c", 3)]
        self.assertEqual(decide(state(ready, workers)).starts, ())
        one = decide(state(ready, workers), Policy(max_reservations=1))
        self.assertEqual(one.starts, ((1, "c"),))


class Planning(unittest.TestCase):
    def setUp(self):
        self.classes = {"cpu": CPU, "gpu": GPU, "highmem": BIG}

    def test_launches_matching_classes_under_the_cap(self):
        ready = [task(f"c{i}", 6, kind="cpu") for i in range(12)]
        ready += [task("g", 6, gpu=1, kind="gpu"), task("h", 6, memory=48, kind="h")]
        decision = decide(state(ready, [], classes=self.classes, limit=4))
        self.assertEqual(sorted(decision.launch), ["cpu", "cpu", "gpu", "highmem"])
        wide = decide(state(ready, [], classes=self.classes, limit=20))
        self.assertEqual(wide.launch.count("gpu"), 1)
        self.assertEqual(wide.launch.count("highmem"), 1)
        self.assertEqual(wide.launch.count("cpu"), 3)

    def test_counts_pending_workers_and_skips_trivial_backlog(self):
        ready = [task("c", 1, kind="cpu")]
        self.assertEqual(
            decide(state(ready, [], classes=self.classes, pending=[("cpu", 2.0)])).launch, ()
        )
        self.assertEqual(decide(state(ready, [], classes=self.classes)).launch, ("cpu",))

    def test_retires_idle_workers_for_an_unserved_class(self):
        idle = slot(0, remaining=30)
        busy = slot(1, running=(run("x", 50),), remaining=30)
        need = [task("g", 4, gpu=1)]
        decision = decide(state(need, [idle, busy], classes=self.classes, limit=2))
        self.assertEqual((decision.launch, decision.retire), (("gpu",), (0,)))

    def test_drains_a_busy_worker_after_its_tenure(self):
        classes = {"cpu": WorkerClass("cpu", 4, 16, walltime=200), "gpu": GPU}
        old = slot(0, running=(run("x", 9),), remaining=100)
        young = slot(1, running=(run("y", 4),), remaining=190)
        ready = [task("g", 4, gpu=1, released_at=0.0), task("c", 1)]
        decision = decide(state(ready, [old, young], classes=classes, limit=2))
        self.assertEqual(decision.launch, ())
        self.assertEqual(started(decision), {"c": 1})
        drained = slot(0, remaining=95)
        later = decide(state(ready[:1], [drained, young], now=5.0, classes=classes, limit=2))
        self.assertEqual((later.launch, later.retire), (("gpu",), (0,)))

    def test_new_worker_is_not_reclaimed_before_it_runs(self):
        fresh = slot(0, (4, 16, 1), worker_class="gpu", remaining=60)
        ready = [task("g", 4, gpu=1, released_at=0.0), task("h", 4, memory=48, released_at=0.0)]
        decision = decide(state(ready, [fresh], now=90.0, classes=self.classes, limit=1))
        self.assertEqual(decision.retire, ())
        self.assertEqual(decision.starts, ((0, "g"),))

    def test_lowered_cap_retires_idle_then_drains(self):
        workers = [slot(0), slot(1, running=(run("x", 5),)), slot(2, running=(run("y", 9),))]
        decision = decide(state([task("t")], workers, classes=self.classes, limit=1))
        self.assertEqual(decision.retire, (0,))
        self.assertEqual(decision.launch, ())
        self.assertEqual(decision.starts, ((2, "t"),))  # Worker 1 drains.
        backlog = [task(f"t{i}", 9) for i in range(40)]
        raised = decide(state(backlog, workers, classes=self.classes, limit=6))
        self.assertEqual(raised.launch, ("cpu",) * 3)

    def test_retires_useless_and_keeps_workers_for_dynamic_work(self):
        idle = slot(0)
        busy = slot(1, running=(run("probe", 5),))
        self.assertEqual(decide(state([], [idle, busy], classes=self.classes)).retire, ())
        eager = Policy(keep_idle_for_dynamic=False)
        self.assertEqual(decide(state([], [idle, busy], classes=self.classes), eager).retire, (0,))
        self.assertEqual(decide(state([], [idle], classes=self.classes)).retire, (0,))
        waiting = state([], [idle], classes=self.classes, graph={"later": ("probe",)})
        self.assertEqual(decide(waiting).retire, ())

    def test_fixed_workers_never_plan(self):
        decision = decide(state([], [slot(0)]))
        self.assertEqual((decision.launch, decision.retire), ((), ()))

    def test_impossible_requests(self):
        decision = decide(state([task("huge", gpu=2)], [], classes=self.classes))
        self.assertEqual(decision, Decision(unschedulable=("huge",)))


class SimulatedWorkloads(unittest.TestCase):
    """The harness rejects illegal starts, launches and retirements."""

    @classmethod
    def setUpClass(cls):
        cls.cases = {name: (tasks, workers) for name, tasks, workers in sim.scenarios()}
        cls.native = {name: sim.simulate(*case, sim.native) for name, case in cls.cases.items()}

    def test_every_workload_completes(self):
        for name, (tasks, _) in self.cases.items():
            with self.subTest(name):
                self.assertEqual(self.native[name]["completed"], len(tasks))

    def test_tiny_reaches_the_dependency_lower_bound(self):
        self.assertEqual(self.native["tiny"]["seconds"], 4)

    def test_starvation_and_backfill(self):
        result = self.native["starvation"]
        stream, _ = self.cases["starvation"]
        end_of_arrivals = max(task.release for task in stream.values())
        self.assertLess(result["max_wait"]["large"] + stream["big"].release, end_of_arrivals)

    def test_overrun_learns_and_loses_nothing(self):
        result = self.native["overrun"]
        self.assertEqual(result["walltime_evictions"], 0)
        self.assertEqual(result["lost_core_seconds"], 0)

    def test_planning_under_several_caps(self):
        tasks, classes = sim.planning_scenario()
        for limit in (1, 2, 3, 5, 8, 12):
            with self.subTest(limit=limit):
                result = sim.simulate_pool(tasks, classes, sim.native, limit=limit)
                self.assertEqual(result["completed"], len(tasks))
                self.assertLessEqual(result["peak_allocations"], limit)
                self.assertEqual(set(result["allocations_by_class"]), {"cpu", "gpu", "highmem"})

    def test_cli_selects_the_policy(self):
        self.assertIs(sim.POLICIES["native"], sim.native)
        self.assertIs(sim.PLANNERS["native"], sim.native)


if __name__ == "__main__":
    unittest.main()

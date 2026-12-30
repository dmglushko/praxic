"""Observe serial starts and test allocation order without relying on process timing."""

from unittest.mock import Mock, patch

from praxic.workflow import engine
from tests.workflow.helpers import SlurmCase


class Order(SlurmCase):
    def setUp(self):
        super().setUp()
        self.starts = self.root / "starts"
        self.study.template("measure", ["sh", "-c", f"echo {{case:value}} >> {self.starts}; touch {{out}}"],
                            inputs={"budget": None, "size": None}, outputs=["out"],
                            resources={"seconds": "budget", "memory": "size"})

    def add_case(self, n, seconds=60, memory=1):
        self.study.use("measure", name=f"case{n}", inputs={"case": n, "budget": seconds, "size": memory})

    def test_long_then_large_then_named_order_including_equal_requests(self):
        for i in range(5):
            self.add_case(i)
        self.add_case(5, memory=2)
        self.add_case(6, seconds=120)
        self.add_case(7, seconds=90)
        self.add_case(8, memory=2)
        self.assertTrue(self.study.run("case0", "case8.out", "case5", "case4", "case3", "case2",
                                       "case1", "case6", "case7", cores=1)["succeeded"])
        self.assertEqual(self.starts.read_text().split(), list("678504321"))

    def test_wide_controls_start_in_the_first_wave(self):
        for i in range(31):
            self.add_case(i, memory=1700 if i < 28 else 2400)
        plan = self.study._plan(*(f"case{i}" for i in range(30, -1, -1)))
        with patch("os.sched_getaffinity", return_value=set(range(8))):
            worker = engine.Worker(self.study._batch(plan), cores=8, memory=14600)
        pool = Mock()
        worker._dispatch(pool, {}, worker.cpus, [], worker.memory)
        self.assertEqual([call.args[1] for call in pool.submit.call_args_list],
                         [f"case{i}" for i in range(30, 23, -1)])

    def test_target_order_applies_to_tied_prerequisites(self):
        for i in (1, 2):
            self.add_case(i)
            self.upper(f"case{i}.out", f"report{i}")
        self.study.run("report2", "report1", cores=1)
        self.assertEqual(self.starts.read_text().split(), ["2", "1"])

    def test_declared_order_breaks_ties_without_targets(self):
        for i in (3, 1, 2):
            self.add_case(i)
        self.study.run(cores=1)
        self.assertEqual(self.starts.read_text().split(), list("312"))

    def test_newly_ready_long_child_precedes_the_rest_and_additions_use_the_same_rule(self):
        self.add_case(1, seconds=120)
        self.add_case(2)
        self.add_case(3, seconds=100)
        self.add_case(4, seconds=100)
        s = self.study
        s.template("child", ["sh", "-c", f"echo child >> {self.starts}; cp {{x:path}} {{o}}"],
                   outputs=["o"], resources={"seconds": 200})
        s.use("child", inputs={"x": "case1"}, name="follow")
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 PENDING")
        pool = s.submit("follow", cores=1)["pool"]
        s.add(pool, "case2", "case4", "case3")
        batch, = s.batches.active()
        engine.work(batch, cores=1)
        self.assertEqual(self.starts.read_text().split(), ["1", "4", "child", "3", "2"])

    def test_high_priority_request_that_does_not_fit_leaves_room_for_smaller_work(self):
        self.add_case(1, seconds=120, memory=2)
        self.add_case(2, seconds=100, memory=2)
        self.add_case(3, seconds=60, memory=1)
        with patch("os.sched_getaffinity", return_value={0, 1}):
            worker = engine.Worker(self.batch(), cores=2, memory=3)
        pool = Mock()
        worker._dispatch(pool, {}, worker.cpus, [], worker.memory)
        self.assertEqual([call.args[1] for call in pool.submit.call_args_list], ["case1", "case3"])

    def test_arriving_additions_cannot_keep_a_two_core_request_waiting_forever(self):
        # Two incumbents, then a wide addition. Each time a core becomes
        # free a new one-core addition would otherwise immediately take it.
        s = self.study
        self.commands("touch {o}", 5)
        s.template("wide", "touch {o}", outputs=["o"], resources={"cores": 2})
        s.use("wide", name="wide")
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        pool = s.submit("w0", "w1", cores=2)["pool"]
        with patch("os.sched_getaffinity", return_value={0, 1}):
            worker = engine.Worker(s.home / "batches" / pool, cores=2)
        executor, running = Mock(), {}
        executor.submit.side_effect = lambda *args: Mock()

        def dispatch():
            worker._receive()
            used = {c for _, _, cores, _, _ in running.values() for c in cores}
            free = [c for c in worker.cpus if c not in used]
            for queue in worker.queues:
                free, _, _ = queue._dispatch(executor, running, free, [], worker.memory)
            return {name for _, name, *_ in running.values()}

        self.assertEqual(dispatch(), {"w0", "w1"})
        s.add(pool, "wide")
        s.add(pool, "w2")
        running.pop(next(iter(running)))
        self.assertEqual(dispatch(), {"w1", "w2"})  # Use an existing gap.
        s.add(pool, "w3")
        running.pop(next(iter(running)))
        self.assertEqual(dispatch(), {"w2"})
        s.add(pool, "w4")
        running.clear()
        self.assertEqual(dispatch(), {"wide"})
        running.clear()
        self.assertEqual(dispatch(), {"w3", "w4"})

    def test_new_work_can_use_surplus_and_a_peer_claim_releases_the_reservation(self):
        s = self.study
        self.commands("touch {o}", 2)
        s.template("wide", "touch {o}", outputs=["o"], resources={"cores": 2})
        s.use("wide", name="wide")
        self.script("sbatch", "echo 11")
        self.script("squeue", "echo 11 RUNNING")
        pool = s.submit("wide", cores=4)["pool"]
        batch = s.home / "batches" / pool
        with patch("os.sched_getaffinity", return_value=set(range(4))):
            worker = engine.Worker(batch, cores=4)
        executor, running = Mock(), {"busy": True}
        worker._dispatch(executor, running, worker.cpus[:1], [], worker.memory)
        s.add(pool, "w0", "w1")
        worker._receive()
        later = worker.queues[-1]
        # A rotation brought the new batch to the front with three cores free.
        free, _, _ = later._dispatch(executor, running, worker.cpus[:3], [], worker.memory)
        self.assertEqual(len(free), 2)
        engine.save(batch / "workers/peer", dict(engine._identity(), id="peer", beat=1))
        engine.save(batch / "claims/0.0", {"id": "peer"})
        worker._dispatch(executor, running, worker.cpus[:1], [], worker.memory)
        later._dispatch(executor, running, worker.cpus[:1], [], worker.memory)
        self.assertEqual([call.args[1] for call in executor.submit.call_args_list], ["w0", "w1"])

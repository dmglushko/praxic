"""The evaluator has to fail even when a manager claims success."""

import os
import subprocess
import unittest

from examples.workflow_evaluation import adapters, graphs, scheduling, suite
from examples.workflow_evaluation.scheduling import (
    Allocation,
    Decision,
    Task,
    WorkerClass,
    simulate,
    simulate_pool,
)


class GraphChecks(unittest.TestCase):
    def test_real_partial_reuse(self):
        # Changing a invalidates c and d. The independent task b stays cached.
        graph = {"a": (), "b": (), "c": ("a",), "d": ("a", "b", "c")}
        result = graphs.evaluate(adapters.praxic, graph)
        launches = {name: row["launches"] for name, row in result.items()}
        self.assertEqual(launches, {"cold": 4, "warm": 0, "change": 3, "fresh": 4})

    def test_partial_reuse_checks_which_tasks_ran(self):
        graph = {"a": (), "b": ()}
        values = graphs.expected(graph, {"a": "1", "b": "0"})
        previous = {"b": values["b"]}
        outputs = {"a": (values["a"], True), "b": (values["b"], False)}
        graphs.verify(graph, 1, values, previous, outputs, [("a", 1, 2)], 0)
        # One launch is correct, but launching the cached task is not.
        with self.assertRaisesRegex(ValueError, "launch"):
            graphs.verify(graph, 1, values, previous, outputs, [("b", 1, 2)], 0)

    def test_real_scheduling(self):
        for shape in ("wide", "chain", "fan", "diamonds", "random"):
            with self.subTest(shape=shape):
                graph = graphs.workload(shape, 7, 42)
                result = graphs.evaluate(adapters.scheduler, graph, reuse=False)
                self.assertEqual(result["cold"]["launches"], 7)
        self.assertEqual(graphs.workload("diamonds", 4, 42)["n3"], ("n1", "n2"))

    def test_wrong_output_and_false_freshness(self):
        graph = {"a": (), "b": ("a",)}
        values = graphs.expected(graph, {"a": "0", "b": "0"})
        outputs = {k: (v, True) for k, v in values.items()}
        events = [("a", 1, 3), ("b", 3, 5)]
        graphs.verify(graph, 1, values, {}, outputs, events, 0)
        for previous, result, launches, reason in [
            ({}, {**outputs, "a": outputs["b"]}, events, "output"),
            ({}, {"a": outputs["a"]}, events, "output"),
            (values, outputs, [], "fresh"),
            ({}, outputs, events[:1], "launch"),
            ({}, outputs, events * 2, "launch"),
            ({}, outputs, [("a", 1, 4), ("b", 3, 5)], "child"),
            ({}, outputs, [("a", 1, 1), ("b", 3, 5)], "duration"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                graphs.verify(graph, 1, values, previous, result, launches, 0)
        with self.assertRaisesRegex(ValueError, "job limit"):
            graphs.verify({"a": (), "b": ()}, 1, values, {}, outputs, [("a", 1, 4), ("b", 3, 5)], 0)


class LiveSuiteChecks(unittest.TestCase):
    def test_praxic_adapter_capability_matrix(self):
        report = suite.run_suite(adapters.PraxicAdapter(), probes=4, jobs=2, delay=10)
        self.assertEqual(report["static"]["status"], "pass")
        self.assertEqual(report["adaptive"]["status"], "pass")
        self.assertGreater(report["adaptive"]["steps"], 1)
        self.assertEqual(report["fail_fast"]["status"], "pass")
        # The resource probe needs four CPUs before it can ask the adapter to run.
        expected = "unmeasured" if len(os.sched_getaffinity(0)) < 4 else "unsupported"
        self.assertEqual(report["resources"]["status"], expected)
        for key in ("dynamic", "dedup", "continue_on_error", "takeover"):
            self.assertEqual(report[key]["status"], "unsupported", msg=key)

    def test_dynamic_verifier_catches_bad_outputs_and_collection_launches(self):
        graph, _, leaves = suite.dynamic_oracle(3)
        events = []
        t = 1
        for name in graph:
            events.append({"name": name, "start": t, "end": t + 2, "status": "ok"})
            t += 2
        res = suite.verify_dynamic(3, 2, leaves, events, 0)
        self.assertEqual(res["leaves"], len(leaves))
        with self.assertRaisesRegex(ValueError, "collection"):
            suite.verify_dynamic(3, 2, leaves, events, 0, after_collect_events=[events[0]])
        first_leaf = next(iter(leaves))
        with self.assertRaisesRegex(ValueError, "output"):
            suite.verify_dynamic(3, 2, {**leaves, first_leaf: b"bad"}, events, 0)
        with self.assertRaisesRegex(ValueError, "output"):
            suite.verify_dynamic(
                3, 2, {k: v for k, v in leaves.items() if k != first_leaf}, events, 0
            )
        with self.assertRaisesRegex(ValueError, "launch"):
            suite.verify_dynamic(3, 2, leaves, [*events, events[0]], 0)

    def test_adaptive_verifier_catches_extra_steps_and_status_launches(self):
        graph, values = suite.adaptive_oracle(3, 12, "0")
        self.assertGreater(len(values), 1)
        events = [
            {"name": name, "start": 1 + i * 2, "end": 3 + i * 2, "status": "ok"}
            for i, name in enumerate(graph)
        ]
        res = suite.verify_adaptive(3, 12, values, events, 0)
        self.assertEqual(res["steps"], len(values))
        with self.assertRaisesRegex(ValueError, "status"):
            suite.verify_adaptive(3, 12, values, events, 0, after_status_events=[events[0]])
        extra_name = f"step{len(values)}"
        with self.assertRaisesRegex(ValueError, "output"):
            suite.verify_adaptive(3, 12, {**values, extra_name: b"x"}, events, 0)
        with self.assertRaisesRegex(ValueError, "launch"):
            suite.verify_adaptive(
                3,
                12,
                values,
                [*events, {"name": extra_name, "start": 99, "end": 100, "status": "ok"}],
                0,
            )

    def test_dedup_verifier_catches_duplicate_shared_producer(self):
        _, values = suite.dedup_oracle(3)
        branch_outputs = {f"branch{i}": values[f"branch{i}"] for i in range(3)}
        events = [
            {"name": "shared", "start": 1, "end": 5, "status": "ok"},
            {"name": "branch0", "start": 5, "end": 8, "status": "ok"},
            {"name": "branch1", "start": 5, "end": 8, "status": "ok"},
            {"name": "branch2", "start": 5, "end": 8, "status": "ok"},
        ]
        res = suite.verify_dedup(3, 3, branch_outputs, events, 0)
        self.assertEqual(res["launches"], 4)
        self.assertEqual(res["consumer_peak"], 3)
        with self.assertRaisesRegex(ValueError, "launch"):
            suite.verify_dedup(
                3,
                3,
                branch_outputs,
                [*events, {"name": "shared", "start": 2, "end": 4, "status": "ok"}],
                0,
            )
        with self.assertRaisesRegex(ValueError, "child"):
            suite.verify_dedup(
                3,
                3,
                branch_outputs,
                [events[0], {"name": "branch0", "start": 4, "end": 8, "status": "ok"}, *events[2:]],
                0,
            )

    def test_resource_verifier_catches_shared_cores_and_exclusive_overlap(self):
        specs = {
            "a": {"cores": 2, "exclusive": False, "parents": ()},
            "b": {"cores": 2, "exclusive": False, "parents": ()},
            "alone": {"cores": 2, "exclusive": True, "parents": ()},
        }
        values = graphs.expected({k: () for k in specs}, dict.fromkeys(specs, "0"))
        good = [
            {"name": "a", "start": 1, "end": 5, "status": "ok", "affinity": [0, 1]},
            {"name": "b", "start": 1, "end": 5, "status": "ok", "affinity": [2, 3]},
            {"name": "alone", "start": 5, "end": 9, "status": "ok", "affinity": [0, 1, 2, 3]},
        ]
        res = suite.verify_resources(specs, [0, 1, 2, 3], values, good, 0)
        self.assertEqual(res["peak_cores"], 4)
        for bad_events, reason in [
            (
                [
                    {"name": "a", "start": 1, "end": 5, "status": "ok", "affinity": [0, 1]},
                    {"name": "b", "start": 1, "end": 5, "status": "ok", "affinity": [1, 2]},
                    good[2],
                ],
                "shared CPU",
            ),
            (
                [
                    good[0],
                    good[1],
                    {"name": "alone", "start": 4, "end": 9, "status": "ok", "affinity": [2, 3]},
                ],
                "exclusive",
            ),
            (
                [
                    {"name": "a", "start": 1, "end": 5, "status": "ok", "affinity": [0]},
                    good[1],
                    good[2],
                ],
                "CPU count",
            ),
            (
                [
                    {"name": "a", "start": 1, "end": 5, "status": "ok", "affinity": [0, 9]},
                    good[1],
                    good[2],
                ],
                "allowed CPUs",
            ),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                suite.verify_resources(specs, [0, 1, 2, 3], values, bad_events, 0)

    def test_failure_verifier_catches_consumer_launch_and_post_failure_start(self):
        values = graphs.expected(suite.failure_graph(), dict.fromkeys(suite.failure_graph(), "0"))
        cont_events = [
            {"name": "bad_root", "start": 1, "end": 3, "status": "failed"},
            {"name": "good_root", "start": 1, "end": 5, "status": "ok"},
            {"name": "good_child", "start": 5, "end": 7, "status": "ok"},
        ]
        good_out = {"good_root": values["good_root"], "good_child": values["good_child"]}
        suite.verify_failures("continue", good_out, {"bad_root"}, cont_events, 0)
        suite.verify_failures(
            "fail_fast", {"good_root": values["good_root"]}, {"bad_root"}, cont_events[:2], 0
        )

        with self.assertRaisesRegex(ValueError, "consumer"):
            suite.verify_failures(
                "continue",
                good_out,
                {"bad_root"},
                [*cont_events, {"name": "bad_child", "start": 4, "end": 5, "status": "ok"}],
                0,
            )
        with self.assertRaisesRegex(ValueError, "independent"):
            suite.verify_failures(
                "continue", {"good_root": values["good_root"]}, {"bad_root"}, cont_events[:2], 0
            )
        with self.assertRaisesRegex(ValueError, "fail_fast"):
            suite.verify_failures("fail_fast", good_out, {"bad_root"}, cont_events, 0)
        with self.assertRaisesRegex(ValueError, "bad_root"):
            suite.verify_failures("continue", good_out, set(), cont_events, 0)
        with self.assertRaisesRegex(ValueError, "good_root"):
            suite.verify_failures("fail_fast", {}, {"bad_root", "good_root"}, cont_events[:2], 0)

    def test_live_takeover_and_negative_controls(self):
        class MinimalTakeoverControl(suite.RunnerAdapter):
            name = "takeover-control"

            def run_takeover(self, root, delay, kill_hook):
                pid_file = root / "first.pid"
                thread, done, _ = kill_hook(pid_file)
                attempt1 = root / "attempt1.bin"
                cmd1 = [
                    *adapters.command("target", (), "0", max(delay, 500), str(attempt1)),
                    "--pid-file",
                    str(pid_file),
                ]
                proc1 = subprocess.run(cmd1, cwd=root, check=False)
                thread.join(timeout=5.0)
                if not done.is_set() or proc1.returncode == 0:
                    raise RuntimeError("expected first attempt to be killed")
                attempt2 = root / "attempt2.bin"
                cmd2 = adapters.command("target", (), "0", delay, str(attempt2))
                subprocess.run(cmd2, cwd=root, check=True)
                return attempt2.read_bytes(), 2, lambda: {"attempts": 2}

        result = suite.evaluate_takeover(MinimalTakeoverControl(), delay=20)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["interrupted"], 1)
        self.assertEqual(result["succeeded"], 1)

        expected = graphs.expected({"target": ()}, {"target": "0"})["target"]
        good_events = [
            {"name": "target", "start": 1, "end": None, "status": "started"},
            {"name": "target", "start": 10, "end": 20, "status": "ok"},
        ]
        suite.verify_takeover(expected, expected, 2, good_events, 0)
        with self.assertRaisesRegex(ValueError, "corrupted"):
            suite.verify_takeover(expected, b"stale-writer", 2, good_events, 0)
        with self.assertRaisesRegex(ValueError, "history"):
            suite.verify_takeover(expected, expected, 1, good_events, 0)
        with self.assertRaisesRegex(ValueError, "status"):
            suite.verify_takeover(
                expected, expected, 2, good_events, 0, after_status_events=[good_events[1]]
            )
        with self.assertRaisesRegex(ValueError, "two target attempts"):
            suite.verify_takeover(expected, expected, 2, [good_events[1]], 0)


class PolicyChecks(unittest.TestCase):
    def test_idle_slot_with_ready_work(self):
        tasks = {"a": Task("small", 2), "b": Task("small", 2)}
        slots = [Allocation(0, 4, 2, 2)]
        result = simulate(
            tasks, slots, lambda state: {0: [(0, "a")], 2: [(0, "b")]}.get(state.now, [])
        )
        self.assertEqual(result["seconds_with_unused_fit"], 2)
        self.assertEqual(result["memory_utilization"], 0.5)
        self.assertEqual(simulate(tasks, slots)["seconds_with_unused_fit"], 0)

    def test_honest_policies_beat_first_fit_without_cheating(self):
        cases = {name: (tasks, workers) for name, tasks, workers in scheduling.scenarios()}
        self.assertEqual(simulate(*cases["tiny"])["seconds"], 6)
        self.assertEqual(simulate(*cases["tiny"], scheduling.critical_path)["seconds"], 4)
        self.assertLess(
            simulate(*cases["critical"], scheduling.critical_path)["seconds"],
            simulate(*cases["critical"])["seconds"],
        )
        self.assertGreater(simulate(*cases["starvation"])["max_wait"]["large"], 59)
        self.assertLessEqual(
            simulate(*cases["starvation"], scheduling.easy_backfill)["max_wait"]["large"], 5
        )
        naive_overrun = simulate(*cases["overrun"])
        learned_overrun = simulate(*cases["overrun"], scheduling.adaptive_overrun)
        self.assertGreater(naive_overrun["walltime_evictions"], 0)
        self.assertEqual(learned_overrun["walltime_evictions"], 0)
        self.assertEqual(learned_overrun["lost_core_seconds"], 0)
        self.assertEqual(simulate(*cases["packing"])["completed"], 137)

    def test_dynamic_tasks_stay_hidden_until_parent_completes(self):
        tasks = {
            "probe": Task("probe", 2),
            "secret": Task("child", 1, parents=("probe",), dynamic=True),
            "static": Task("child", 1, parents=("probe",), dynamic=False),
        }
        seen_graphs = []

        def inspect_policy(state):
            seen_graphs.append((state.now, set(state.graph)))
            return scheduling.first_fit(state)

        simulate(tasks, [Allocation(0, 10, 2, 2)], inspect_policy)
        self.assertEqual(seen_graphs[0], (0, {"probe", "static"}))
        self.assertIn("secret", seen_graphs[2][1])

    def test_pool_cap_loss_and_rollover(self):
        _, tasks, workers = next(c for c in scheduling.scenarios() if c[0] == "pool")
        result = simulate(tasks, workers)
        self.assertEqual(result["peak_allocations"], 8)
        self.assertEqual(result["completed"], 2176)
        self.assertEqual(sum(result["completions_per_allocation"]), 2176)
        self.assertGreater(len(result["completions_per_allocation"]), 8)
        self.assertGreater(result["extra_attempts"], 0)
        self.assertGreater(result["lost_core_seconds"], 0)
        with self.assertRaisesRegex(ValueError, "allocation limit"):
            simulate(tasks, workers, limit=7)

    def test_pool_planning_respects_cap_and_rejects_illegal_actions(self):
        tasks, classes = scheduling.planning_scenario()
        result = simulate_pool(tasks, classes, limit=8)
        self.assertLessEqual(result["peak_allocations"], 8)
        self.assertEqual(result["completed"], len(tasks))
        self.assertEqual(set(result["allocations_by_class"]), {"cpu", "highmem", "gpu"})
        self.assertGreater(result["retired_allocations"], 0)
        self.assertEqual(result["zero_work_allocations"], 0)

        with self.assertRaisesRegex(ValueError, "impossible"):
            simulate_pool({"huge": Task("x", 1, gpu=2)}, classes)
        with self.assertRaisesRegex(ValueError, "unknown worker class"):
            simulate_pool(
                {"a": Task("x", 1)},
                classes,
                lambda state: Decision(launch=("missing",)),
            )
        with self.assertRaisesRegex(ValueError, "allocation limit"):
            simulate_pool(
                {"a": Task("x", 1)},
                classes,
                lambda state: Decision(launch=("cpu", "cpu")),
                limit=1,
            )
        instant = {"cpu": WorkerClass("cpu", 2, 4, walltime=10, queue_delay=0)}

        def retire_busy(state):
            if state.now == 0:
                return Decision(launch=("cpu",), starts=((0, "a"),))
            return Decision(retire=(0,))

        with self.assertRaisesRegex(ValueError, "busy"):
            simulate_pool({"a": Task("x", 3)}, instant, retire_busy, limit=2)

    def test_lost_work_only_retries_after_loss(self):
        seen = []

        def observe(state):
            if state.ready:
                seen.append((state.now, list(state.ready)))
            return scheduling.first_fit(state)

        tasks = {"a": Task("one", 3), "b": Task("two", 1, parents=("a",))}
        result = simulate(tasks, [Allocation(0, 6, 1, 1, loss=2), Allocation(2, 6, 1, 1)], observe)
        self.assertEqual(seen, [(0, ["a"]), (2, ["a"]), (5, ["b"])])
        self.assertEqual(result["extra_attempts"], 1)
        self.assertEqual(result["lost_core_seconds"], 2)

    def test_illegal_start_and_unfinished_work(self):
        machine = [Allocation(0, 3, 2, 2)]
        one = Task("small", 1)
        for tasks, starts, reason in [
            ({"a": one}, [], "incomplete"),
            ({"a": one}, [(0, "a")] * 2, "duplicate"),
            ({"a": one, "b": Task("b", 1, parents=("a",))}, [(0, "b")], "unavailable"),
            ({"a": one}, [(1, "a")], "unavailable"),
            ({"a": Task("long", 4)}, [(0, "a")], "walltime"),
            ({"a": Task("gpu", 1, gpu=1)}, [(0, "a")], "resource"),
            ({"a": Task("cpu", 1, cores=3)}, [(0, "a")], "resource"),
            ({"a": Task("memory", 1, memory=2), "b": one}, [(0, "a"), (0, "b")], "resource"),
            ({"a": Task("alone", 1, exclusive=True), "b": one}, [(0, "a"), (0, "b")], "resource"),
            ({"a": Task("alone", 1, exclusive=True), "b": one}, [(0, "b"), (0, "a")], "resource"),
        ]:
            with self.subTest(tasks=tasks), self.assertRaisesRegex(ValueError, reason):
                simulate(tasks, machine, lambda state, starts=starts: starts)

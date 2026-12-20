"""Study controls are durable journal transitions, including during active execution."""

import shutil
import socket
import tempfile
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from praxic_evidence import capture, dispatch
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Pool, Resources, WorkerClass, prepare, runtime
from praxic_evidence.pool.budget import Budget, Limits
from praxic_evidence.pool.state import State
from praxic_evidence.store import Error, Store, digest, parse
from tests.test_native_evidence import CONTENT
from tests.test_native_pool import CPU, CPUS, OK, task, wait_until


class Controls(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def plan(self, *tasks, run="trial", classes=(CPU,), limit=1, **options):
        return prepare(
            self.store,
            "experiment",
            run,
            tasks,
            cwd=self.root,
            directory=self.root / run,
            classes=classes,
            allocation_limit=limit,
            **options,
        )

    def assert_retry_refused(self, pool, before, message):
        self.assertEqual(before["statuses"]["lost"], "unknown_outcome")
        events = pool._read().history
        reason = "Confirmed no external effects"
        with self.assertRaisesRegex(Error, message):
            pool.retry("lost", reason=reason)
        self.assertEqual(pool._read().history, events)
        self.assertEqual(pool.status(), before)
        with self.assertRaisesRegex(Error, message):
            pool._read().apply(
                {
                    "op": "retry",
                    "at": time.time_ns(),
                    "task": "lost",
                    "reason": reason,
                    "prior": pool._read().nodes["lost"]["attempts"][-1]["token"],
                }
            )

    def test_impossible_retry_preserves_the_unknown_outcome(self):
        killed = "import os, signal; os.write(1, b'xx'); os.kill(os.getpid(), signal.SIGKILL)"
        for case in ("exhausted", "last_byte", "local_to"):
            with self.subTest(case=case):
                if case == "local_to":
                    jobs = [
                        task("seed"),
                        task("lost", killed, deps=("seed",), resources=Resources(local_to="seed")),
                    ]
                    pool = self.plan(*jobs, run=case)
                    message = "local_to"
                else:
                    jobs = [task("lost", killed)]
                    if case == "exhausted":
                        jobs.append(task("second"))
                    pool = self.plan(
                        *jobs, run=case, max_storage_bytes=2, failure_mode="continue_on_error"
                    )
                    message = "budget"
                before = pool.run_local()
                self.assert_retry_refused(pool, before, message)
                report = pool.publish(self.store)
                self.assertEqual(report["status"], "unknown_outcome")
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_unrelated_binding_cannot_authorize_an_unfunded_retry(self):
        killed = "import os, signal; os.write(1, b'xx'); os.kill(os.getpid(), signal.SIGKILL)"
        for mode in ("content", "named"):
            for cache_seed in (False, True):
                with self.subTest(mode=mode, cache_seed=cache_seed):
                    rule = {"mode": mode}
                    if mode == "named":
                        rule["cache_name"] = "lost-only"
                    reuse = {"lost": rule}
                    if cache_seed:
                        reuse["seed"] = {"mode": "content"}
                    pool = self.plan(
                        task("seed"),
                        task("lost", killed, deps=("seed",)),
                        run=f"{mode}-{cache_seed}",
                        max_storage_bytes=4,
                        cache_slots=[],
                        policy=Policy(reuse=reuse),
                    )
                    before = pool.run_local()
                    self.assertEqual(before["budget"]["storage_used_bytes"], 4)
                    self.assertEqual(bool(pool._read().bindings), cache_seed)
                    self.assert_retry_refused(pool, before, "budget")
                    report = pool.publish(self.store)
                    self.assertEqual(report["status"], "unknown_outcome")
                    self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_unfunded_retry_rechecks_changed_observations_against_real_candidates(self):
        for source in ("imported", "local", "different_input", "different_observation"):
            with self.subTest(source=source):
                good = self.root / f"{source}.good"
                bad = self.root / f"{source}.bad"
                good.write_text("available")
                bad.write_text("lost")
                marker = self.root / f"{source}.ran"
                command = (
                    "import os, signal\nfrom pathlib import Path\n"
                    f"marker = Path({str(marker)!r})\n"
                    "if marker.exists(): os.write(1,b'xx'); os.kill(os.getpid(),signal.SIGKILL)\n"
                    "marker.touch()\n" + OK
                )
                seed = task("a", command, probes={"libraries": {"lib": str(good)}})
                lost = task("lost", command, probes={"libraries": {"lib": str(bad)}})
                policy = Policy(
                    record=["libraries"],
                    reuse={
                        "*": {"mode": "content", "match": ["libraries.lib"]},
                    },
                )
                if source == "local":
                    pool = self.plan(seed, lost, run=source, max_storage_bytes=4, policy=policy)
                else:
                    if source == "different_input":
                        seed.step["files"] = lost.step["files"] = ["data"]
                        (self.root / "data").write_text("first")
                    cold = self.plan(seed, run=f"{source}-cold", policy=policy)
                    self.assertEqual(cold.run_local()["status"], "succeeded")
                    cold.publish(self.store)
                    (self.root / "data").write_text("second")
                    pool = self.plan(lost, run=source, max_storage_bytes=2, policy=policy)
                    self.assertTrue(pool.manifest["cache"])
                before = pool.run_local()
                self.assertEqual(before["status"], "unknown_outcome")
                if source == "different_input":
                    self.assert_retry_refused(pool, before, "budget")
                    continue
                bad.write_text("third" if source == "different_observation" else "available")
                pool.retry("lost", reason="No external effects")
                events = pool._read().history
                state = State(pool.manifest)
                for event in events[:-1]:
                    state.apply(event)
                for replacement in (
                    dict(events[-1], prior="bad"),
                    {k: v for k, v in events[-1].items() if k != "prior"},
                ):
                    with self.assertRaisesRegex(Error, "different attempt"):
                        state.apply(replacement)
                pool.run_local()
                report = pool.publish(self.store)
                row = report["nodes"]["lost"]
                self.assertEqual(len(row["attempts"]), 1)
                if source == "different_observation":
                    self.assertEqual(row["status"], "unknown_outcome")
                    self.assertFalse(row["cached"])
                else:
                    self.assertEqual(row["status"], "succeeded")
                    self.assertTrue(row["cached"])
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    @unittest.skipUnless(len(CPUS) >= 2, "requires two logical CPUs")
    def test_manual_retry_requires_a_way_out_of_fail_fast(self):
        for case, mode, can_retry in (
            ("failed", "fail_fast", False),
            ("pinned", "fail_fast", False),
            ("both_unknown", "fail_fast", True),
            ("independent", "continue_on_error", True),
        ):
            with self.subTest(case=case):
                release = self.root / f"release-{case}"
                retry = self.root / f"retry-{case}"
                wait = (
                    "import os, signal, time\nfrom pathlib import Path\n"
                    f"while not Path({str(release)!r}).exists(): time.sleep(.01)\n"
                )
                uncertain = (
                    wait
                    + f"if not Path({str(retry)!r}).exists(): os.kill(os.getpid(), signal.SIGKILL)\n"
                    + OK
                )
                other = (
                    uncertain
                    if case in ("both_unknown", "pinned")
                    else wait + "raise SystemExit(1)"
                )
                pool = self.plan(
                    task("seed"),
                    task("lost", uncertain, deps=["seed"]),
                    task(
                        "other",
                        other,
                        deps=["seed"],
                        resources=Resources(local_to="seed" if case == "pinned" else None),
                    ),
                    run=case,
                    classes=[WorkerClass("cpu", 2, 256)],
                    failure_mode=mode,
                )
                with ThreadPoolExecutor(1) as threads:
                    work = threads.submit(pool.run_local, timeout=15)
                    try:
                        wait_until(
                            lambda pool=pool: set(pool.status()["running"]) == {"lost", "other"}
                        )
                    finally:
                        release.touch()
                    before = work.result(timeout=15)
                expected = "unknown_outcome" if case in ("both_unknown", "pinned") else "failed"
                self.assertEqual(before["statuses"]["other"], expected)
                if not can_retry:
                    self.assert_retry_refused(pool, before, "other")
                else:
                    reason = "Confirmed no external effects"
                    retry.touch()
                    pool.retry("lost", reason=reason)
                    if case == "both_unknown":
                        pool.retry("other", reason=reason)
                    after = pool.run_local()
                    self.assertEqual(after["statuses"]["lost"], "succeeded")
                    expected = "succeeded" if case == "both_unknown" else "failed"
                    self.assertEqual(after["statuses"]["other"], expected)
                report = pool.publish(self.store)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_raise_exhausted_budget_and_resume_without_repeating(self):
        pool = self.plan(task("a"), max_allocations=1)
        pool.worker("cpu", seconds=1)
        self.assertEqual(pool.plan()["remaining_allocations"], 0)
        self.assertEqual(pool.run_local()["status"], "incomplete")
        for cap in (1, 0, False):
            with self.assertRaises(Error):
                pool.extend(cap, reason="invalid")
        with self.assertRaises(Error):
            pool.extend(2, reason=" ")
        pool.extend(2, reason="More time approved")
        reopened = Pool(pool.directory)
        self.assertEqual(reopened.plan()["remaining_allocations"], 1)
        self.assertEqual(reopened.run_local()["status"], "succeeded")
        report = reopened.publish(self.store)
        self.assertEqual(len(report["workers"]), 2)
        self.assertEqual(report["budget"]["extensions"][0]["reason"], "More time approved")
        self.assertEqual(len(report["nodes"]["a"]["attempts"]), 1)
        self.assertEqual(pool.manifest["max_allocations"], 1)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
        state = State(pool.manifest)
        with self.assertRaisesRegex(Error, "cap"):
            for event in parse(self.store.blob(self.store.get(report["id"])["native"]))["events"]:
                if event["op"] != "extend":
                    state.apply(event)

    def test_cancel_drain_and_partial_publication(self):
        marker = self.root / "proceed"
        slow = (
            "from pathlib import Path\nimport time\n"
            f"while not Path({str(marker)!r}).exists(): time.sleep(0.01)\n" + OK
        )
        pool = self.plan(
            task("first"),
            task("second", slow, deps=["first"]),
            task("last", deps=["second"]),
            policy=CONTENT,
        )
        with ThreadPoolExecutor(1) as threads:
            launched = threads.submit(pool.run_local)
            try:
                wait_until(lambda: "second" in pool.status()["running"])
                early = pool.publish(self.store, partial=True)
                self.assertEqual(early["status"], "partial")
                self.assertFalse(early["complete"])
                self.assertEqual(list(early["nodes"]), ["first"])
                self.assertEqual(len(View(self.store).by_kind["execution"]), 1)
                self.assertIn("second", early["running"])
                with self.assertRaises(Error):
                    pool.publish(self.store)
                draining = pool.cancel(reason="end of study")
                self.assertEqual(draining["status"], "draining")
                self.assertFalse(pool.plan()["launch"])
            finally:
                marker.touch()
            self.assertEqual(launched.result(timeout=10)["status"], "cancelled")
        final = pool.publish(self.store)
        self.assertEqual(final["cancellation"]["reason"], "end of study")
        self.assertEqual(
            final["statuses"], {"first": "succeeded", "second": "succeeded", "last": "cancelled"}
        )
        self.assertEqual(early["nodes"]["first"], final["nodes"]["first"])
        self.assertEqual(len(View(self.store).by_kind["execution"]), 2)
        self.assertEqual(pool.cancel(reason="again")["cancellation"], final["cancellation"])
        shutil.rmtree(pool.directory)
        with patch("subprocess.Popen", side_effect=AssertionError):
            for report in (early, final):
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_durable_cancel_before_join(self):
        pool = self.plan(task("unstarted"))
        pool.cancel(reason="no longer needed")
        self.assertEqual(pool.run_local()["status"], "cancelled")
        self.assertFalse(pool.publish(self.store)["workers"])
        with self.assertRaises(Error):
            pool.extend(20, reason="no")

    def test_fenced_capture_wakes_before_shutdown_waits_for_the_wrapper(self):
        for already_stopping in (False, True):
            with self.subTest(already_stopping=already_stopping):
                journal = Mock()
                journal.state.running = {"task": {"token": "replacement"}}
                journal.state.nodes = {"task": {"attempts": [{"token": "old"}]}}
                cleanup = Future()
                stopping = {"old": ("interrupted", cleanup)} if already_stopping else {}
                channel, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
                with channel, child, patch.object(runtime, "_shutdown", return_value=cleanup):
                    processes = {"old": ("task", Mock(), channel)}
                    # The wrapper sent its request before the claim was fenced.
                    child.sendall(b"19")
                    self.assertEqual(channel.recv(128), b"19")
                    runtime._poll(None, journal, processes, None, None, stopping)
                    child.setblocking(False)
                    self.assertEqual(child.recv(128), b"")
                    self.assertFalse(cleanup.done())
                    self.assertIn("old", stopping)

    def test_interruption_survives_a_denied_diagnostic_grant(self):
        for limit, repeatable in ((3, True), (3, False), (2, False)):
            with self.subTest(limit=limit, repeatable=repeatable):
                name = f"limit-{limit}-{repeatable}"
                started = self.root / f"started-{name}"
                command = (
                    "import fcntl, termios, time\n"
                    "print('hi', flush=True)\n"
                    # Signal only after the wrapper has drained the diagnostic pipe.
                    "while fcntl.ioctl(1, termios.FIONREAD, bytes(4)) != bytes(4): time.sleep(.01)\n"
                    f"open({str(started)!r},'w').close(); time.sleep(20)"
                )
                pool = self.plan(
                    task("slow", command, repeatable=repeatable), run=name, max_storage_bytes=limit
                )
                with ThreadPoolExecutor(1) as threads:
                    worker = threads.submit(pool.run_local, timeout=10)
                    wait_until(started.exists)
                    pool.cancel(reason="stop now", force=True)
                    expected = "cancelled" if repeatable else "unknown_outcome"
                    self.assertEqual(worker.result(timeout=10)["status"], expected)
                report = pool.publish(self.store)
                (attempt,) = report["nodes"]["slow"]["attempts"]
                self.assertEqual(attempt["status"], "interrupted")
                run = self.store.get(attempt["execution"])
                self.assertEqual(run["status"], "interrupted")
                self.assertGreater(run["elapsed_ns"], 0)
                self.assertEqual(report["budget"]["storage_reserved_bytes"], 0)
                if limit == 3:
                    self.assertEqual(self.store.blob(run["stdout_blob"]), b"hi\n")
                    self.assertEqual(report["budget"]["storage_used_bytes"], 3)
                else:
                    self.assertIsNone(run["stdout_blob"])
                    self.assertIsNone(run["stderr_blob"])
                    self.assertIn("storage_budget", run["error"])
                    self.assertEqual(report["budget"]["storage_used_bytes"], 0)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_force_interrupts_an_active_command(self):
        started = self.root / "started"
        command = f"open({str(started)!r},'w').close(); import time; time.sleep(20); " + OK
        pool = self.plan(task("slow", command, repeatable=True))
        with ThreadPoolExecutor(1) as threads:
            worker = threads.submit(pool.run_local)
            wait_until(started.exists)
            pool.cancel(reason="stop now", force=True)
            self.assertEqual(worker.result(timeout=10)["status"], "cancelled")
        final = pool.publish(self.store)
        self.assertEqual(final["nodes"]["slow"]["attempts"][0]["status"], "interrupted")
        self.assertTrue(final["cancellation"]["force"])

    def test_newly_joined_job_is_not_still_pending_between_sweeps(self):
        pool = self.plan(task("a"), classes=[CPU, WorkerClass("other", 1, 256)], limit=2)
        job = {"job_id": 321, "name": "other-job", "class": "other", "state": "SUBMITTED"}
        observed = []

        def between_sweeps(journal, wid, pending, waits):
            observed.append(list(pending))
            if len(observed) == 2:
                # Exit both synthetic workers without ever launching the task.
                pool.cancel(reason="checked")
                return None, False
            info = dict(journal.state.history[0]["info"])
            info.update(host="remote", facts={}, slurm={"job_id": 321, "name": job["name"]})
            info["class"] = "other"
            journal.append({"op": "join", "at": time.time_ns(), "worker": "a" * 32, "info": info})
            return None, True

        with (
            patch.object(runtime.submissions, "_read", return_value=[job]),
            patch.object(
                runtime.submissions, "cancel", return_value={"requested": [], "unresolved": []}
            ),
            patch.object(runtime.time, "monotonic", return_value=100),
            patch.object(runtime.sharing, "propose", side_effect=between_sweeps),
        ):
            pool.worker("cpu")
        self.assertEqual(observed, [["other"], []])

    def test_multicore_budget_too_small_for_one_millisecond(self):
        pool = self.plan(
            task("wide", resources=Resources(cores=2)),
            classes=[WorkerClass("wide", 2, 256)],
            max_compute_seconds=1,
        )
        state = State(pool.manifest)
        state.budget.used_ns = 998_500_000
        state.apply({"op": "extend", "at": time.time_ns(), "max_allocations": 4, "reason": "more"})
        self.assertEqual(state.report()["status"], "budget_exhausted")
        self.assertTrue(state.complete)

    def test_partial_with_outstanding_slurm_submission(self):
        from praxic_evidence.pool import slurm

        pool = self.plan(task("first"))
        with patch("subprocess.run", side_effect=TimeoutError):
            self.assertEqual(slurm.submit(pool)["reason"], "unknown_outcome")
        partial = pool.publish(self.store, partial=True)
        self.assertTrue(partial["slurm"]["unknown"])
        self.assertFalse(partial["nodes"])
        self.assertEqual(partial, dispatch.inspect_run(self.store, partial["id"]))

    def test_compute_deadline_and_storage_cutoff(self):
        for run, command, options, cause in (
            (
                "compute",
                "import time; time.sleep(6); " + OK,
                {"max_compute_seconds": 1},
                "compute_budget",
            ),
            ("storage", OK, {"max_storage_bytes": 1}, "storage_budget"),
            ("stdout", "print('x'*99); " + OK, {"max_storage_bytes": 10}, "storage_budget"),
        ):
            with self.subTest(run=run):
                pool = self.plan(
                    task("first", command), task("next", deps=["first"]), run=run, **options
                )
                report = pool.run_local()
                self.assertEqual(report["status"], "budget_exhausted", report)
                self.assertEqual(report["budget"]["exhausted"], cause)
                self.assertEqual(report["budget"]["compute_reserved_ns"], 0)
                final = pool.publish(self.store)
                self.assertEqual(final["nodes"]["first"]["attempts"][0]["status"], cause)
                self.assertFalse(final["nodes"]["next"]["attempts"])
                self.assertEqual(dispatch.inspect_run(self.store, final["id"]), final)

    def test_expansion_distinguishes_its_own_timeout_from_budget_exhaustion(self):
        decision = self.root / "slow.py"
        decision.write_text("import time\ndef expand(task,outputs): time.sleep(20); return []\n")
        for seconds, ceiling, cause in ((1, 10, "compute_budget"), (10, 1, "timeout")):
            with self.subTest(cause=cause):
                pool = self.plan(
                    task("first", expand=True, expand_timeout=ceiling),
                    expand=decision,
                    run=cause,
                    max_compute_seconds=seconds,
                )
                status = pool.run_local(timeout=12)
                limited = cause == "compute_budget"
                self.assertEqual(status["status"], "budget_exhausted" if limited else "failed")
                self.assertEqual(status["budget"]["exhausted"], cause if limited else None)
                self.assertEqual(status["budget"]["compute_reserved_ns"], 0)
                final = pool.publish(self.store)
                self.assertEqual(final["nodes"]["first"]["decisions"][0]["status"], cause)
                self.assertEqual(dispatch.inspect_run(self.store, final["id"]), final)

    def test_expansion_cut_short_by_walltime_retries_only_the_decision(self):
        decision = self.root / "expand.py"
        decision.write_text("def expand(task,outputs): return []\n")
        finish = runtime._done
        for receipt in ("missing", "late"):
            with self.subTest(receipt=receipt):
                pool = self.plan(
                    task("first", expand=True, expand_timeout=20), expand=decision, run=receipt
                )

                def expired(journal, name, result, *, receipt=receipt, **kwargs):
                    claim = journal.state.running[name]
                    if claim["action"] != "expand":
                        return finish(journal, name, result, **kwargs)
                    self.assertLess(claim["timeout_ms"], 20000)
                    self.assertTrue(
                        journal.append(
                            {
                                "op": "drain",
                                "worker": claim["worker"],
                                "at": time.time_ns(),
                                "reason": "walltime",
                            }
                        )
                    )
                    if receipt == "missing":
                        return finish(journal, name, None, missing="timeout")
                    return finish(journal, name, dict(result, end=claim["deadline"] + 1))

                with patch.object(runtime, "_done", side_effect=expired):
                    pool.worker("cpu", seconds=5)
                self.assertEqual(pool.status()["statuses"]["first"], "deciding")
                pool.worker("cpu")
                report = pool.publish(self.store)
                first = report["nodes"]["first"]
                self.assertEqual(len(first["attempts"]), 1)
                self.assertEqual(
                    [a["status"] for a in first["decisions"]], ["walltime", "succeeded"]
                )
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_recovery_does_not_release_children_from_a_late_decision(self):
        decision = self.root / "expand.py"
        decision.write_text(
            "from praxic_evidence.pool import Task\n"
            "def expand(task,outputs): return [Task('child',task.step)]\n"
        )
        pool = self.plan(task("first", expand=True), expand=decision, max_compute_seconds=10)
        finish = runtime._done

        def delayed(journal, name, result, **kwargs):
            claim = journal.state.running[name]
            if claim["action"] == "expand":
                self.assertEqual(result["children"][0]["id"], "child")
                result["end"] = claim["mono"] + claim["timeout_ms"] * 10**6 + 1
            return finish(journal, name, result, **kwargs)

        with patch.object(runtime, "_done", side_effect=delayed):
            pool.worker("cpu")
        report = pool.publish(self.store)
        self.assertEqual(report["status"], "budget_exhausted")
        self.assertEqual(set(report["nodes"]), {"first"})
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_missed_grants_cannot_be_charged_or_mistaken_for_a_command_timeout(self):
        # The worker is delayed while the wrapper reaches the initial
        # cutoff. An extension may still commit before the worker reads
        # the result. Only the repeatable case can launch again.
        finish = runtime._done
        for extend, repeatable in ((True, True), (True, False), (False, False)):
            with self.subTest(extend=extend, repeatable=repeatable):
                job = task("work", "import time; time.sleep(.4); " + OK, repeatable=repeatable)
                job.step["timeout"] = 2
                pool = self.plan(job, run=f"late-{extend}-{repeatable}", max_compute_seconds=3)

                def delayed(journal, name, result, *, extend=extend, **kwargs):
                    if result["execution"]["status"] == "timeout":
                        self.assertEqual(result["cutoff_ms"], 100)
                        claim = journal.state.running[name]
                        if extend:
                            self.assertTrue(
                                journal.append(
                                    {
                                        "op": "grant",
                                        "at": time.time_ns(),
                                        "task": name,
                                        "worker": claim["worker"],
                                        "token": claim["token"],
                                        "unit": "ms",
                                        "amount": 1900,
                                    }
                                )
                            )
                            # Omitting the cutoff would assert the command ran for two seconds.
                            without = dict(result)
                            del without["cutoff_ms"]
                            with self.assertRaisesRegex(Error, "Invalid compute cutoff"):
                                journal.state.check_result(claim, without)
                        # A smaller value was never granted to this attempt.
                        with self.assertRaisesRegex(Error, "Invalid compute cutoff"):
                            journal.state.check_result(claim, dict(result, cutoff_ms=99))
                    return finish(journal, name, result, **kwargs)

                with (
                    patch.object(Budget, "propose_timeout", side_effect=[100, 2000]),
                    patch.object(runtime.budget, "service"),
                    patch.object(runtime, "_done", side_effect=delayed),
                ):
                    pool.worker("cpu")
                report = pool.publish(self.store)
                self.assertEqual(report["status"], "succeeded" if repeatable else "unknown_outcome")
                attempts = report["nodes"]["work"]["attempts"]
                self.assertEqual(len(attempts), 2 if repeatable else 1)
                self.assertEqual(attempts[0]["status"], "grant_timeout")
                self.assertEqual(self.store.get(attempts[0]["id"])["timeout_ms"], 100)
                self.assertIsNone(report["budget"]["exhausted"])
                self.assertEqual(report["budget"]["compute_reserved_ns"], 0)
                if not repeatable:
                    self.assertEqual(report["budget"]["compute_used_ns"], 100_000_000)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_timeout_after_receiving_the_full_grant_is_a_command_timeout(self):
        job = task("work", "import time; time.sleep(20); " + OK, repeatable=True)
        job.step["timeout"] = 1
        pool = self.plan(job, max_compute_seconds=3)
        with patch.object(Budget, "propose_timeout", return_value=500):
            pool.worker("cpu")
        report = pool.publish(self.store)
        (attempt,) = report["nodes"]["work"]["attempts"]
        self.assertEqual(attempt["status"], "timeout")
        self.assertEqual(self.store.get(attempt["id"])["timeout_ms"], 1000)
        self.assertIsNone(report["budget"]["exhausted"])
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_exact_capture_and_released_reservations(self):
        pool = self.plan(
            task("a"),
            task("b", deps=["a"]),
            task("c", deps=["b"]),
            max_storage_bytes=4,
            max_compute_seconds=10,
        )
        state = pool.run_local()
        self.assertEqual(state["statuses"], {"a": "succeeded", "b": "succeeded", "c": "cancelled"})
        budget = pool.publish(self.store)["budget"]
        self.assertEqual(budget["storage_used_bytes"], 4)
        self.assertEqual(budget["storage_reserved_bytes"], 0)
        self.assertGreater(budget["compute_used_ns"], 0)
        self.assertLess(budget["compute_used_ns"], 10**10)

    def test_exact_storage_allows_decisions_and_cache_hits_but_never_a_new_command(self):
        decision = self.root / "finish.py"
        decision.write_text("def expand(task,outputs): return []\n")
        # A local alias requires no new capture, even if a different ready
        # command misses the cache after we hit the byte limit.
        pool = self.plan(
            task("one", expand=True),
            task("two"),
            task("different", OK + "\n# miss", deps=("one",)),
            expand=decision,
            policy=CONTENT,
            max_storage_bytes=2,
        )
        report = pool.run_local(timeout=12)
        self.assertEqual(
            report["statuses"], {"one": "succeeded", "two": "succeeded", "different": "cancelled"}
        )
        self.assertEqual(len(pool.collect()["tasks"]["one"]["decisions"]), 1)
        result = pool.publish(self.store)
        self.assertEqual(result["budget"]["storage_used_bytes"], 2)
        self.assertEqual(result["nodes"]["one"]["execution"], result["nodes"]["two"]["execution"])
        self.assertEqual(result["nodes"]["different"]["attempts"], [])
        self.assertEqual(dispatch.inspect_run(self.store, result["id"]), result)

    def test_exact_storage_can_follow_a_foreign_ticket_without_starting_a_command(self):
        policy = Policy(reuse={"seed": {"mode": "fresh"}, "*": {"mode": "content"}})
        opts = {"policy": policy, "sharing": self.root / "shared"}
        first = self.plan(task("seed"), task("foreign", deps=("seed",)), run="producer", **opts)
        self.assertEqual(first.run_local()["status"], "succeeded")
        follower = self.plan(
            task("seed"),
            task("hit", deps=("seed",)),
            task("miss", OK + "\n# other", deps=("seed",)),
            max_storage_bytes=2,
            **opts,
        )
        report = follower.run_local(timeout=10)
        self.assertEqual(
            report["statuses"], {"seed": "succeeded", "hit": "succeeded", "miss": "cancelled"}
        )
        published = follower.publish(self.store)
        self.assertTrue(published["nodes"]["hit"]["cached"])
        self.assertEqual(dispatch.inspect_run(self.store, published["id"]), published)

    def test_exact_storage_can_finish_an_expandable_task(self):
        decision = self.root / "finish.py"
        decision.write_text("def expand(task,outputs): return []\n")
        pool = self.plan(task("finish", expand=True), expand=decision, max_storage_bytes=2)
        self.assertEqual(pool.run_local(timeout=10)["status"], "succeeded")
        self.assertEqual(pool.publish(self.store)["status"], "succeeded")

    @unittest.skipUnless(len(CPUS) >= 2, "requires two logical CPUs")
    def test_tight_budgets_are_shared_and_unused_compute_time_is_reclaimed(self):
        release = self.root / "release"
        code = (
            "import time\nfrom pathlib import Path\n"
            f"while not Path({str(release)!r}).exists(): time.sleep(.01)\n"
        )
        pool = self.plan(
            task("short", code + OK),
            task("long", code + "time.sleep(2.2)\n" + OK),
            classes=[WorkerClass("cpu", 2, 256)],
            max_storage_bytes=4,
            max_compute_seconds=4,
        )
        with ThreadPoolExecutor(1) as threads:
            worker = threads.submit(pool.run_local, timeout=12)
            try:
                status = wait_until(
                    lambda: r if len((r := pool.status())["running"]) == 2 else None
                )
                self.assertEqual(status["budget"]["compute_reserved_ns"], 4_000_000_000)
            finally:
                release.touch()
            self.assertEqual(worker.result(timeout=12)["status"], "succeeded")
        report = pool.publish(self.store)
        self.assertEqual(report["budget"]["storage_used_bytes"], 4)
        self.assertEqual(report["budget"]["storage_reserved_bytes"], 0)
        self.assertLessEqual(report["budget"]["compute_used_ns"], 4_000_000_000)
        events = pool._read().history
        grants = [e for e in events if e["op"] == "grant"]
        self.assertEqual({e["unit"] for e in grants}, {"ms", "bytes"})
        with (
            patch.object(Budget, "propose_timeout", side_effect=AssertionError("live policy")),
            patch.object(Budget, "extra_ms", side_effect=AssertionError("live policy")),
        ):
            self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
        for unit in ("ms", "bytes"):
            altered = State(pool.manifest)
            with self.assertRaisesRegex(Error, "reservation"):
                for event in events:
                    if event.get("unit") == unit:
                        event = dict(event, amount=10**12)
                    altered.apply(event)

    def test_deadline_consumes_pending_grants_without_waiting_for_the_supervisor(self):
        proc = Mock()
        proc.poll.return_value = None
        elapsed = 0
        channel, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self.addCleanup(channel.close)
        limits = Limits(child.detach(), {"compute_limited": True})
        self.addCleanup(limits.socket.close)
        self.assertIsNone(limits.update_timeout())

        def advance(_):
            nonlocal elapsed
            elapsed = next(times)
            if elapsed == 940:
                channel.sendall(b"1200")
                channel.sendall(b"2000")
            return []

        times = iter((910, 940, 1000, 1500, 1600))
        with (
            patch.object(capture, "time") as clock,
            patch.object(capture.os, "set_blocking"),
            patch.object(capture.selectors, "DefaultSelector") as factory,
            patch.object(capture, "_kill") as kill,
        ):
            clock.monotonic_ns.side_effect = lambda: elapsed * 10**6
            selector = factory.return_value.__enter__.return_value
            selector.get_map.side_effect = lambda: elapsed < 1600
            selector.select.side_effect = advance
            self.assertFalse(capture._collect(proc, 1000, {}, update_timeout=limits.update_timeout))
            kill.assert_not_called()
        self.assertIsNone(limits.update_timeout())
        self.assertEqual(limits.timeout_ms, 2000)

    def test_replay_accepts_different_fairness_but_enforces_ceiling_and_hard_cap(self):
        accounting = Budget({"max_allocations": 1, "max_compute_seconds": 2})
        claim = {"action": "execute", "timeout_ms": 100, "timeout_ceiling_ms": 900, "token": "key"}
        resources = Resources(cores=2)
        self.assertEqual(accounting.propose_timeout(claim, resources, parallelism=2), 500)
        accounting.check_reservation(claim, resources)
        accounting.reserve(claim, resources)
        with self.assertRaisesRegex(Error, "reservation"):
            accounting.grant(claim, "ms", 801)
        accounting.grant(claim, "ms", 800)()
        self.assertEqual(accounting.reserved_ns, 1_800_000_000)
        with self.assertRaisesRegex(Error, "reservation"):
            accounting.check_reservation(dict(claim, timeout_ms=101), resources)

    @unittest.skipUnless(len(CPUS) >= 3, "requires three logical CPUs")
    def test_newly_released_child_leaves_time_for_an_older_claim_to_renew(self):
        release, first, second = (self.root / name for name in ("release", "first", "second"))

        def gated(path):
            return (
                "import time\nfrom pathlib import Path\n"
                f"while not Path({str(path)!r}).exists(): time.sleep(.01)\n" + OK
            )

        pool = self.plan(
            task("long", gated(release), resources=Resources(seconds=35)),
            task("early", gated(first)),
            task("parent", gated(second)),
            task("child", gated(release), deps=["parent"]),
            classes=[WorkerClass("cpu", 3, 256, walltime=120)],
            max_compute_seconds=60,
        )
        with ThreadPoolExecutor(1) as threads:
            worker = threads.submit(pool.run_local, timeout=30)
            try:
                wait_until(lambda: set(pool._read().running) == {"early", "long", "parent"})
                first.touch()
                # The long command receives a share while its original
                # twenty-second deadline is still far away.
                wait_until(lambda: pool._read().running["long"]["timeout_ms"] > 21_000)
                second.touch()
                wait_until(lambda: "child" in pool._read().running)
                state = pool._read()
                self.assertEqual(set(state.running), {"long", "child"})
                self.assertFalse(state.ready)
                self.assertGreater(state.running["long"]["timeout_ms"], 21_000)
                self.assertGreater(state.running["child"]["timeout_ms"], 1000)
            finally:
                first.touch()
                second.touch()
                release.touch()
            self.assertEqual(worker.result()["status"], "succeeded")
        report = pool.publish(self.store)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_one_ready_parent_does_not_reserve_all_capture_space_in_a_parallel_pool(self):
        pool = self.plan(
            task("parent"), task("child", deps=["parent"]), limit=4, max_storage_bytes=100
        )
        self.assertEqual(pool.run_local(timeout=15)["status"], "succeeded")
        state = State(pool.manifest)
        for event in pool._read().history:
            state.apply(event)
            if event["op"] == "start" and event["task"] == "parent":
                self.assertEqual(state.budget.free_bytes, 100)
                self.assertFalse(state.ready)
                self.assertIn("child", state.waiting)
        self.assertEqual(state.budget.used_bytes, 4)
        self.assertEqual(state.budget.reserved_bytes, 0)
        self.assertEqual(pool.publish(self.store)["budget"]["storage_used_bytes"], 4)

    def test_incomplete_output_set_only_reserves_and_stores_diagnostics(self):
        for name, setup, message, charge in (
            ("missing", "", "missing output: z", 0),
            ("directory", "os.mkdir('z'); print('ok')", "output is not a regular file: z", 3),
            ("link", "os.symlink('out','z'); print(1)", "output is a symbolic link: z", 2),
        ):
            with self.subTest(name=name):
                command = "import os; open('out','wb').write(b'unused output'); " + setup
                first = task("first", command)
                first.step["outputs"].append("z")
                # The valid prefix may fit or exceed the remaining budget.
                pool = self.plan(first, run=name, max_storage_bytes=10 if name == "missing" else 32)
                result = pool.run_local(timeout=10)
                self.assertEqual(result["budget"]["storage_used_bytes"], charge)
                self.assertFalse((pool.directory / "blobs" / digest(b"unused output")).exists())
                (attempt,) = pool._read().nodes["first"]["attempts"]
                self.assertEqual(attempt["status"], "output_error")
                self.assertEqual(attempt["result"]["execution"]["error"], message)
                report = pool.publish(self.store)
                self.assertEqual(report["budget"]["storage_reserved_bytes"], 0)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_failure_after_capture_starts_cannot_refund_untracked_bytes(self):
        budget = Budget({"max_allocations": 1, "max_storage_bytes": 10})
        claim = {"action": "execute", "timeout_ms": 100, "timeout_ceiling_ms": 100}
        budget.reserve(claim, Resources())
        budget.grant(claim, "bytes", 7)()
        result = {"execution": {"status": "output_error", "elapsed_ns": 10}, "captured_bytes": 1}
        budget.settle(claim, result, {})
        self.assertEqual(budget.used_bytes, 7)
        self.assertEqual(budget.reserved_bytes, 0)

    def test_invalid_budget_values_are_rejected_before_staging(self):
        for field in ("max_compute_seconds", "max_storage_bytes"):
            for value in (0, -1, 0.5, True):
                with self.subTest(field=field, value=value), self.assertRaisesRegex(Error, field):
                    self.plan(task("a"), **{field: value})
        self.assertFalse((self.root / "trial").exists())

    def test_class_limits_include_queued_jobs(self):
        cpu = WorkerClass("cpu", 1, 256, max_concurrent=1)
        pool = self.plan(*[task(f"t{i}") for i in range(4)], classes=[cpu], limit=3)
        self.assertEqual(pool.plan()["launch"], ["cpu"])
        self.assertEqual(pool.plan(["cpu"])["launch"], [])
        if len(CPUS) >= 2:
            with self.assertRaisesRegex(Error, "concurrent limit"):
                pool.run_local(["cpu", "cpu"])
        self.assertEqual(pool.run_local()["peak_allocations"], 1)

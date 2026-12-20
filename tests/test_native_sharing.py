"""Cross-pool followers can publish first and verify without either queue."""

import os
import secrets
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch, worker
from praxic_evidence.graph import View
from praxic_evidence.pool import Resources, prepare, sharing, slurm
from praxic_evidence.store import Error, Store, parse
from tests.test_native_evidence import CONTENT
from tests.test_native_pool import CPU, CPUS, OK, task, wait_until


def ghost(pool, pid=2**30, *, host=None):
    """Join a worker for a process that is already gone, as after SIGKILL."""
    journal = pool.journal()
    journal.refresh(check=True)
    me = worker._identity(os.getpid())
    wid = secrets.token_hex(16)
    info = {
        "host": host or os.uname().nodename,
        "pid": pid,
        "class": "cpu",
        "slurm": None,
        "cpus": [CPUS[0]],
        "numa": [[0, [CPUS[0]]]],
        "devices": [],
        "memory": 256,
        "boot_id": me["boot_id"],
        "start_ticks": me["start_ticks"] if pid == os.getpid() else 1,
        "facts": {},
        "start_mono": time.monotonic_ns(),
        "duration_ns": 30 * 10**9,
    }
    assert journal.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
    return journal, wid


def ops(pool):
    return [e["op"] for e in pool.journal().refresh(check=True).history]


class Sharing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def plan(self, run, *tasks, limit=1, directory=None, **options):
        return prepare(
            self.store,
            "experiment",
            run,
            tasks,
            cwd=self.root,
            directory=self.root / run if directory is None else directory,
            classes=[CPU],
            allocation_limit=limit,
            sharing=self.root / "shared",
            policy=CONTENT,
            **options,
        )

    def test_follow_shared_result_across_concurrent_submissions(self):
        marker, go = self.root / "launches", self.root / "release"
        command = (
            "from pathlib import Path\nimport time\n"
            f"open({str(marker)!r},'a').write('!')\n"
            f"while not Path({str(go)!r}).exists(): time.sleep(0.02)\n" + OK
        )
        left = self.plan("left", task("producer", command))
        right = self.plan("right", task("a", command), task("b", command), task("other"))
        with ThreadPoolExecutor(2) as threads:
            first = threads.submit(left.run_local)
            try:
                wait_until(marker.exists)
                second = threads.submit(right.run_local)
                wait_until(lambda: right.status()["statuses"]["other"] == "succeeded")
                self.assertEqual(right.status()["statuses"]["a"], "ready")
            finally:
                go.touch()
            for future in (first, second):
                self.assertEqual(future.result(timeout=10)["status"], "succeeded")
        self.assertEqual(marker.read_text(), "!")
        # Publishing the follower automatically imports a checked producer prefix.
        follower = right.publish(self.store)
        producer = left.publish(self.store)
        for name in ("a", "b"):
            step = follower["nodes"][name]
            self.assertTrue(step["cached"])
            self.assertFalse(step["attempts"])
            self.assertEqual(step["execution"], producer["nodes"]["producer"]["execution"])
            self.assertIsNone(step["elapsed_ns"])
        self.assertEqual(len(View(self.store).by_kind["execution"]), 2)
        shutil.rmtree(left.directory)
        self.assertEqual(right.publish(self.store), follower)
        shutil.rmtree(right.directory)
        self.assertEqual(dispatch.inspect_run(self.store, follower["id"]), follower)
        self.assertEqual(dispatch.inspect_run(self.store, producer["id"]), producer)

    def test_one_prefix_covers_multiple_claims_after_the_producer_is_removed(self):
        tasks = [task(f"item{i}", f"open('out','w').write('{i}')") for i in range(4)]
        owner = self.plan("owner", *tasks)
        follower = self.plan("follower", *tasks)
        self.assertEqual(owner.run_local()["status"], "succeeded")
        self.assertEqual(follower.run_local()["status"], "succeeded")
        shutil.rmtree(owner.directory)
        rows = follower.collect()["tasks"].values()
        claims = [parse(follower.blob(row["reuse"]["source"]["shared"]["native"])) for row in rows]
        self.assertEqual(len({claim["prefix"]["chunk"] for claim in claims}), 1)
        with patch.object(sharing, "snapshot", wraps=sharing.snapshot) as snapshots:
            report = follower.publish(self.store)
        self.assertEqual(snapshots.call_count, 1)
        self.assertTrue(all(node["cached"] for node in report["nodes"].values()))
        self.assertEqual(len(View(self.store).related("manager_run", owner.submission)), 1)
        shutil.rmtree(follower.directory)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_later_hit_retains_just_new_events_and_imports_the_longer_prefix(self):
        started, go = self.root / "started", self.root / "release"
        command = (
            "from pathlib import Path\nimport time\n"
            f"Path({str(started)!r}).touch()\n"
            f"while not Path({str(go)!r}).exists(): time.sleep(0.01)\n" + OK
        )
        tasks = [task("a"), task("b", command, deps=["a"])]
        owner = self.plan("owner", *tasks)
        follower = self.plan("follower", *tasks)
        journal, wid = ghost(follower, pid=os.getpid())
        waits = sharing.Waits(0)

        def adopt():
            event, _ = sharing.propose(journal, wid, (), waits)
            self.assertEqual(event["op"], "reuse")
            self.assertTrue(journal.append(event))
            claim = parse(follower.blob(event["source"]["shared"]["native"]))
            return claim["prefix"]

        with ThreadPoolExecutor(1) as threads:
            worker = threads.submit(owner.run_local, timeout=20)
            try:
                wait_until(started.exists)
                first = adopt()
            finally:
                go.touch()
            self.assertEqual(worker.result()["status"], "succeeded")
        last = adopt()
        chunk = parse(follower.blob(last["chunk"]))
        self.assertEqual(chunk["previous"], first["chunk"])
        self.assertEqual(len(chunk["events"]), last["length"] - first["length"])
        self.assertTrue(
            journal.append({"op": "leave", "worker": wid, "at": time.time_ns(), "reason": "done"})
        )
        shutil.rmtree(owner.directory)
        self.assertEqual(follower.publish(self.store)["status"], "succeeded")
        self.assertEqual(len(View(self.store).related("manager_run", owner.submission)), 1)

    def test_reciprocal_sharing_publishes_one_run_per_submission(self):
        from praxic_evidence.pool import runtime

        tasks = [task("a"), task("b", deps=["a"]), task("c", deps=["b"])]
        left, right = self.plan("left", *tasks), self.plan("right", *tasks)
        workers = {pool: ghost(pool, pid=os.getpid()) for pool in (left, right)}

        def advance(pool, expected):
            journal, wid = workers[pool]
            event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
            self.assertEqual(event["op"], expected)
            self.assertTrue(journal.append(event))
            if expected == "start":
                name = event["task"]
                proc, _ = runtime._launch(pool, journal.state, name, subprocess.DEVNULL)
                self.assertEqual(proc.wait(timeout=10), 0)
                self.assertTrue(runtime._done(journal, name, runtime._result(pool, event["token"])))

        # Alternate producers. The submissions refer to each other, but the
        # actual computations form one chain, a -> b -> c.
        for producer, follower in ((left, right), (right, left), (left, right)):
            advance(producer, "start")
            advance(follower, "reuse")
        for journal, wid in workers.values():
            self.assertTrue(
                journal.append(
                    {"op": "leave", "worker": wid, "at": time.time_ns(), "reason": "done"}
                )
            )
        shutil.rmtree(left.directory)
        report = right.publish(self.store)
        self.assertEqual(right.publish(self.store), report)
        shutil.rmtree(right.directory)
        view = View(self.store)
        self.assertEqual(len(view.by_kind["execution"]), 3)
        self.assertEqual(len(view.by_kind["manager_run"]), 2)
        for run in view.by_kind["manager_run"]:
            self.assertEqual(dispatch.inspect_run(self.store, run["id"])["id"], run["id"])

    def test_transitive_sharing_survives_retiring_both_earlier_queues(self):
        first = task("first")
        second = task("second", OK + "\n# second")
        left = self.plan("left", first)
        middle = self.plan("middle", first, second)
        right = self.plan("right", second)
        self.assertEqual(left.run_local()["status"], "succeeded")
        self.assertEqual(middle.run_local()["status"], "succeeded")
        shutil.rmtree(left.directory)
        self.assertEqual(right.run_local()["status"], "succeeded")
        shutil.rmtree(middle.directory)
        report = right.publish(self.store)
        self.assertTrue(report["nodes"]["second"]["cached"])
        self.assertEqual(len(View(self.store).by_kind["execution"]), 2)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_interrupted_ancestor_transfer_retries_the_entire_traversal(self):
        first = task("first", "open('out','w').write('ancestor')")
        second = task("second")
        left = self.plan("left", first)
        middle = self.plan("middle", first, second)
        right = self.plan("right", second)
        self.assertEqual(left.run_local()["status"], "succeeded")
        self.assertEqual(middle.run_local()["status"], "succeeded")
        output = left.collect()["tasks"]["first"]["outputs"]["out"]
        journal, wid = ghost(right, pid=os.getpid())
        waits = sharing.Waits(0)
        transfer = type(middle).transfer_blob

        def interrupt(source, key, destination):
            if key == output:
                raise OSError("interrupted transfer")
            return transfer(source, key, destination)

        with (
            patch.object(type(middle), "transfer_blob", interrupt),
            self.assertRaisesRegex(OSError, "interrupted transfer"),
        ):
            sharing.propose(journal, wid, (), waits)
        event, _ = sharing.propose(journal, wid, (), waits)
        self.assertEqual(event["op"], "reuse")
        self.assertTrue(journal.append(event))
        self.assertEqual(right.blob(output), b"ancestor")
        shutil.rmtree(left.directory)
        shutil.rmtree(middle.directory)
        self.assertTrue(right.publish(self.store, partial=True)["nodes"]["second"]["cached"])

    def test_shared_snapshot_includes_extension_spent_during_accounting(self):
        owner = self.plan("producer", task("stage"), max_allocations=1)
        follower = self.plan("follower", task("stage"))
        self.assertEqual(owner.run_local()["status"], "succeeded")
        journal, wid = ghost(follower, pid=os.getpid())
        accounting = slurm.accounting
        extended = False

        def extend_between_reads(pool, *, workers):
            nonlocal extended
            if pool.submission == owner.submission and not extended:
                extended = True
                owner.extend(2, reason="additional allocation")
                with (
                    slurm._locked(owner) as jobs,
                    patch(
                        "subprocess.run", return_value=subprocess.CompletedProcess([], 0, "42", "")
                    ),
                ):
                    self.assertEqual(slurm._launch(owner, jobs, "cpu"), "SUBMITTED")
            return accounting(pool, workers=workers)

        with patch.object(slurm, "accounting", side_effect=extend_between_reads):
            event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertTrue(extended)
        self.assertTrue(journal.append(event))
        shutil.rmtree(owner.directory)
        self.assertTrue(follower.publish(self.store, partial=True)["nodes"]["stage"]["cached"])
        (run,) = View(self.store).related("manager_run", owner.submission)
        self.assertEqual(
            dispatch.inspect_run(self.store, run["id"])["budget"]["max_allocations"], 2
        )

    def test_swapping_a_shared_output_before_commit_is_rejected(self):
        owner = self.plan("owner", task("a"))
        follower = self.plan("follower", task("b"))
        self.assertEqual(owner.run_local()["status"], "succeeded")
        journal, wid = ghost(follower, pid=os.getpid())
        event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertEqual(event["op"], "reuse")
        wrong = dict(event, outputs={"out": "a" * 64})
        with self.assertRaisesRegex(Error, "Shared claim"):
            journal.append(wrong)
        self.assertTrue(journal.append(event))

    def test_sharing_directory_must_be_separate(self):
        for folder in (
            "",
            self.store.path / "private",
            self.root / "left",
            self.root / "left" / "events",
        ):
            with self.subTest(folder=folder), self.assertRaisesRegex(Error, "shar"):
                prepare(
                    self.store,
                    "experiment",
                    "left",
                    [task("a")],
                    cwd=self.root,
                    directory=self.root / "left",
                    classes=[CPU],
                    allocation_limit=1,
                    sharing=folder,
                    policy=CONTENT,
                )

    def test_unequal_keys_and_fresh_policy_never_share(self):
        from praxic_evidence.policy import Policy

        left = self.plan("left", task("a"))
        right = self.plan("right", task("b", OK + "\n#different"))
        fresh = prepare(
            self.store,
            "experiment",
            "fresh",
            [task("a")],
            cwd=self.root,
            directory=self.root / "fresh",
            classes=[CPU],
            allocation_limit=1,
            sharing=self.root / "shared",
            policy=Policy(),
        )
        for pool in (left, right, fresh):
            pool.run_local()
            self.assertEqual(sum(n["fresh"] for n in pool.publish(self.store)["nodes"].values()), 1)
        self.assertEqual(len(View(self.store).by_kind["execution"]), 3)

    def test_unknown_producer_blocks_a_second_submission(self):
        marker = self.root / "count"
        command = (
            f"open({str(marker)!r},'a').write('!')\n"
            "import os, signal; os.kill(os.getpid(),signal.SIGKILL)"
        )
        producer = self.plan("producer", task("first", command))
        other = self.plan("other", task("second", command))
        self.assertEqual(producer.run_local()["status"], "unknown_outcome")
        self.assertEqual(other.run_local()["status"], "failed")
        self.assertEqual(marker.read_text(), "!")
        refused = other.publish(self.store)
        self.assertEqual(refused["failures"]["second"], "shared_unknown_outcome")
        self.assertFalse(refused["nodes"]["second"]["attempts"])
        self.assertEqual(dispatch.inspect_run(self.store, refused["id"]), refused)

    def test_unlaunched_retry_does_not_void_a_shared_ticket(self):
        marker = self.root / "count"
        command = (
            f"open({str(marker)!r},'a').write('!')\n"
            "import os, signal; os.write(1,b'x'); os.kill(os.getpid(),signal.SIGKILL)"
        )
        producer = self.plan("producer", task("first", command), max_storage_bytes=1)
        self.assertEqual(producer.run_local()["status"], "unknown_outcome")
        producer.retry("first", reason="Investigated the interrupted command")
        state = producer._read()
        position, start = next((i, e) for i, e in enumerate(state.history) if e["op"] == "start")
        prior = dict(start, position=position)
        self.assertEqual(sharing._judge(state, prior, start["key"]), "busy")
        self.assertEqual(producer.run_local()["status"], "unknown_outcome")
        self.assertIn("budget_skip", ops(producer))
        other = self.plan("other", task("second", command))
        self.assertEqual(other.run_local()["failures"], {"second": "shared_unknown_outcome"})
        self.assertEqual(marker.read_text(), "!")
        report = producer.publish(self.store)
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_two_submissions_race_to_supply_one_execution(self):
        marker = self.root / "launched"
        command = f"open({str(marker)!r},'a').write('!')\nimport time; time.sleep(.15)\n" + OK
        pools = [self.plan(run, task(run, command)) for run in ("left", "right")]
        with ThreadPoolExecutor(2) as threads:
            results = list(threads.map(lambda pool: pool.run_local(timeout=20), pools))
        self.assertEqual(marker.read_text(), "!")
        self.assertEqual([r["status"] for r in results], ["succeeded", "succeeded"])
        nodes = [next(iter(p.publish(self.store)["nodes"].values())) for p in pools]
        self.assertEqual(nodes[0]["execution"], nodes[1]["execution"])
        self.assertEqual(sum(row["fresh"] for row in nodes), 1)

    def counted(self, name):
        marker = self.root / name
        command = f"open({str(marker)!r},'a').write('!')\n" + OK
        return marker, command

    def test_removed_queue_cannot_crash_followers_or_authorize_an_unsafe_repeat(self):
        for owner, peer in ((False, True), (True, False), (True, True)):
            with self.subTest(owner=owner, peer=peer):
                tag = f"{owner}-{peer}"
                marker, command = self.counted(f"launched-{tag}")
                left = self.plan(f"left-{tag}", task("first", command, repeatable=owner))
                self.assertEqual(left.run_local()["status"], "succeeded")
                shutil.rmtree(left.directory)
                right = self.plan(
                    f"right-{tag}",
                    task("again", command, repeatable=peer),
                    task("other", OK + f"\n# {tag}"),
                    failure_mode="continue_on_error",
                )
                result = right.run_local(timeout=15)
                self.assertEqual(result["statuses"]["other"], "succeeded")
                self.assertEqual(len(result["workers"]), 1)
                if owner and peer:
                    self.assertEqual(result["status"], "succeeded")
                    self.assertEqual(marker.read_text(), "!!")
                else:
                    self.assertEqual(result["failures"], {"again": "shared_unknown_outcome"})
                    self.assertEqual(marker.read_text(), "!")
                report = right.publish(self.store)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_producer_cleanup_can_remove_the_plan_before_the_directory(self):
        for repeatable in (True, False):
            with self.subTest(repeatable=repeatable):
                marker, command = self.counted(f"launched-{repeatable}")
                left = self.plan(
                    f"left-{repeatable}", task("first", command, repeatable=repeatable)
                )
                self.assertEqual(left.run_local()["status"], "succeeded")
                (left.directory / "plan.json").unlink()
                right = self.plan(f"right-{repeatable}", task("again", command, repeatable=True))
                status = right.run_local(timeout=15)
                if repeatable:
                    self.assertEqual(status["status"], "succeeded")
                    self.assertEqual(marker.read_text(), "!!")
                else:
                    self.assertEqual(status["failures"], {"again": "shared_unknown_outcome"})
                    self.assertEqual(marker.read_text(), "!")

    def test_corrupted_producer_plan_is_not_treated_as_cleanup(self):
        left = self.plan("producer", task("first", repeatable=True))
        self.assertEqual(left.run_local()["status"], "succeeded")
        (left.directory / "plan.json").write_text("{}")
        right = self.plan("follower", task("again", repeatable=True))
        journal, wid = ghost(right)
        with self.assertRaises(Error) as caught:
            sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertEqual(caught.exception.code, "corrupt")

    def test_new_submission_at_a_discarded_path_respects_the_old_ticket(self):
        for repeatable in (False, True):
            with self.subTest(repeatable=repeatable):
                marker, command = self.counted(f"runs-{repeatable}")
                original = self.plan(
                    f"original-{repeatable}", task("first", command, repeatable=repeatable)
                )
                self.assertEqual(original.run_local()["status"], "succeeded")
                shutil.rmtree(original.directory)
                replacement = self.plan(
                    f"replacement-{repeatable}",
                    task("again", command, repeatable=True),
                    directory=original.directory,
                )
                self.assertNotEqual(original.submission, replacement.submission)
                result = replacement.run_local(timeout=15)
                if repeatable:
                    self.assertEqual(result["status"], "succeeded")
                    follower = self.plan("third", task("third", command, repeatable=True))
                    self.assertEqual(follower.run_local(timeout=15)["status"], "succeeded")
                    self.assertTrue(follower.publish(self.store)["nodes"]["third"]["cached"])
                    self.assertEqual(marker.read_text(), "!!")
                else:
                    self.assertEqual(result["failures"], {"again": "shared_unknown_outcome"})
                    self.assertEqual(marker.read_text(), "!")
                report = replacement.publish(self.store)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_replaced_queue_does_not_extend_a_cached_producer_journal(self):
        producer = self.plan("producer", task("first"))
        journal, wid = ghost(producer, pid=os.getpid())
        event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertTrue(journal.append(event))
        follower = self.plan("follower", task("second"))
        mine, me = ghost(follower, pid=os.getpid())
        waits = sharing.Waits(0)
        self.assertEqual(sharing.propose(mine, me, (), waits), (None, True))
        shutil.rmtree(producer.directory)
        other = self.plan(
            "other", task("unrelated", OK + "\n# other"), directory=producer.directory
        )
        self.assertEqual(other.run_local(timeout=15)["status"], "succeeded")
        before = ops(other)
        refusal, waiting = sharing.propose(mine, me, (), waits)
        self.assertFalse(waiting)
        self.assertEqual(refusal["error"], "shared_unknown_outcome")
        self.assertTrue(mine.append(refusal))
        self.assertEqual(ops(other), before)

    def test_removed_queue_while_the_follower_is_already_waiting(self):
        producer = self.plan("producer", task("first"))
        journal, wid = ghost(producer, pid=os.getpid())
        event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertTrue(journal.append(event))
        follower = self.plan("follower", task("second"))
        mine, me = ghost(follower, pid=os.getpid())
        waits = sharing.Waits(0)
        self.assertEqual(sharing.propose(mine, me, (), waits), (None, True))
        shutil.rmtree(producer.directory)
        refusal, waiting = sharing.propose(mine, me, (), waits)
        self.assertFalse(waiting)
        self.assertEqual(refusal["error"], "shared_unknown_outcome")
        self.assertTrue(mine.append(refusal))
        self.assertFalse(mine.state.nodes["second"]["attempts"])

    def test_follower_voids_a_ticket_whose_writer_died_before_start(self):
        marker, command = self.counted("launched")
        producer = self.plan("producer", task("first", command))
        journal, wid = ghost(producer)
        # The dead writer linked its ticket, then never linked the start.
        event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertEqual(event["op"], "start")
        follower = self.plan("follower", task("second", command))
        self.assertEqual(follower.run_local(timeout=20)["status"], "succeeded")
        self.assertEqual(marker.read_text(), "!")
        # The follower fenced the writer at the ticket's position.
        self.assertEqual(ops(producer)[journal.length], "lost")
        self.assertEqual(producer.status()["statuses"], {"first": "ready"})
        self.assertEqual(len(follower.status()["workers"]), 1)
        node = follower.publish(self.store)["nodes"]["second"]
        self.assertTrue(node["fresh"])

    def test_follower_fences_a_dead_producer_after_start(self):
        for repeatable in (False, True):
            with self.subTest(repeatable=repeatable):
                marker, command = self.counted(f"launched-{repeatable}")
                producer = self.plan(
                    f"producer-{repeatable}", task("first", command, repeatable=repeatable)
                )
                journal, wid = ghost(producer)
                event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
                self.assertTrue(journal.append(event))
                follower = self.plan(
                    f"follower-{repeatable}", task("second", command, repeatable=repeatable)
                )
                result = follower.run_local(timeout=20)
                self.assertEqual(len(follower.status()["workers"]), 1)
                self.assertIn("lost", ops(producer))
                if repeatable:
                    # A lost repeatable attempt may run again, here in the follower.
                    self.assertEqual(result["status"], "succeeded")
                    self.assertEqual(marker.read_text(), "!")
                    self.assertEqual(producer.status()["statuses"], {"first": "ready"})
                    continue
                self.assertEqual(result["status"], "failed")
                self.assertFalse(marker.exists())
                self.assertEqual(producer.status()["status"], "unknown_outcome")
                refused = follower.publish(self.store)
                self.assertEqual(refused["failures"]["second"], "shared_unknown_outcome")
                self.assertFalse(refused["nodes"]["second"]["attempts"])

    def test_follower_stops_waiting_for_a_decision_nobody_can_run(self):
        marker, command = self.counted("launched")
        entered = self.root / "entered"
        decision = self.root / "decision.py"
        decision.write_text(
            "from pathlib import Path\nimport time\ndef expand(task, outputs):\n"
            f"    Path({str(entered)!r}).touch()\n"
            "    time.sleep(60)\n"
            "    return []\n"
        )
        producer = self.plan(
            "producer", task("first", command, expand=True), expand=decision, lease_seconds=1
        )
        owner = producer.start_worker("cpu", cpus=[CPUS[0]])
        self.addCleanup(lambda: owner.poll() is None and owner.kill())
        wait_until(entered.exists)
        owner.kill()
        owner.wait(timeout=10)
        follower = self.plan("follower", task("second", command), lease_seconds=1)
        started = time.monotonic()
        result = follower.run_local(timeout=20)
        self.assertLess(time.monotonic() - started, 15)
        # The execution is known but its stage cannot finish. A non-repeatable
        # command is never run a second time by the follower.
        self.assertEqual(result["status"], "failed")
        self.assertEqual(marker.read_text(), "!")
        self.assertEqual(producer.status()["statuses"], {"first": "deciding"})
        self.assertEqual(len(follower.status()["workers"]), 1)
        refused = follower.publish(self.store)
        self.assertEqual(refused["failures"]["second"], "shared_unknown_outcome")

    def test_follower_waits_for_confirmed_replacement_but_not_abandoned_ledger(self):
        started, go = self.root / "started", self.root / "go"
        command = (
            "from pathlib import Path\nimport time\n"
            f"Path({str(started)!r}).touch()\n"
            f"while not Path({str(go)!r}).exists(): time.sleep(.01)\n" + OK
        )
        decision = self.root / "decide.py"
        decision.write_text("def expand(task, outputs): return []\n")
        pool = self.plan(
            "producer", task("stage", command, expand=True), expand=decision, lease_seconds=10
        )
        owner = pool.start_worker("cpu", cpus=[CPUS[0]])
        self.addCleanup(lambda: owner.poll() is None and owner.kill())
        wait_until(started.exists)
        owner.send_signal(signal.SIGUSR1)
        wait_until(lambda: next(iter(pool.status()["workers"].values()))["state"] == "draining")
        go.touch()
        self.assertEqual(owner.wait(timeout=10), 0)
        self.assertEqual(pool.status()["statuses"]["stage"], "deciding")
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "1234", "")):
            job = slurm.submit(pool)["jobs"][0]
        peer = sharing._Producer(pool)
        history = peer.journal.state.history
        pos = next(i for i, e in enumerate(history) if e["op"] == "start")
        prior = {**history[pos], "position": pos}

        def settle(now):
            with patch.object(sharing, "time") as clock:
                clock.monotonic.return_value = now
                return peer.settle(prior, prior["key"], False, 0)

        self.assertEqual(settle(100), "wait")
        self.assertEqual(settle(111), "wait")
        for now in (116, 131, 146):
            pending = {job["name"]: [(1234, "PENDING", "0:0", "sacct")]}
            with patch.object(slurm, "_sacct", return_value=(pending, None, True)):
                slurm.sync(pool)
            self.assertEqual(settle(now), "wait")
        self.assertEqual(settle(167), "decline")

    def test_failed_decision_does_not_authorize_another_nonrepeatable_launch(self):
        marker, command = self.counted("executions")
        decision = self.root / "invalid.py"
        decision.write_text("def expand(task, outputs): raise ValueError('bad decision')\n")
        producer = self.plan("producer", task("first", command, expand=True), expand=decision)
        self.assertEqual(producer.run_local()["status"], "failed")
        other = self.plan("other", task("second", command))
        self.assertEqual(other.run_local()["failures"], {"second": "shared_unknown_outcome"})
        self.assertEqual(marker.read_text(), "!")

    @unittest.skipUnless(len(CPUS) >= 2, "requires two logical CPUs")
    def test_pending_decisions_have_separate_grace_periods_and_compatible_workers(self):
        release = self.root / "release"
        command = (
            "from pathlib import Path\nimport time\n"
            f"while not Path({str(release)!r}).exists(): time.sleep(.01)\n" + OK
        )
        decision = self.root / "decision.py"
        decision.write_text("def expand(task, outputs): return []\n")
        host = Resources(host=os.uname().nodename)
        pool = self.plan(
            "producer",
            task("here", command, expand=True, resources=host),
            task("any", command + "\n# any", expand=True),
            limit=2,
            expand=decision,
            lease_seconds=10,
        )
        owners = []
        for cpu in CPUS[:2]:
            proc = pool.start_worker("cpu", cpus=[cpu])
            self.addCleanup(lambda p=proc: p.poll() is None and p.kill())
            owners.append(proc)
        wait_until(lambda: len(pool.status()["running"]) == 2)
        for proc in owners:
            proc.send_signal(signal.SIGUSR1)
        wait_until(lambda: all(w["state"] == "draining" for w in pool.status()["workers"].values()))
        release.touch()
        for proc in owners:
            self.assertEqual(proc.wait(timeout=10), 0)
        self.assertEqual(pool.status()["statuses"], {"here": "deciding", "any": "deciding"})
        journal, wid = ghost(pool, os.getpid(), host="another-host")
        peer = sharing._Producer(pool)
        tickets = {
            e["task"]: dict(e, position=i)
            for i, e in enumerate(peer.journal.state.history)
            if e["op"] == "start"
        }

        def settle(name, now):
            ticket = tickets[name]
            with patch.object(sharing, "time") as clock:
                clock.monotonic.return_value = now
                return peer.settle(ticket, ticket["key"], False, 0)

        self.assertEqual(settle("here", 100), "wait")
        self.assertEqual(settle("here", 111), "decline")
        self.assertEqual(settle("any", 111), "wait")
        self.assertTrue(
            journal.append(
                {"op": "drain", "at": time.time_ns(), "worker": wid, "reason": "walltime"}
            )
        )
        self.assertEqual(settle("here", 112), "decline")
        self.assertEqual(settle("any", 112), "wait")
        self.assertEqual(settle("any", 123), "decline")

    def test_follower_waits_for_a_live_producer_beyond_its_lease(self):
        marker, go = self.root / "launches", self.root / "release"
        command = (
            "from pathlib import Path\nimport time\n"
            f"open({str(marker)!r},'a').write('!')\n"
            f"while not Path({str(go)!r}).exists(): time.sleep(0.02)\n" + OK
        )
        left = self.plan("left", task("producer", command), lease_seconds=1)
        right = self.plan("right", task("follower", command), lease_seconds=1)
        with ThreadPoolExecutor(2) as threads:
            first = threads.submit(left.run_local, timeout=20)
            try:
                wait_until(marker.exists)
                second = threads.submit(right.run_local, timeout=20)
                wait_until(lambda: right.status()["workers"])
                time.sleep(2.5)
                self.assertNotIn("lost", ops(left))
                self.assertEqual(right.status()["statuses"], {"follower": "ready"})
            finally:
                go.touch()
            for future in (first, second):
                self.assertEqual(future.result(timeout=20)["status"], "succeeded")
        self.assertEqual(marker.read_text(), "!")
        self.assertEqual(len(right.status()["workers"]), 1)
        self.assertTrue(right.publish(self.store)["nodes"]["follower"]["cached"])

    def test_waiting_follower_rechecks_its_producer_at_an_interval(self):
        producer = self.plan("producer", task("first"))
        journal, wid = ghost(producer, pid=os.getpid())
        event, _ = sharing.propose(journal, wid, (), sharing.Waits(0))
        self.assertTrue(journal.append(event))
        follower = self.plan("follower", task("second"))
        mine, me = ghost(follower, pid=os.getpid())
        waits = sharing.Waits(60)
        with patch.object(sharing, "_judge", wraps=sharing._judge) as judge:
            self.assertEqual(sharing.propose(mine, me, (), waits), (None, True))
            # One look before and one after recovery, which found a live owner.
            self.assertEqual(judge.call_count, 2)
            for _ in range(20):
                self.assertEqual(sharing.propose(mine, me, (), waits), (None, True))
            self.assertEqual(judge.call_count, 2)
        # The live producer was never fenced while the follower waited.
        self.assertNotIn("lost", ops(producer))

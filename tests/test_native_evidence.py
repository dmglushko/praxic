"""A worker directory is transient. Its published evidence must stand on its own."""

import errno
import shutil
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import capture, dispatch, flow_cache, handoff, lineage
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Pool, Task, prepare, spec
from praxic_evidence.pool.journal import commit
from praxic_evidence.store import METADATA, Error, Store, canonical, parse
from tests.test_native_pool import CPU, OK, inventory, task

CONTENT = Policy(reuse={"*": {"mode": "content"}})
READ_ONLY = Policy(reuse={"*": {"mode": "read_only"}})


class NativeEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def plan(self, run, *tasks, policy=CONTENT, **kw):
        return prepare(
            self.store,
            "experiment",
            run,
            tasks,
            policy=policy,
            cwd=self.root,
            directory=self.root / run,
            classes=[CPU],
            allocation_limit=1,
            **kw,
        )

    def publish(self, run, *tasks, **options):
        pool = self.plan(run, *tasks, **options)
        pool.run_local()
        return pool.publish(self.store)

    def test_replay_archived_v2_independent_of_capture_defaults(self):
        # Published with e266246 after anonymizing the worker in the queue.
        # Rebuild from its original bytes and record IDs without running the writer.
        fixture = parse((Path(__file__).parent / "fixtures/native-v2.json").read_bytes())
        for key, data in fixture["blobs"].items():
            self.assertEqual(self.store.put_blob(data.encode()), key)
        for row in fixture["records"]:
            fields = {k: v for k, v in row.items() if k not in METADATA}
            saved = self.store.add(row["kind"], row["study"], fields, parents=row["parents"])
            self.assertEqual(saved, row)
        run = fixture["records"][-1]["id"]
        original = dispatch.inspect_run(self.store, run)
        self.assertEqual(original["status"], "budget_exhausted")
        self.assertEqual(original["nodes"]["a_seed"]["status"], "succeeded")
        # A v2 retry without a launch projected a cancellation. Preserve its ID.
        self.assertEqual(original["nodes"]["lost"]["status"], "cancelled")
        with patch.dict(capture.ENVIRONMENT, {"TZ": "UTC", "PATH": "/changed"}):
            self.assertEqual(dispatch.inspect_run(self.store, run), original)

    def test_resumed_v2_queue_uses_attempt_bound_retries(self):
        job = task("paid", "import os, signal; os.kill(os.getpid(),signal.SIGKILL)")
        with patch.object(spec, "VERSION", 2):
            original = self.plan("resume", job)
        self.assertEqual(original.run_local()["status"], "unknown_outcome")
        before = original.publish(self.store)
        resumed = self.plan("resume", job)
        self.assertEqual(resumed.submission, original.submission)
        self.assertEqual(resumed.manifest["version"], 2)
        resumed.retry("paid", reason="No external submission")
        resumed.cancel(reason="Withdraw authorization")
        after = resumed.publish(self.store)
        self.assertEqual(after["status"], "unknown_outcome")
        self.assertNotEqual(after["id"], before["id"])
        for report in (before, after):
            self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

    def test_new_request_and_policy_determine_reuse(self):
        a = task("a")
        cold = self.publish("cold", a)["nodes"]["a"]
        warm = self.publish("warm", task("b"), policy=READ_ONLY)["nodes"]["b"]
        fresh = self.publish("fresh", a, policy=Policy())["nodes"]["a"]
        self.assertNotEqual(cold["request"], warm["request"])
        self.assertEqual(cold["execution"], warm["execution"])
        self.assertEqual(warm["producer"], cold["request"])
        self.assertEqual(warm["attempts"], [])
        self.assertTrue(warm["cached"])
        self.assertIsNone(warm["elapsed_ns"])
        self.assertTrue(fresh["fresh"])
        self.assertNotEqual(fresh["execution"], cold["execution"])
        self.assertIsNone(fresh["binding"])
        miss = self.publish("miss", task("a", OK + "\n# changed"), policy=READ_ONLY)
        self.assertEqual(miss["failures"], {"a": "cache_miss"})
        self.assertFalse(miss["nodes"]["a"]["attempts"])
        self.assertEqual(len(View(self.store).by_kind["execution"]), 2)

    def test_changed_parent_identity_and_explicit_byte_policy(self):
        a, b = task("a"), task("b", deps=["a"])
        changed = task("a", OK + "\n# different code, same output")
        first = self.publish("first", a, b)["nodes"]
        second = self.publish("second", changed, b)["nodes"]
        self.assertNotEqual(first["b"]["key"], second["b"]["key"])
        self.assertTrue(second["b"]["fresh"])
        policy = Policy(reuse={"*": {"mode": "content", "upstream": "bytes"}})
        third = self.publish("third", a, b, policy=policy)["nodes"]
        fourth = self.publish("fourth", changed, b, policy=policy)["nodes"]
        self.assertEqual(third["b"]["execution"], fourth["b"]["execution"])
        self.assertTrue(fourth["b"]["cached"])
        request = self.store.get(fourth["b"]["request"])
        self.assertIn(fourth["a"]["outputs"]["out"], request["parents"])

    def test_missing_observation_is_a_recorded_read_only_miss_without_a_launch(self):
        policy = Policy(record=[], reuse={"a": {"mode": "read_only", "match": ["hostname"]}})
        result = self.publish(
            "offline",
            task("a"),
            task("independent"),
            policy=policy,
            failure_mode="continue_on_error",
        )
        self.assertEqual(result["failures"], {"a": "missing_observations"})
        self.assertTrue(result["nodes"]["independent"]["fresh"])
        declined = result["nodes"]["a"]
        self.assertEqual(declined["decision"]["missing"], ["hostname"])
        self.assertEqual(declined["attempts"], [])
        self.assertEqual(dispatch.inspect_run(self.store, result["id"]), result)

    def test_same_submission_reopens_its_snapshot_without_refreshing_or_relaunching(self):
        original = self.plan("one", task("a"))
        original.run_local()
        report = original.publish(self.store)
        other = self.plan("one", task("a"))
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected relaunch")):
            other.run_local()
            self.assertEqual(other.publish(self.store), report)
        with self.assertRaisesRegex(Error, "Changed pool submission"):
            self.plan("one", task("a", OK + "\n# change"))
        self.assertFalse(other.manifest["cache"])

    def test_interrupted_preparation_can_resume_but_a_lost_journal_cannot(self):
        def stop_before_plan(path, data):
            if path.name == "plan.json":
                raise OSError("export interrupted")
            return commit(path, data)

        with (
            patch("praxic_evidence.pool.commit", side_effect=stop_before_plan),
            self.assertRaisesRegex(OSError, "export interrupted"),
        ):
            self.plan("staged", task("once"))
        with self.assertRaisesRegex(Error, "Changed pool submission"):
            self.plan("staged", task("other"))
        pool = self.plan("staged", task("once"))
        self.assertEqual(len(View(self.store).by_kind["submission"]), 1)
        self.assertEqual(pool.run_local()["status"], "succeeded")
        (pool.directory / "plan.json").unlink()
        with self.assertRaisesRegex(Error, "original journal"):
            self.plan("staged", task("once"))
        self.assertFalse((pool.directory / "plan.json").exists())

    def test_interrupted_staging_before_submission_preserves_the_original_candidates(self):
        self.publish("original", task("a"))
        with (
            patch("praxic_evidence.pool.Spool.put_stream", side_effect=OSError("disk full")),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            self.plan("copy", task("b"))
        self.assertEqual(len(View(self.store).by_kind["submission"]), 1)
        pool = self.plan("copy", task("b"))
        self.assertEqual(pool.run_local()["status"], "succeeded")
        self.assertTrue(pool.publish(self.store)["nodes"]["b"]["cached"])

    def test_dynamic_snapshot_excludes_unrelated_outputs_and_their_damage(self):
        producer = self.publish("large", task("old", "open('out','wb').write(b'x'*1048576)"))
        sha = self.store.get(producer["nodes"]["old"]["outputs"]["out"])["blob"]
        decision = self.root / "expand.py"
        decision.write_text("def expand(task, outputs): return []\n")
        first = self.plan("dynamic", task("new", expand=True), expand=decision)
        self.assertFalse((first.directory / "blobs" / sha).exists())
        (self.store.path / "blobs" / sha).unlink()
        second = self.plan("unrelated", task("next", expand=True), expand=decision)
        self.assertFalse(second.manifest["cache"])
        self.assertEqual(second.run_local()["status"], "succeeded")
        self.assertEqual(second.publish(self.store)["status"], "succeeded")

    def test_cache_selection_and_unused_bytes_do_not_affect_publication(self):
        old = task("old", "open('out','w').write('copy-' + open('data').read())")
        data = self.root / "data"
        data.write_text("old-data")
        old.step["files"] = ["data"]
        published = self.publish("original", old)["nodes"]["old"]
        key = published["key"]
        blob = self.store.get(published["outputs"]["out"])["blob"]
        excluded = self.plan("excluded", old, cache_slots=[])
        self.assertFalse(excluded.manifest["cache"])
        self.assertFalse((excluded.directory / "blobs" / blob).exists())
        # A different input prevents a hit on the same argv.
        changed = task("new", old.step["argv"][-1])
        changed.step["files"] = ["data"]
        data.write_text("new-data")
        pool = self.plan("unchosen", changed, cache_slots=[key])
        self.assertEqual(list(pool.manifest["cache"]), [key])
        (pool.directory / "blobs" / blob).unlink()
        self.assertEqual(pool.run_local()["status"], "succeeded")
        self.assertEqual(pool.collect()["status"], "succeeded")
        result = pool.publish(self.store)
        self.assertTrue(result["nodes"]["new"]["fresh"])
        (self.store.path / "blobs" / blob).unlink()
        self.assertEqual(dispatch.inspect_run(self.store, result["id"]), result)

    def test_publication_and_replay_verify_a_large_blob_once_per_operation(self):
        command = "open('out','wb').write(b'x' * (2**20 + 1))"
        pool = self.plan("data", task("a", command), task("b", command))
        self.assertEqual(pool.run_local()["status"], "succeeded")
        sha = pool.collect()["tasks"]["a"]["outputs"]["out"]
        with patch.object(pool, "transfer_blob", wraps=pool.transfer_blob) as transfer:
            report = pool.publish(self.store)
        self.assertEqual(sum(call.args[0] == sha for call in transfer.call_args_list), 1)
        with patch.object(self.store, "blob_size", wraps=self.store.blob_size) as size:
            self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
        self.assertEqual(sum(call.args[0] == sha for call in size.call_args_list), 1)
        (self.store.path / "blobs" / sha).unlink()
        with self.assertRaises(Error):
            dispatch.inspect_run(self.store, report["id"])

    def test_overlapping_submissions_share_within_each_and_do_not_replace_the_head(self):
        # Both exported their policy and empty cache before either returned.
        left, right = [self.plan(name, task("one"), task("two")) for name in ("left", "right")]
        for pool in (left, right):
            pool.run_local()
        a, b = [pool.publish(self.store) for pool in (left, right)]
        for report in (a, b):
            self.assertEqual(len({n["execution"] for n in report["nodes"].values()}), 1)
            self.assertEqual(sum(n["fresh"] for n in report["nodes"].values()), 1)
            self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
        self.assertEqual(right.publish(self.store), b)
        self.assertNotEqual(a["nodes"]["one"]["execution"], b["nodes"]["one"]["execution"])
        warm = self.publish("warm", task("one"))
        self.assertEqual(warm["nodes"]["one"]["execution"], a["nodes"]["one"]["execution"])
        self.assertEqual(len(flow_cache.content_heads(View(self.store), "experiment")), 1)

    def test_partial_archive_tracks_captures_from_unpublished_steps(self):
        branch = self.root / "expand.py"
        branch.write_text("def expand(task, outputs): raise RuntimeError('invalid branch')")
        shared = self.root / "shared"
        failed = task("broken", 'print("diagnostic"); open("out","w").write("hidden")', expand=True)
        owner = self.plan(
            "owner",
            failed,
            task("seed"),
            expand=branch,
            sharing=shared,
            failure_mode="continue_on_error",
        )
        follower = self.plan("follower", task("seed"), sharing=shared)
        self.assertEqual(owner.run_local()["status"], "failed")
        self.assertEqual(follower.run_local()["status"], "succeeded")
        # Automatically imported producer snapshots have the same archive contract.
        follower.publish(self.store)
        view = View(self.store)
        (run,) = view.related("manager_run", owner.submission)
        self.assertEqual(run["status"], "partial")
        self.assertEqual(list(run["nodes"]), ["seed"])
        attempt = owner._read().nodes["broken"]["attempts"][0]
        execution = attempt["result"]["execution"]
        output = execution["outputs"]["out"]
        diagnostic = execution["stdout_blob"]
        refs = {r["digest"] for r in lineage.references(view, [run["id"]])}
        self.assertLessEqual({output, diagnostic}, refs)
        snapshot = owner.publish(self.store, partial=True)
        self.assertEqual(snapshot["id"], run["id"])
        target = self.root / "intact"
        handoff.rebuild(self.store, target, snapshot=view.snapshot)
        self.assertEqual(dispatch.inspect_run(Store(target), run["id"]), snapshot)
        for key in (output, diagnostic):
            with self.subTest(key=key):
                (self.store.path / "blobs" / key).unlink()
                with self.assertRaisesRegex(Error, "Missing archived file"):
                    handoff.rebuild(self.store, self.root / "missing", snapshot=view.snapshot)
                self.store.put_blob(owner.blob(key))

    def test_follower_rechecks_the_producer_after_taking_the_study_lock(self):
        shared = self.root / "shared"
        owner = self.plan("owner", task("a"), sharing=shared)
        follower = self.plan("follower", task("a"), sharing=shared)
        owner.run_local()
        follower.run_local()
        lock = self.store.lock

        @contextmanager
        def finish_owner_first(key):
            # The full receipt appears after the follower staged its inputs.
            owner.publish(Store(self.root))
            with lock(key):
                yield

        with patch.object(self.store, "lock", finish_owner_first):
            report = follower.publish(self.store)
        self.assertTrue(report["nodes"]["a"]["cached"])
        (producer,) = View(self.store).related("manager_run", owner.submission)
        self.assertEqual(producer["status"], "succeeded")
        self.assertEqual(report, dispatch.inspect_run(self.store, report["id"]))

    def test_retry_without_launch_cannot_relabel_an_old_execution(self):
        for outcome in ("miss", "probe_error", "budget_skip", "cancel"):
            with self.subTest(outcome=outcome):
                library = self.root / f"{outcome}.so"
                library.write_bytes(b"first")
                opts = {
                    "policy": Policy(
                        record=["libraries"],
                        reuse={"*": {"mode": "content", "match": ["libraries.lib"]}},
                    ),
                    "sharing": self.root / f"shared-{outcome}",
                }
                command = (
                    'import os, signal; os.write(1, b"old"); os.kill(os.getpid(),signal.SIGKILL)'
                )
                job = task("a", command, probes={"libraries": {"lib": str(library)}})
                budget = 3 if outcome == "budget_skip" else None
                pool = self.plan(outcome, job, max_storage_bytes=budget, **opts)
                self.assertEqual(pool.run_local()["status"], "unknown_outcome")
                if outcome == "probe_error":
                    library.unlink()
                else:
                    library.write_bytes(b"second")
                if outcome == "miss":
                    # The other queue owns the changed computation, but cannot
                    # confirm what happened. A retry must decline that ticket.
                    other = self.plan("other", job, **opts)
                    self.assertEqual(other.run_local()["status"], "unknown_outcome")
                pool.retry("a", reason="No external effects from the original command")
                if outcome == "cancel":
                    pool.cancel(reason="Withdraw retry before scheduling")
                else:
                    pool.run_local()
                self.assertIn(outcome, [e["op"] for e in pool._read().history])
                report = pool.publish(self.store)
                row = report["nodes"]["a"]
                self.assertEqual(row["status"], "unknown_outcome")
                self.assertEqual(report["status"], "unknown_outcome")
                (attempt,) = row["attempts"]
                previous = self.store.get(attempt["execution"])
                self.assertEqual(previous["status"], "failed")
                self.assertIsNone(row["execution"])
                self.assertIsNone(row["result"])
                if outcome in ("probe_error", "cancel"):
                    self.assertIsNone(row["request"])
                    self.assertIsNone(row["decision"])
                else:
                    self.assertNotEqual(row["request"], previous["request"])
                    current = self.store.get(row["request"])
                    self.assertEqual(
                        current["observed"]["libraries"], row["allocation"]["libraries"]
                    )
                    self.assertEqual(row["key"], flow_cache.key(current))
                self.assertEqual(report, dispatch.inspect_run(self.store, report["id"]))

                if outcome == "probe_error":
                    library.write_bytes(b"restored")
                    pool.retry("a", reason="Probe repaired, no external effects")
                    self.assertEqual(pool.status()["statuses"]["a"], "ready")
                    self.assertEqual(pool.run_local()["status"], "unknown_outcome")
                    updated = pool.publish(self.store)
                    self.assertEqual(len(updated["nodes"]["a"]["attempts"]), 2)
                    self.assertEqual(report, dispatch.inspect_run(self.store, report["id"]))

    def test_disk_full_during_binding_rolls_back_the_batch(self):
        pool = self.plan("once", task("a"), task("b", deps=["a"]))
        pool.run_local()
        before = inventory(pool.directory)
        with (
            patch.object(flow_cache, "bind_pool", side_effect=OSError(errno.ENOSPC, "disk full")),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            pool.publish(self.store)
        self.assertEqual(View(self.store).inventory, [pool.submission])
        self.assertEqual(inventory(pool.directory), before)
        with (
            patch("subprocess.Popen", side_effect=AssertionError("unexpected relaunch")),
            ThreadPoolExecutor(2) as threads,
        ):
            reports = list(threads.map(lambda _: pool.publish(Store(self.root)), range(2)))
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(len(View(self.store).by_kind["execution"]), 2)

    def test_corrupt_blob_is_never_reused_or_imported(self):
        pool = self.plan("original", task("a"))
        pool.run_local()
        sha = pool.collect()["tasks"]["a"]["outputs"]["out"]
        blob = pool.directory / "blobs" / sha
        original = blob.read_bytes()
        blob.chmod(0o600)
        blob.write_bytes(b"counterfeit")
        with self.assertRaises(Error) as damaged:
            pool.collect()
        self.assertEqual(damaged.exception.code, "corrupt")
        with self.assertRaises(Error):
            pool.publish(self.store)
        blob.write_bytes(original)
        report = pool.publish(self.store)
        (self.store.path / "blobs" / sha).unlink()
        with self.assertRaises(Error):
            self.plan("warm", task("a"))
        with self.assertRaises(Error):
            dispatch.inspect_run(self.store, report["id"])

    def test_frozen_sources_lineage_and_policy_observations(self):
        data = self.root / "work.py"
        data.write_text(OK)
        branch = self.root / "choose.py"
        branch.write_text("def expand(task, outputs): return []\n")
        (self.root / "extra").write_text("reserved for a later branch")
        frozen = Task(
            "a",
            {
                "name": "a",
                "argv": [sys.executable, "work.py"],
                "code": ["work.py"],
                "outputs": ["out"],
            },
            expand=True,
        )
        pool = self.plan(
            "original",
            frozen,
            policy=Policy(record=["architecture"]),
            expand=branch,
            sources=["extra"],
        )
        data.unlink()
        branch.unlink()
        pool.run_local()
        report = pool.publish(self.store)
        observed = report["nodes"]["a"]["facts"]
        self.assertEqual(set(observed), {"architecture"})
        digests = {r["digest"] for r in lineage.references(View(self.store), [pool.submission])}
        self.assertTrue(set(pool.manifest["files"].values()) <= digests)
        self.assertIn(pool.manifest["expand"], digests)
        (self.store.path / "blobs" / pool.manifest["expand"]).unlink()
        with self.assertRaises(Error):
            dispatch.inspect_run(self.store, report["id"])

    def test_executable_rechecked_on_compute_node(self):
        path = self.root / "program"
        shutil.copyfile("/bin/true", path)
        path.chmod(0o700)
        pool = self.plan("trial", Task("a", {"name": "a", "argv": [str(path)]}))
        shutil.copyfile("/bin/false", path)
        self.assertEqual(pool.run_local()["status"], "failed")
        report = pool.publish(self.store)
        a = report["nodes"]["a"]
        self.assertFalse(a["fresh"])
        self.assertIsNone(a["elapsed_ns"])
        self.assertIn("executable_changed", self.store.get(a["execution"])["error"])

    def test_decision_failure_cannot_create_a_reusable_producer(self):
        branch = self.root / "expand.py"
        branch.write_text("def expand(task, outputs): raise RuntimeError('invalid branch')\n")
        saved = self.publish(
            "broken",
            task("a", expand=True),
            task("b"),
            expand=branch,
            failure_mode="continue_on_error",
        )
        self.assertEqual(saved["statuses"], {"a": "failed", "b": "blocked"})
        self.assertEqual(saved["nodes"]["a"]["outputs"], {})
        self.assertFalse(saved["nodes"]["a"]["fresh"])
        self.assertEqual(View(self.store).by_kind["cache_binding"], [])
        self.assertTrue(self.publish("again", task("a"))["nodes"]["a"]["fresh"])

    def test_mutated_plan_and_journal_gap_are_rejected(self):
        pool = self.plan("trial", task("a"))
        plan = pool.directory / "plan.json"
        saved = plan.read_bytes()
        body = parse(saved)
        body["plan"]["allocation_limit"] += 1
        plan.write_bytes(canonical(body))
        with self.assertRaisesRegex(Error, "Changed pool plan"):
            Pool(pool.directory)
        plan.write_bytes(saved)
        pool.run_local()
        events = sorted((pool.directory / "events").iterdir())
        events[1].unlink()
        with self.assertRaisesRegex(Error, "Gap"):
            pool.status()

    def test_offline_verifier_checks_timing_placement_inventory_and_job_counts(self):
        report = self.publish("original", task("a"), task("b", deps=["a"]))
        run = self.store.get(report["id"])
        self.assertEqual(run["version"], 3)
        self.assertEqual(report["version"], str(run["version"]))
        original = self.store.blob(run["native"])
        shutil.rmtree(self.root / "original")
        for defect in (
            "duration",
            "interval",
            "affinity",
            "slots",
            "duplicate",
            "key",
            "jobs",
            "node",
            "oom",
            "counters",
        ):
            with self.subTest(defect):
                receipt = parse(original)
                events = receipt["events"]
                starts = [e for e in events if e["op"] == "start"]
                finish = next(e for e in events if e["op"] == "finish")
                result = finish["result"]
                fields = {k: v for k, v in run.items() if k not in METADATA}
                if defect == "duration":
                    result["execution"]["elapsed_ns"] = 10000 * 10**9
                    result["end"] += 10000 * 10**9
                elif defect == "interval":
                    starts[1]["mono"] = starts[0]["mono"]
                elif defect == "affinity":
                    result["affinity"] = [99999]
                elif defect == "slots":
                    events[0]["info"]["cpus"] = [99999]
                elif defect == "duplicate":
                    events.insert(events.index(finish), finish)
                elif defect == "key":
                    starts[0]["key"] = "0" * 64
                elif defect == "jobs":
                    receipt["slurm"]["failed"] = ["invented"]
                elif defect == "node":
                    fields["nodes"] = {"b": run["nodes"]["a"]}
                elif defect == "oom":
                    result["oom"] = True
                elif defect == "counters":
                    result["oom_kills"] = [5, 4]
                fields["native"] = self.store.put_blob(canonical(receipt))
                fake = self.store.add("manager_run", run["study"], fields, parents=run["parents"])
                with self.assertRaises(Error) as caught:
                    dispatch.inspect_run(self.store, fake["id"])
                self.assertEqual(caught.exception.code, "corrupt")
        self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)

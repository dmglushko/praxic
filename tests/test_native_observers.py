"""Use real worker-side probes and inspect their receipts without the original host."""

import os
import platform
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch, handoff, lineage, worker
from praxic_evidence.graph import View
from praxic_evidence.instruments import hwloc, spack
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Task, WorkerClass, observers, planning, prepare, ranks, sharing
from praxic_evidence.store import Error, Store, canonical, digest, parse

ROOT = Path(__file__).resolve().parents[1]
CPUS = sorted(os.sched_getaffinity(0))
STEP = {"name": "solve", "argv": ["/usr/bin/true"]}


class NativeObservers(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()
        self.library = self.root / "library"
        self.probes = {"libraries": {"libtest.so.2": str(self.library)}}

    def plan(self, run, *tasks, record=("libraries",), match=(), cores=1, **options):
        return prepare(
            self.store,
            "observations",
            run,
            tasks,
            cwd=self.root,
            directory=self.root / run,
            classes=[WorkerClass("cpu", cores, 512)],
            allocation_limit=1,
            policy=Policy(
                record=list(record),
                reuse={"solve": {"mode": "content", "match": list(match)}},
            ),
            **options,
        )

    def reject_claim(self, pool, damage):
        state = pool.journal().state
        events = parse(canonical(pool._read().history))
        for event in events:
            if event["op"] == "start":
                damage(event["observation"])
                with self.assertRaises(Error):
                    state.apply(event)
                return
            state.apply(event)
        self.fail("No execution claim found")

    def joined(self, pool, wid):
        """Drive the worker loop one proposal at a time to count actual observations."""
        journal = pool.journal()
        identity = worker._identity(os.getpid())
        cpus = CPUS[: journal.state.classes["cpu"].cores]
        info = {
            "host": platform.node(),
            "pid": os.getpid(),
            "class": "cpu",
            "slurm": None,
            "cpus": cpus,
            "numa": [[0, cpus]],
            "devices": [],
            "memory": 512,
            "boot_id": identity["boot_id"],
            "start_ticks": identity["start_ticks"],
            "facts": {},
            "start_mono": time.monotonic_ns(),
            "duration_ns": 60 * 10**9,
        }
        journal.append({"op": "join", "worker": wid, "at": time.time_ns(), "info": info})
        return journal

    def finish_failed(self, journal, claim):
        journal.append(
            {
                "op": "finish",
                "worker": claim["worker"],
                "at": time.time_ns(),
                "task": claim["task"],
                "token": claim["token"],
                "outcome": "error",
                "result": {"error": "failed", "end": time.monotonic_ns()},
            }
        )

    def test_validate_task_probe_contract_before_work(self):
        for declaration in (
            {"other": True},
            {"libraries": {"libtest.so": "./libtest.so"}},
            {"spack": ["/lock"]},
            {"spack": ["/lock", "relative"]},
        ):
            with self.subTest(declaration=declaration), self.assertRaises(Error):
                self.plan("bad", Task("a", STEP, probes=declaration))

    def test_worker_library_bytes_control_reuse_and_publish_offline(self):
        def run(name, data, match):
            pool = self.plan(name, Task("a", STEP, probes=self.probes), match=match)
            self.library.write_bytes(data)
            self.assertEqual(pool.run_local()["status"], "succeeded")
            self.library.unlink()
            with patch("praxic_evidence.policy.fingerprint", side_effect=AssertionError):
                report = pool.publish(self.store)
                self.assertEqual(dispatch.inspect_run(self.store, report["id"]), report)
            if report["nodes"]["a"]["fresh"]:
                self.reject_claim(pool, lambda o: o["facts"]["libraries"].clear())
            return report["nodes"]["a"]

        match = ["libraries.libtest.so.2"]
        first = run("first", b"alpha", match)
        same = run("same", b"alpha", match)
        changed = run("changed", b"beta", match)
        self.assertEqual(first["facts"]["libraries"], {"libtest.so.2": digest(b"alpha")})
        self.assertEqual(same["execution"], first["execution"])
        self.assertTrue(same["cached"])
        self.assertTrue(changed["fresh"])
        self.assertNotEqual(first["key"], changed["key"])
        old = run("recorded", b"old", [])
        reused = run("different", b"new", [])
        self.assertEqual(reused["facts"], old["facts"])
        self.assertEqual(reused["allocation"]["libraries"]["libtest.so.2"], digest(b"new"))
        self.assertTrue(reused["cached"])

    def test_failure_is_recorded_before_cache_lookup_and_does_not_stop_independent_work(self):
        self.library.write_bytes(b"ok")
        task = Task("a", STEP, probes=self.probes)
        cold = self.plan("cold", task)
        cold.run_local()
        cold.publish(self.store)
        self.library.unlink()
        pool = self.plan(
            "bad",
            task,
            Task("b", {"name": "other", "argv": ["/usr/bin/true"]}),
            failure_mode="continue_on_error",
        )
        self.assertEqual(pool.run_local()["status"], "failed")
        result = pool.publish(self.store)
        self.assertIn("probe_error", result["failures"]["a"])
        self.assertEqual(result["nodes"]["a"]["attempts"], [])
        self.assertFalse(result["nodes"]["a"]["cached"])
        self.assertTrue(result["nodes"]["b"]["fresh"])

    def test_dynamic_tasks_reprobe_the_same_library_on_a_single_worker(self):
        self.library.write_bytes(b"first")
        decision = self.root / "expand.py"
        decision.write_text(
            "from pathlib import Path\n"
            "from praxic_evidence.pool import Task\n"
            "def expand(task, outputs):\n"
            "    Path(task.probes['libraries']['libtest.so.2']).write_bytes(b'second')\n"
            "    return [Task('next', task.step, probes=task.probes)]\n"
        )
        pool = self.plan(
            "dynamic",
            Task("seed", STEP, expand=True, probes=self.probes),
            match=["libraries"],
            expand=decision,
        )
        self.assertEqual(pool.run_local()["status"], "succeeded")
        nodes = pool.publish(self.store)["nodes"]
        self.assertEqual(nodes["seed"]["facts"]["libraries"]["libtest.so.2"], digest(b"first"))
        self.assertEqual(nodes["next"]["facts"]["libraries"]["libtest.so.2"], digest(b"second"))
        self.assertTrue(nodes["next"]["fresh"])

    @unittest.skipUnless(len(CPUS) >= 2, "requires two logical CPUs")
    def test_inflight_alias_probed_once_until_the_producer_finishes(self):
        self.library.write_bytes(b"same")
        pool = self.plan(
            "local",
            Task("a", STEP, probes=self.probes),
            Task("b", STEP, probes=self.probes),
            match=["libraries"],
            cores=2,
            failure_mode="continue_on_error",
        )
        wid = "1" * 32
        log = self.joined(pool, wid)
        producer = planning.proposal(log.state, wid)
        log.append(producer)
        with patch.object(observers, "collect", wraps=observers.collect) as probe:
            from praxic_evidence.pool.journal import Lease

            lease = Lease(pool, wid)
            length = log.length
            for generation in range(5):
                self.assertIsNone(planning.proposal(log.state, wid))
                self.assertTrue(lease.advance(generation))
            log.refresh(check=True)
            self.assertEqual(log.length, length)
            self.assertEqual(len(list(lease.directory.iterdir())), 1)
            self.assertEqual(probe.call_count, 1)
            self.library.write_bytes(b"changed")
            self.finish_failed(log, producer)
            alias = planning.proposal(log.state, wid)
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(alias["op"], "start")
            self.assertNotEqual(producer["key"], alias["key"])

    def test_cross_pool_alias_still_polls_and_rechecks_when_the_ticket_resolves(self):
        self.library.write_bytes(b"same")
        a, b = "1" * 32, "2" * 32
        left, right = [
            self.joined(
                self.plan(
                    run,
                    Task("task", STEP, probes=self.probes),
                    match=["libraries"],
                    sharing=self.root / "shared",
                ),
                wid,
            )
            for run, wid in (("left", a), ("right", b))
        ]
        claim, _ = sharing.propose(left, a, (), sharing.Waits(0))
        left.append(claim)
        waits = sharing.Waits(0)
        with patch.object(observers, "collect", wraps=observers.collect) as probe:
            for _ in range(5):
                self.assertEqual(sharing.propose(right, b, (), waits), (None, True))
            self.assertEqual(probe.call_count, 1)
            self.library.write_bytes(b"changed")
            self.finish_failed(left, claim)
            fence, _ = sharing.propose(right, b, (), waits)
            self.assertEqual(fence["op"], "fence")
            right.append(fence)
            self.assertEqual(probe.call_count, 2)
            next_claim, _ = sharing.propose(right, b, (), waits)
            self.assertEqual(next_claim["op"], "start")
            self.assertNotEqual(claim["key"], next_claim["key"])

    @unittest.skipUnless(len(CPUS) >= 2, "requires two logical CPUs")
    def test_probe_matches_coalesce_and_distinct_fingerprints_can_run(self):
        self.library.write_bytes(b"same")
        other = self.root / "other"
        other.write_bytes(b"other")
        different = {"libraries": {"libtest.so.2": str(other)}}
        step = {"name": "solve", "argv": [sys.executable, "-c", "import time;time.sleep(.2)"]}
        pool = self.plan(
            "concurrent",
            Task("a", step, probes=self.probes),
            Task("b", step, probes=self.probes),
            Task("c", step, probes=different),
            match=["libraries"],
            cores=2,
        )
        self.assertEqual(pool.run_local()["status"], "succeeded")
        nodes = pool.publish(self.store)["nodes"]
        self.assertEqual(nodes["a"]["execution"], nodes["b"]["execution"])
        self.assertNotEqual(nodes["a"]["execution"], nodes["c"]["execution"])
        self.assertEqual(sum(row["fresh"] for row in nodes.values()), 2)

    @unittest.skipUnless(Path("/usr/bin/ld.so").exists(), "requires glibc")
    def test_remote_spack_lock_is_available_for_offline_replay(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        lock = ROOT / "examples/instruments/spack/glibc.lock"
        binary = Path(STEP["argv"][0])
        manifest = self.root / "rank.json"
        manifest.write_bytes(canonical(spack.make_manifest(lock, binary)))
        task = Task("a", STEP, probes={"spack": [str(manifest), str(binary)]})
        pool = self.plan("rank", task, record=["spack"])
        folder = pool.directory / "steps" / ("0" * 32)
        folder.mkdir(parents=True)
        observed = ranks._observe({"names": ["spack"], "probes": task.probes}, folder)
        manifest.unlink()
        row = {"rank": 1, "affinity": CPUS[:1], "observed": observed}
        self.assertNotIn("spack_lock", observed["spack"])
        ranks.check_observed(row, ["spack"], task, {}, pool)
        observed["spack"]["packages"] = {}
        with self.assertRaises(Error):
            ranks.check_observed(row, ["spack"], task, {}, pool)

    @unittest.skipUnless(Path("/usr/bin/ld.so").exists(), "requires glibc")
    def test_spack_manifest_checked_on_worker_and_reconstructed_from_archive(self):
        overrides = {k: "" for k in os.environ if k.startswith("LD_") or k == "GLIBC_TUNABLES"}
        self.enterContext(patch.dict(os.environ, overrides))
        lock = ROOT / "examples/instruments/spack/glibc.lock"
        binary = Path(STEP["argv"][0])
        manifest = self.root / "manifest.json"
        task = Task("a", STEP, probes={"spack": [str(manifest), str(binary)]})
        pool = self.plan(
            "spack",
            task,
            Task("b", STEP, probes=task.probes),
            record=["spack"],
            match=["spack.spec_digest"],
        )
        data = spack.make_manifest(lock, binary)
        manifest.write_bytes(canonical(data))
        expected = spack.collect(manifest, binary)
        self.assertEqual(pool.run_local()["status"], "succeeded")
        self.reject_claim(pool, lambda o: o.update(spack_lock="0" * 64))
        sha = expected["lock_digest"]
        refs = [e["observation"]["spack_lock"] for e in pool._read().history if "observation" in e]
        self.assertEqual(refs, [sha, sha])
        self.assertEqual(pool.blob(sha), canonical(data["spack_lock"]))
        manifest.unlink()
        with patch("subprocess.run", side_effect=AssertionError("unexpected loader")):
            saved = pool.directory / "blobs" / sha
            saved.write_bytes(b"damaged")
            with self.assertRaises(Error):
                pool.publish(self.store)
            saved.write_bytes(canonical(data["spack_lock"]))
            result = pool.publish(self.store)
            self.assertEqual(result["nodes"]["a"]["facts"]["spack"], expected)
            row = self.store.get(result["id"])
            self.assertEqual(row["spack_locks"], [sha])
            self.assertNotIn(b'"concrete_specs"', self.store.blob(row["native"]))
            shutil.rmtree(pool.directory)
            self.assertEqual(dispatch.inspect_run(self.store, result["id"]), result)
            view = View(self.store)
            links = list(lineage.references(view, [result["id"]]))
            self.assertEqual([r["digest"] for r in links if r["role"] == "spack_lock"], [sha])
            copy = self.root / "export"
            handoff.rebuild(self.store, copy, snapshot=view.snapshot)
            self.assertEqual(dispatch.inspect_run(Store(copy), result["id"]), result)
            (self.store.path / "blobs" / sha).unlink()
            with self.assertRaises(Error):
                dispatch.inspect_run(self.store, result["id"])
            with self.assertRaisesRegex(Error, "Missing archived file"):
                handoff.rebuild(self.store, self.root / "missing", snapshot=view.snapshot)
            self.store.put_blob(canonical(data["spack_lock"]))
        data["observed"]["libraries"]["libc.so.6"]["sha256"] = "0" * 64
        data.pop("spec_digest")
        data["spec_digest"] = digest(canonical(data))
        manifest.write_bytes(canonical(data))
        bad = self.plan("stale", task, record=["spack"], match=["spack.spec_digest"])
        bad.run_local()
        result = bad.publish(self.store)
        self.assertIn("Library resolution changed", result["failures"]["a"])
        self.assertEqual(result["nodes"]["a"]["attempts"], [])

    @unittest.skipUnless(len(CPUS) >= 2, "requires two logical CPUs")
    def test_hwloc_uses_command_mask_and_never_probes_during_replay(self):
        try:
            hwloc.collect()
        except Error as exc:
            if exc.code != "hwloc_unavailable":
                raise
            self.skipTest(str(exc))
        pool = self.plan(
            "topology",
            Task("a", STEP),
            cores=2,
            record=["affinity", "hwloc"],
            match=["hwloc.topology_digest"],
        )
        self.assertEqual(pool.run_local()["status"], "succeeded")
        self.reject_claim(pool, lambda o: o["facts"]["hwloc"].update(affinity=CPUS[:2]))
        self.reject_claim(pool, lambda o: o["facts"]["hwloc"].update(topology_digest=""))
        with patch.object(hwloc, "collect", side_effect=AssertionError("unexpected probe")):
            node = pool.publish(self.store)["nodes"]["a"]
            facts = node["facts"]
            topology = facts["hwloc"]
            self.assertEqual(topology["affinity"], node["allocation"]["affinity"])
            self.assertEqual(topology["affinity"], facts["affinity"])
            self.assertEqual(len(facts["affinity"]), 1)
            self.assertEqual(topology["topology_digest"], digest(canonical(topology["topology"])))

"""Use real worker-side probes and inspect their receipts without the original host."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import dispatch
from praxic_evidence.instruments import hwloc, spack
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Task, WorkerClass, prepare
from praxic_evidence.pool.state import State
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
        state = State(pool.manifest)
        events = parse(canonical(pool._read().history))
        for event in events:
            if event["op"] == "start":
                damage(event["observation"])
                with self.assertRaises(Error):
                    state.apply(event)
                return
            state.apply(event)
        self.fail("No execution claim found")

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
    def test_spack_manifest_checked_on_worker_and_reconstructed_from_archive(self):
        overrides = {k: "" for k in os.environ if k.startswith("LD_") or k == "GLIBC_TUNABLES"}
        self.enterContext(patch.dict(os.environ, overrides))
        lock = ROOT / "examples/instruments/spack/glibc.lock"
        binary = Path(STEP["argv"][0])
        manifest = self.root / "manifest.json"
        task = Task("a", STEP, probes={"spack": [str(manifest), str(binary)]})
        pool = self.plan("spack", task, record=["spack"], match=["spack.spec_digest"])
        data = spack.make_manifest(lock, binary)
        manifest.write_bytes(canonical(data))
        expected = spack.collect(manifest, binary)
        self.assertEqual(pool.run_local()["status"], "succeeded")
        self.reject_claim(pool, lambda o: o["spack_lock"]["roots"].clear())
        manifest.unlink()
        with patch("subprocess.run", side_effect=AssertionError("unexpected loader")):
            result = pool.publish(self.store)
            self.assertEqual(result["nodes"]["a"]["facts"]["spack"], expected)
            shutil.rmtree(pool.directory)
            self.assertEqual(dispatch.inspect_run(self.store, result["id"]), result)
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

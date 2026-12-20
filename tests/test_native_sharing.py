"""Cross-pool followers can publish first and verify without either queue."""

import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from praxic_evidence import dispatch
from praxic_evidence.graph import View
from praxic_evidence.pool import prepare
from praxic_evidence.store import Error, Store
from tests.test_native_evidence import CONTENT
from tests.test_native_pool import CPU, OK, task, wait_until


class Sharing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def plan(self, run, *tasks, **options):
        return prepare(
            self.store,
            "experiment",
            run,
            tasks,
            cwd=self.root,
            directory=self.root / run,
            classes=[CPU],
            allocation_limit=1,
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

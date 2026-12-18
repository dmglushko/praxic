"""Run independent graph siblings together with real workers and recover them safely.

The sibling payloads meet at a file rendezvous, so a serial runner times out
instead of passing. Every payload launch is logged, which shows that reuse,
duplicates, retries and recovery never repeat a producer.
"""

import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from praxic_evidence.capture import read_artifact
from praxic_evidence.dispatch import Stage, inspect_run, prepare
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.store import Error, Store

ROOT = Path(__file__).resolve().parents[1]
WAIT_SECONDS = 15  # matches the payload deadline
# Long enough for both siblings to launch on a slow machine, well inside the payload deadline.
TIMEOUT_SECONDS = 4
# Abandoned managers must exit promptly, long before a held payload gives up.
EXIT_SECONDS = 5

SIBLING = """import os, sys, time
from pathlib import Path
sync, name, peer = Path(SYNC), sys.argv[1], sys.argv[2]
with (sync / "launches").open("a") as log:
    print(name, os.getppid(), os.getpid(), file=log, flush=True)
(sync / f"{name}.started").touch()
deadline = time.monotonic() + 15
def wait(path):
    while not path.exists():
        if time.monotonic() >= deadline:
            sys.exit(f"{name} timed out waiting for {path.name}")
        time.sleep(0.01)
wait(sync / f"{peer}.started")
if (sync / "hold").exists():
    wait(sync / "release")
if (sync / f"fail_{name}").exists():
    wait(sync / f"{peer}.done")
    sys.exit(17)
Path("out").write_text(name)
(sync / f"{name}.done").touch()
"""

JOIN = """import os, sys
from pathlib import Path
with (Path(SYNC) / "launches").open("a") as log:
    print("join", os.getppid(), os.getpid(), file=log, flush=True)
Path("joined").write_text(Path("a").read_text() + Path("b").read_text())
"""

COORDINATOR = """import json, sys
from praxic_evidence.dispatch import Stage, prepare
from praxic_evidence.policy import Policy
from praxic_evidence.store import Store
root, run_id, spec = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
stages = [Stage(**s) for s in spec["stages"]]
submission = prepare(
    Store(root), "test", run_id, stages, cwd=root, policy=Policy(**spec["policy"]), jobs=2
)
print(json.dumps(submission.run(timeout=60)))
"""


def ancestry(root, payloads):
    """Follow only the two test payloads back to their submitting process."""
    parents = {}
    for pid in payloads:
        while pid != root and pid not in parents:
            if pid <= 1:
                raise AssertionError("A sibling no longer belongs to the test coordinator")
            stat = Path(f"/proc/{pid}/stat").read_bytes()
            parents[pid] = int(stat.rpartition(b")")[2].split()[1])
            pid = parents[pid]
    return parents


def kill(handle):
    """Signal through a pidfd, which never reaches a later process that reused the PID."""
    with contextlib.suppress(ProcessLookupError):
        signal.pidfd_send_signal(handle, signal.SIGKILL)


class ParallelDispatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="parallel ")))
        self.store = Store(self.root)
        self.store.init()
        self.sync = self.root / "sync"
        self.sync.mkdir()
        # Cacheable argv may name only staged paths, so the code carries the rendezvous.
        header = f"SYNC = {str(self.sync)!r}\n"
        (self.root / "sibling.py").write_text(header + SIBLING)
        (self.root / "join.py").write_text(header + JOIN)

        def sibling(name, peer):
            argv = [sys.executable, "-B", "sibling.py", name, peer]
            return Stage(
                name, {"name": name, "argv": argv, "code": ["sibling.py"], "outputs": ["out"]}
            )

        join = {
            "name": "join",
            "argv": [sys.executable, "-B", "join.py"],
            "code": ["join.py"],
            "inputs": {
                "a": {"step": "left", "output": "out"},
                "b": {"step": "right", "output": "out"},
            },
            "outputs": ["joined"],
        }
        self.stages = [sibling("left", "right"), sibling("right", "left"), Stage("join", join)]
        self.policy = Policy(reuse={"*": {"mode": "content"}})

    def submission(self, run_id):
        return prepare(
            self.store, "test", run_id, self.stages, cwd=self.root, policy=self.policy, jobs=2
        )

    def run_graph(self, run_id):
        return self.submission(run_id).run(timeout=60)

    def coordinator(self, run_id, log, **options):
        spec = json.dumps(
            {"stages": [asdict(s) for s in self.stages], "policy": asdict(self.policy)}
        )
        return subprocess.Popen(
            [sys.executable, "-B", "-c", COORDINATOR, str(self.root), run_id, spec],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            **options,
        )

    def launches(self):
        path = self.sync / "launches"
        lines = path.read_text().splitlines() if path.exists() else []
        return [line.split() for line in lines]

    def names(self):
        return sorted(name for name, *_ in self.launches())

    def joined(self, report):
        artifact = self.store.get(report["nodes"]["join"]["outputs"]["joined"])
        return read_artifact(self.store, artifact)

    def records(self, kind):
        return View(self.store).by_kind[kind]

    def test_siblings_overlap_join_and_reuse_original_producers(self):
        cold = self.run_graph("cold")
        self.assertTrue(all(row["fresh"] for row in cold["nodes"].values()))
        self.assertEqual(self.joined(cold), b"leftright")
        self.assertEqual(cold["version"], "2")
        self.assertEqual(cold["placement"]["requested_jobs"], 2)
        self.assertEqual(cold["placement"]["effective_jobs"], 2)

        run = self.store.get(cold["id"])
        native = json.loads(self.store.blob(run["native"]))
        self.assertEqual(cold["placement"]["peak_jobs"], 2)
        tasks = native["nodes"]
        span = {
            k: (v["started_monotonic_ns"], v["started_monotonic_ns"] + v["elapsed_ns"])
            for k, v in tasks.items()
        }
        self.assertLess(span["left"][0], span["right"][1])
        self.assertLess(span["right"][0], span["left"][1])
        self.assertGreaterEqual(span["join"][0], max(span["left"][1], span["right"][1]))
        self.assertEqual(sorted(tasks["join"]["parents"]), ["left", "right"])
        self.assertEqual(tasks["left"]["parents"], [])
        self.assertEqual(inspect_run(self.store, cold["id"])["nodes"], cold["nodes"])

        duplicate = self.run_graph("cold")
        warm = self.run_graph("warm")
        self.assertEqual(self.names(), ["join", "left", "right"])
        for key, fresh in cold["nodes"].items():
            for report, flag in ((duplicate, "duplicate"), (warm, "cached")):
                node = report["nodes"][key]
                self.assertTrue(node[flag], (key, flag))
                self.assertFalse(node["fresh"])
                self.assertEqual(node["execution"], fresh["execution"])
                self.assertEqual(node["producer"], fresh["producer"])
        self.assertEqual(self.joined(warm), b"leftright")

    def test_failed_sibling_releases_no_join_and_retry_keeps_the_survivor(self):
        (self.sync / "fail_right").touch()
        with self.assertRaisesRegex(Error, "local exited"):
            self.run_graph("fail")
        self.assertEqual(self.names(), ["left", "right"])
        self.assertNotIn("join", {r["step"] for r in self.records("request")})
        self.assertNotIn("join", {r["node"] for r in self.records("scheduled_step")})
        self.assertEqual(len(self.records("manager_failure")), 1)
        outcome = {}
        for row in self.records("execution"):
            outcome[self.store.get(row["request"])["step"]] = row
        self.assertEqual(outcome["left"]["status"], "succeeded")
        self.assertEqual(outcome["right"]["exit_code"], 17)

        (self.sync / "fail_right").unlink()
        retry = self.run_graph("retry")
        self.assertTrue(retry["nodes"]["left"]["cached"])
        self.assertEqual(retry["nodes"]["left"]["execution"], outcome["left"]["id"])
        self.assertTrue(retry["nodes"]["right"]["fresh"])
        self.assertTrue(retry["nodes"]["join"]["fresh"])
        self.assertEqual(self.names(), ["join", "left", "right", "right"])
        self.assertEqual(self.joined(retry), b"leftright")

    def published(self):
        """Node results any attempt made visible to its scheduler."""
        attempts = self.store.root.resolve() / "dispatch"
        return sorted(
            p.name for p in attempts.glob("*/attempt-*/*.id") if p.name != "submission.id"
        )

    def await_siblings(self, check):
        """Wait for both siblings, checking that the coordinator is still running."""
        deadline = time.monotonic() + WAIT_SECONDS
        while self.names() != ["left", "right"]:
            check()
            if time.monotonic() >= deadline:
                self.fail(f"siblings did not start together: {self.launches()}")
            time.sleep(0.01)

    def pin(self, root):
        """Pin the test's managers, workers and payloads while both siblings are held."""
        payloads = {int(pid) for _, _, pid in self.launches()}
        workers = {int(ppid) for _, ppid, _ in self.launches()}
        self.assertEqual(workers, {w["pid"] for w in self.records("worker")})
        tree, handles = ancestry(root, payloads), {}
        for pid in tree:
            handles[pid] = os.pidfd_open(pid)
            self.addCleanup(os.close, handles[pid])
        self.assertEqual(ancestry(root, payloads), tree)
        for _, ppid, pid in self.launches():
            self.assertEqual(tree.get(int(pid)), int(ppid))
        for handle in handles.values():
            self.addCleanup(kill, handle)
        siblings = {pid: handles[pid] for pid in workers | payloads}
        managers = {pid: h for pid, h in handles.items() if pid not in siblings}
        self.assertTrue(managers, tree)
        return managers, siblings

    def abandon(self, managers, siblings):
        """With the managers gone, the held siblings finish but publish nothing for a join."""
        deadline = time.monotonic() + EXIT_SECONDS
        for pid, handle in managers.items():
            ready = select.select([handle], [], [], max(0, deadline - time.monotonic()))[0]
            self.assertTrue(ready, f"orphaned manager {pid} is still running")
        ended = select.select(list(siblings.values()), [], [], 0)[0]
        self.assertEqual(ended, [], "a sibling stopped before its release")
        (self.sync / "release").touch()
        for pid, handle in siblings.items():
            ready = select.select([handle], [], [], WAIT_SECONDS)[0]
            self.assertTrue(ready, f"sibling process {pid} hung")
        original = {self.store.get(r["request"])["step"]: r for r in self.records("execution")}
        self.assertEqual(sorted(original), ["left", "right"])
        self.assertEqual({r["status"] for r in original.values()}, {"succeeded"})
        self.assertEqual(self.names(), ["left", "right"])
        self.assertNotIn("join", {r["step"] for r in self.records("request")})
        self.assertEqual(self.records("scheduled_step"), [])
        self.assertEqual(self.records("manager_run"), [])
        self.assertEqual(self.published(), [])
        return original

    def resume(self, run_id, original):
        resumed = self.run_graph(run_id)
        for key in ("left", "right"):
            node = resumed["nodes"][key]
            self.assertTrue(node["duplicate"])
            self.assertEqual(node["execution"], original[key]["id"])
            self.assertEqual(node["producer"], original[key]["request"])
        self.assertTrue(resumed["nodes"]["join"]["fresh"])
        self.assertEqual(self.names(), ["join", "left", "right"])
        self.assertEqual(self.joined(resumed), b"leftright")
        self.assertEqual(inspect_run(self.store, resumed["id"])["nodes"], resumed["nodes"])

    def test_timed_out_attempt_abandons_its_siblings_and_retry_reuses_them(self):
        (self.sync / "hold").touch()
        submission = self.submission("timeout")
        pool = self.enterContext(ThreadPoolExecutor(1))
        self.addCleanup((self.sync / "release").touch)
        began = time.monotonic()
        attempt = pool.submit(submission.run, timeout=TIMEOUT_SECONDS)

        def running():
            if attempt.done():
                attempt.result()  # Surfaces the attempt's own error.
                self.fail("the attempt ended before its siblings started")

        self.await_siblings(running)
        managers, siblings = self.pin(os.getpid())
        self.assertFalse(attempt.done(), "the timeout expired before the siblings were pinned")
        with self.assertRaises(subprocess.TimeoutExpired):
            attempt.result(timeout=TIMEOUT_SECONDS + WAIT_SECONDS)
        self.assertGreaterEqual(time.monotonic() - began, TIMEOUT_SECONDS)
        failures = self.records("manager_failure")
        self.assertEqual([r["attempt_dir"] for r in failures], [str(submission.directory)])

        # A retry cannot steal a live worker's attempt or start another producer.
        early = self.submission("timeout")
        with self.assertRaisesRegex(Error, "local exited"):
            early.run(timeout=WAIT_SECONDS)
        diagnostic = (early.directory / "manager.log").read_text()
        self.assertIn("Wait for the worker to finish and retry the same run ID", diagnostic)
        self.assertNotIn("pending: None", diagnostic)
        self.assertEqual(len(self.records("attempt")), 2)
        self.resume("timeout", self.abandon(managers, siblings))
        self.assertEqual(len(self.records("manager_failure")), 2)

    def interrupt(self, *, stop_scheduler):
        (self.sync / "hold").touch()
        log = self.enterContext((self.root / "coordinator.log").open("wb"))
        process = self.enterContext(self.coordinator("resume", log, start_new_session=True))
        self.addCleanup(process.kill)  # Popen never signals a PID it has already reaped.
        self.addCleanup((self.sync / "release").touch)

        def alive():
            if process.poll() is not None:
                self.fail((self.root / "coordinator.log").read_text())

        self.await_siblings(alive)
        managers, siblings = self.pin(process.pid)
        if stop_scheduler:
            (leader,) = [h for pid, h in managers.items() if os.getsid(pid) == pid]
            signal.pidfd_send_signal(leader, signal.SIGTERM)
        else:
            # Kill only the submitting process. Its scheduler gets no direct signal.
            process.kill()
        process.wait(timeout=WAIT_SECONDS)
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(len(self.records("manager_failure")), int(stop_scheduler))
        self.resume("resume", self.abandon(managers, siblings))

    def test_killed_coordinator_stops_its_scheduler_and_resumes_without_a_repeated_producer(self):
        self.interrupt(stop_scheduler=False)

    def test_terminated_scheduler_stops_its_stage_coordinators(self):
        self.interrupt(stop_scheduler=True)

    def test_racing_coordinators_share_one_producer_per_node(self):
        def race(index):
            with (self.root / f"race{index}.log").open("w+") as log:
                process = self.coordinator("race", log)
                try:
                    code = process.wait(timeout=90)
                finally:
                    process.kill()
                log.seek(0)
                text = log.read()
            self.assertEqual(code, 0, text)
            return json.loads(text.splitlines()[-1])

        with ThreadPoolExecutor(2) as pool:
            reports = list(pool.map(race, (1, 2)))
        self.assertEqual(self.names(), ["join", "left", "right"])
        self.assertNotEqual(reports[0]["id"], reports[1]["id"])
        for key in ("left", "right", "join"):
            one, two = (report["nodes"][key] for report in reports)
            self.assertEqual(one["execution"], two["execution"])
            self.assertEqual(one["producer"], two["producer"])
            self.assertEqual(sorted([one["fresh"], two["fresh"]]), [False, True])
        for report in reports:
            self.assertEqual(self.joined(report), b"leftright")
            self.assertEqual(inspect_run(self.store, report["id"])["nodes"], report["nodes"])


if __name__ == "__main__":
    unittest.main()

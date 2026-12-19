"""Versioned local scheduler evidence: historical serial runs and checked parallel timing."""

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.dispatch import Stage, inspect_run, prepare
from praxic_evidence.engines import receipts
from praxic_evidence.store import METADATA, Error, Store, canonical, parse

# Wraps the real runner, then rewrites its report the way a broken scheduler might.
FAKE = """#!{python}
import json, os, runpy, sys
sys.argv = sys.argv[3:]
runpy.run_module(sys.argv[0], run_name="__main__")
path = os.path.join(json.load(open(sys.argv[-1]))["run_dir"], "engine.json")
report, mode = json.load(open(path)), os.environ["FAKE_MODE"]
if mode == "v1":
    nodes = {{k: {{"elapsed_ns": v["elapsed_ns"]}} for k, v in report["nodes"].items()}}
    report = {{"engine": "local", "version": "1", "nodes": nodes}}
elif mode == "jobs":
    report["jobs"] += 1
else:
    for row in report["nodes"].values():
        row["started_monotonic_ns"] += 10**12
open(path, "w").write(json.dumps(report))
"""


def writer(text):
    return {
        "name": "make",
        "argv": [sys.executable, "-B", "-c", f"open('out','w').write('{text}')"],
        "outputs": ["out"],
    }


class LocalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="local ")))
        self.store = Store(self.root)
        self.store.init()
        copy_step = {
            "name": "copy",
            "argv": ["/bin/cp", "data", "result"],
            "inputs": {"data": {"step": "a", "output": "out"}},
            "outputs": ["result"],
        }
        self.stages = [Stage("a", writer("a")), Stage("b", writer("b")), Stage("c", copy_step)]

    def forge(self, run, native, **fields):
        """Save a consistently rehashed run around other native bytes and fields."""
        raw = native if isinstance(native, bytes) else canonical(native)
        data = {k: v for k, v in run.items() if k not in METADATA}
        blob = self.store.put_blob(raw)
        saved = parse(self.store.blob(run["receipts"]))
        saved["sources"]["engine.json"] = blob
        saved["release"] = parse(raw)["version"]
        data |= {"native": blob, "receipts": self.store.put_blob(canonical(saved)), **fields}
        data = {k: v for k, v in data.items() if v is not None}
        altered = self.store.add("manager_run", run["study"], data, parents=run["parents"])
        return inspect_run(self.store, altered["id"])

    def current(self, jobs):
        submission = prepare(
            self.store, "test", f"jobs{jobs}", self.stages, cwd=self.root, jobs=jobs
        )
        report = submission.run()
        run = self.store.get(report["id"])
        return report, run, parse(self.store.blob(run["native"]))

    def test_historical_serial_run_keeps_its_requested_slots_offline(self):
        _, run, native = self.current(4)
        nodes = {k: {"elapsed_ns": v["elapsed_ns"]} for k, v in native["nodes"].items()}
        old = {"engine": "local", "version": "1", "nodes": nodes}
        raw = (json.dumps(old) + "\n").encode()  # the version 1 runner's exact encoding
        placement = {**run["placement"], "effective_jobs": 1}
        del placement["peak_jobs"]
        shutil.rmtree(self.root / "dispatch")
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected execution")):
            report = self.forge(run, raw, placement=placement, started_monotonic_ns=None)
        self.assertEqual(report["placement"], {**placement, "requested_jobs": 4})
        with self.assertRaisesRegex(Error, "serial scheduler timing"):
            self.forge(run, raw, placement=placement)
        for bad in ({**placement, "effective_jobs": 4}, {**placement, "peak_jobs": 1}):
            with self.subTest(placement=bad), self.assertRaisesRegex(Error, "manager placement"):
                self.forge(run, raw, placement=bad, started_monotonic_ns=None)
        timed = copy.deepcopy(old)
        timed["nodes"]["a"]["started_monotonic_ns"] = 1
        for bad in ({**old, "jobs": 4}, timed):
            with self.subTest(native=bad), self.assertRaisesRegex(Error, "serial scheduler"):
                self.forge(run, bad, placement=placement, started_monotonic_ns=None)

    def test_rehashed_version_two_tampering_is_rejected(self):
        # Four slots, so moving c earlier can break only its parent order, never the limit.
        _, run, native = self.current(4)
        a = native["nodes"]["a"]

        def edit(change):
            data = copy.deepcopy(native)
            change(data, data["nodes"])
            return data

        cases = {
            "serial scheduler": lambda d, n: d.update(version="1"),
            "Unsupported local": lambda d, n: d.update(version="3"),
            "inconsistent native": lambda d, n: d.update(version=2),
            "job limit or inventory": lambda d, n: d.pop("jobs"),
            "job limit or": lambda d, n: d.update(jobs=True),
            "limit or inventory": lambda d, n: d.update(jobs=5, extra=1),
            "Wrong local dependencies at c": lambda d, n: n["c"].update(parents=[]),
            "Wrong local dependencies at b": lambda d, n: n["b"].update(parents=["a"]),
            "dependencies at a": lambda d, n: n["a"].update(slurm={}),
            "Invalid process interval": lambda d, n: n["b"].update(started_monotonic_ns=True),
            "unsuccessful local task b": lambda d, n: n["b"].update(elapsed_ns=0),
            "c started before a": lambda d, n: n["c"].update(
                started_monotonic_ns=a["started_monotonic_ns"] + a["elapsed_ns"] - 1
            ),
            "manager placement": lambda d, n: None,
        }
        placement = {**run["placement"], "peak_jobs": 3 - run["placement"]["peak_jobs"]}
        for message, change in cases.items():
            extra = {"placement": placement} if message == "manager placement" else {}
            with self.subTest(message), self.assertRaisesRegex(Error, message):
                self.forge(run, edit(change), **extra)

    def test_slot_limit_counts_touching_intervals_as_sequential(self):
        _, run, native = self.current(1)
        touching = copy.deepcopy(native)
        nodes = touching["nodes"]
        # a and c are directly dependent. Their intervals may touch but never overlap.
        for start, key in enumerate(("a", "c", "b"), 1):
            nodes[key].update(started_monotonic_ns=start, elapsed_ns=1)
        self.assertEqual(receipts.peak(nodes.values()), 1)
        receipts.inventory(canonical(touching), self.store.get(run["submission"]))
        nodes["b"].update(started_monotonic_ns=1, elapsed_ns=2)
        self.assertEqual(receipts.peak(nodes.values()), 2)
        # Check the job limit through the saved run with real scheduler timestamps.
        nodes = native["nodes"]
        nodes["b"]["started_monotonic_ns"] = nodes["a"]["started_monotonic_ns"]
        with self.assertRaisesRegex(Error, "Local job limit exceeded"):
            self.forge(run, native)

    def test_stale_hashes_and_timing_outside_the_attempt(self):
        report, run, native = self.current(2)
        # Equal content in other bytes no longer matches the saved source hash.
        stale = {**run, "native": self.store.put_blob(canonical(native))}
        for fields in (stale, {**run, "receipts": self.store.put_blob(canonical({}))}):
            altered = self.store.add(
                "manager_run",
                run["study"],
                {k: v for k, v in fields.items() if k not in METADATA},
                parents=run["parents"],
            )
            with self.assertRaisesRegex(Error, "Saved native task evidence"):
                inspect_run(self.store, altered["id"])
        first = min(v["started_monotonic_ns"] for v in native["nodes"].values())
        for fields, message in (
            ({"started_monotonic_ns": first + 1}, "outside the scheduler interval"),
            ({"elapsed_ns": 1}, "outside the scheduler interval"),
            ({"started_monotonic_ns": None}, "Invalid local scheduler interval"),
        ):
            with self.subTest(fields), self.assertRaisesRegex(Error, message):
                self.forge(run, native, **fields)
        execution = self.store.get(report["nodes"]["a"]["execution"])
        start = execution["started_monotonic_ns"]
        end = start + execution["elapsed_ns"]
        # Cut one nanosecond from either end. Recompute peak overlap so the
        # only error is that the payload no longer fits inside its wrapper.
        for begin, finish in ((start + 1, end), (start, end - 1)):
            moved = copy.deepcopy(native)
            moved["nodes"]["a"].update(started_monotonic_ns=begin, elapsed_ns=finish - begin)
            placement = {**run["placement"], "peak_jobs": receipts.peak(moved["nodes"].values())}
            with (
                self.subTest(begin=begin),
                self.assertRaisesRegex(Error, "Fresh execution outside the task interval at a"),
            ):
                self.forge(run, moved, placement=placement)

    def test_malformed_current_reports_fail_before_a_run_is_saved(self):
        fake = self.root / "fake-python"
        fake.write_text(FAKE.format(python=sys.executable))
        fake.chmod(0o755)
        for mode, message in (
            ("v1", "Expected a version 2"),
            ("jobs", "job limit or inventory"),
            ("late", "outside the scheduler interval"),
        ):
            with self.subTest(mode), self.assertRaisesRegex(Error, message):
                attempt = prepare(self.store, "test", mode, self.stages[:1], cwd=self.root, jobs=2)
                attempt.run(python=fake, env={"FAKE_MODE": mode})
        kinds = [self.store.get(k)["kind"] for k in self.store.ids()]
        self.assertNotIn("manager_run", kinds)
        self.assertEqual(kinds.count("manager_failure"), 3)


if __name__ == "__main__":
    unittest.main()

"""Check Snakemake receipts with the stdlib, and opt in to the real executor."""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.engines import Node, Plan, read_plan, snakemake

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "praxic_evidence.engines.snakemake"
PYTHON = os.environ.get("PRAXIC_SNAKEMAKE_PYTHON")


def write_plan(path, directory, jobs, nodes):
    data = {"version": 1, "jobs": jobs, "run_dir": str(directory), "nodes": nodes}
    path.write_text(json.dumps(data), encoding="utf-8")


class ReceiptTests(unittest.TestCase):
    def test_receipt_must_match_command_and_parent_bytes(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "receipts").mkdir()
        a = Node("a", ("/bin/true",))
        b = Node("b", ("/bin/true", "second"), ("a",))
        plan = Plan(root, 1, (a, b))
        first = root / "receipts/a.json"
        second = root / "receipts/b.json"
        with chdir(root):
            snakemake._run_worker(a.argv, "praxic_a", 1, [], first)
            snakemake._run_worker(b.argv, "praxic_b", 2, ["receipts/a.json"], second)
        digest = hashlib.sha256(first.read_bytes()).hexdigest()
        receipt = json.loads(second.read_bytes())
        expected = hashlib.sha256(b'["/bin/true","second"]').hexdigest()
        self.assertEqual(receipt["argv_sha256"], expected)
        self.assertEqual(snakemake._collect(plan)["a"]["sha256"], digest)
        for invalid in [{"jobid": 1}, {"returncode": False}, {"returncode": 23}, {"inputs": {}}]:
            second.write_text(json.dumps(receipt | invalid))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "receipt for b"):
                snakemake._collect(plan)
        second.write_text(json.dumps(receipt))
        changed = Node("b", ("/bin/true", "changed"), ("a",))
        with self.assertRaisesRegex(ValueError, "receipt for b"):
            snakemake._collect(Plan(root, 1, (a, changed)))
        first.write_bytes(first.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "receipt for b"):
            snakemake._collect(plan)

    def test_no_fallback_without_snakemake(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        marker = directory / "started"
        plan = directory / "plan.json"
        node = {"id": "test", "argv": ["/usr/bin/touch", str(marker)], "deps": []}
        write_plan(plan, directory, 1, [node])
        process = subprocess.run(
            [sys.executable, "-B", "-S", "-m", ENGINE, plan],
            cwd=directory,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            check=False,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("No module named 'snakemake'", process.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse((directory / "engine.json").exists())


WORKER = r"""
import json, os, sys, time
from pathlib import Path

name = sys.argv[1]
folder = Path(os.environ["EVENTS"])
def record(phase):
    with (folder / "events").open("a", encoding="utf-8") as log:
        log.write(json.dumps([phase, name, sys.argv[2:], os.getenv("XDG_CACHE_HOME")]) + "\n")

record("start")
if name == "bad":
    sys.exit(23)
if name in ("left", "right") and os.environ.get("BARRIER") == "yes":
    # Neither branch can finish unless both have been admitted concurrently.
    (folder / name).touch()
    peer = folder / ("right" if name == "left" else "left")
    deadline = time.monotonic() + 10
    while not peer.exists():
        if time.monotonic() >= deadline:
            sys.exit(42)
        time.sleep(0.01)
record("end")
"""


@unittest.skipUnless(PYTHON, "set PRAXIC_SNAKEMAKE_PYTHON to the engine Python executable")
class SnakemakeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.worker = self.root / "worker {name} with spaces.py"
        self.worker.write_text(WORKER, encoding="utf-8")
        self.args = [
            "",
            "argument with spaces",
            "'\"\\",
            "line\nbreak",
            "{input}",
            "$HOME",
            "λ",
            "; exit 7",
            "$(touch injected)",
            "private-test-value",
        ]

    def submit(self, name, graph, *, jobs=2, barrier=False, fails=False):
        directory = self.root / name
        directory.mkdir(exist_ok=True)
        events = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        plan = self.root / "plan.json"
        nodes = [
            {
                "id": key,
                "argv": [sys.executable, "-B", str(self.worker), key, *self.args],
                "deps": deps,
            }
            for key, deps in graph.items()
        ]
        write_plan(plan, directory, jobs, nodes)
        cache = str(self.root / "worker cache")
        env = {
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "EVENTS": str(events),
            "BARRIER": "yes" if barrier else "no",
            "XDG_CACHE_HOME": cache,
            "SNAKEMAKE_OUTPUT_CACHE": str(self.root / "unused output cache"),
        }
        process = subprocess.run(
            [PYTHON, "-B", "-m", ENGINE, plan],
            cwd=self.root,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=40,
        )
        self.assertEqual(process.returncode != 0, fails, process.stderr)
        self.assertNotIn("private-test-value", process.stderr)
        self.assertFalse((directory / "injected").exists())
        self.assertFalse((self.root / ".snakemake").exists())
        self.assertFalse((self.root / "unused output cache").exists())
        for path in directory.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"private-test-value", path.read_bytes(), str(path))
        log = [json.loads(row) for row in (events / "events").read_text().splitlines()]
        for _, _, args, inherited in log:
            self.assertEqual(args, self.args)
            self.assertEqual(inherited, cache)
        if fails:
            self.assertIn("status 23", process.stderr)
            self.assertFalse((directory / "engine.json").exists())
        else:
            manifest = json.loads((directory / "engine.json").read_bytes())
            self.assertEqual(manifest["engine"], "snakemake")
            self.assertTrue(manifest["version"])
            self.assertEqual(manifest["nodes"], snakemake._collect(read_plan(plan)))
            self.check_native_metadata(directory, graph, manifest)
        return [(phase, node) for phase, node, *_ in log]

    def check_native_metadata(self, directory, graph, manifest):
        nodes = manifest["nodes"]
        (log_path,) = manifest["logs"]
        self.assertFalse(Path(log_path).is_absolute())
        log = (directory / log_path).read_text(encoding="utf-8")
        records = [
            json.loads(p.read_bytes()) for p in (directory / ".snakemake/metadata").iterdir()
        ]
        by_rule = {record["rule"]: record for record in records}
        self.assertEqual(set(nodes), set(graph))
        for name, deps in graph.items():
            native = by_rule[nodes[name]["rule"]]
            self.assertRegex(
                log, rf"localrule praxic_{name}:\n(?:    .*\n)*?    jobid: {nodes[name]['jobid']}\n"
            )
            self.assertFalse(native["incomplete"])
            expected = {nodes[dep]["receipt"]: "sha256:" + nodes[dep]["sha256"] for dep in deps}
            self.assertCountEqual(native["input"], expected)
            self.assertEqual(native["input_checksums"], expected)

    def test_out_of_order_diamond_parallel_serial_and_fresh_runs(self):
        graph = {"join": ["left", "right"], "right": ["start"], "start": [], "left": ["start"]}
        for name, jobs in [("run {one}", 2), ("fresh", 1), ("fresh", 1)]:
            with self.subTest(name=name, jobs=jobs):
                events = self.submit(name, graph, jobs=jobs, barrier=jobs == 2)
                self.assertCountEqual(events, [(p, n) for n in graph for p in ("start", "end")])
                running = set()
                finished = set()
                for phase, node in events:
                    if phase == "start":
                        self.assertTrue(set(graph[node]) <= finished)
                        running.add(node)
                        self.assertLessEqual(len(running), jobs)
                    else:
                        running.remove(node)
                        finished.add(node)

    def test_one_failed_attempt_blocks_descendants(self):
        graph = {"child": ["bad"], "later": ["child"], "bad": ["start"], "start": []}
        events = self.submit("failed", graph, fails=True)
        self.assertEqual(events, [("start", "start"), ("end", "start"), ("start", "bad")])
        self.assertFalse((self.root / "failed/receipts/bad.json").exists())

    def test_multiple_targets_including_isolated_node(self):
        graph = {"all": ["class"], "class": [], "pathvars": []}
        events = self.submit("extra # Σ", graph)
        self.assertCountEqual(events, [(p, n) for n in graph for p in ("start", "end")])

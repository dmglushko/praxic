import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence.engines import poisson

REPO = Path(__file__).resolve().parents[1]
HAS_REFERENCE = os.environ.get("PRAXIC_POISSON_PYTHON") and os.environ.get("POISSON_BLAKE3_LIB")
WORKER = """
import json, os, sys
with open(sys.argv[1], "a", encoding="utf-8") as log:
    row = [sys.argv[3:], sys.orig_argv[0], os.environ["PROBE"], os.environ["PYTHONPATH"]]
    print(json.dumps(row), file=log)
sys.exit(int(sys.argv[2]))
"""
ARGS = ["", "a b", "a\tb\nc", "'quoted' \"text\" \\", "π", "--x", "$HOME", "$(touch injected)"]


class PoissonTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="poisson adapter ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "calls.jsonl"
        self.worker = self.root / "python $literal's"
        self.worker.symlink_to(sys.executable)

    def node(self, name, deps=(), label=None, exit_code=0):
        argv = [
            str(self.worker),
            "-B",
            "-c",
            WORKER,
            str(self.log),
            str(exit_code),
            label or name,
            "private-argument",
            *ARGS,
        ]
        return {"id": name, "deps": list(deps), "argv": argv}

    def submit(self, name, nodes, **env):
        directory = self.root / name
        directory.mkdir()
        plan = self.root / f"{name}.json"
        plan.write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": 4,
                    "run_dir": str(directory),
                    "nodes": nodes,
                }
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "praxic_evidence.engines.poisson", str(plan)],
            cwd=self.root,
            env={**os.environ, "PYTHONPATH": str(REPO), "PROBE": "private-value", **env},
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return directory, proc

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def test_missing_or_wrong_reference_never_falls_back(self):
        for name, source in [("missing", ""), ("wrong", str(self.root))]:
            with self.subTest(name=name):
                directory, proc = self.submit(
                    name, [self.node("root")], PRAXIC_POISSON_PYTHON=source
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("PRAXIC_POISSON_PYTHON", proc.stderr)
                self.assertFalse(self.log.exists())
                self.assertFalse((directory / "engine.json").exists())

    @unittest.skipUnless(HAS_REFERENCE, "configure the archived Poisson runner and BLAKE3")
    def test_diamond_and_identical_rerun(self):
        nodes = [
            self.node("join", ["left", "right"]),
            self.node("right", ["root"], label="same"),
            self.node("left", ["root"], label="same"),
            self.node("root"),
        ]
        keys = []
        for name in ("first", "fresh"):
            directory, proc = self.submit(name, nodes)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            receipt = json.loads((directory / "engine.json").read_text())
            self.assertEqual(receipt["engine"], "poisson")
            self.assertEqual(receipt["version"], poisson.REVISION)
            self.assertEqual(receipt["jobs"], 1)
            report = json.loads((directory / receipt["report"]).read_text())
            self.assertTrue(report["saved_run"])
            self.assertEqual(report["cache_hits"], 0)
            self.assertEqual(report["reused"], 0)
            self.assertEqual(report["cache_misses"], len(nodes))
            entries = receipt["nodes"]
            self.assertEqual(set(entries), {node["id"] for node in nodes})
            keys.append({node: entry["request_key"] for node, entry in entries.items()})
            self.assertEqual(len(set(keys[-1].values())), len(nodes))

            for node in nodes:
                entry = entries[node["id"]]
                self.assertEqual(entry["status"], "MISS")
                native = directory / "poisson"
                request = native / "cache" / "requests" / f"{entry['request_key']}.json"
                record = json.loads(request.read_text())
                self.assertEqual(record["stage"], node["id"])
                self.assertEqual(
                    record["inputs"], {d: entries[d]["manifest"] for d in node["deps"]}
                )
                self.assertEqual(record["outputs"]["manifest"]["content_id"], entry["manifest"])
                self.assertEqual(record["execution"]["exit_code"], 0)
                benchmark = record["execution"]["benchmark"]
                self.assertEqual((benchmark["repeats"], benchmark["warmup"]), (1, 0))
                bundled = native / "run" / "objects" / f"{entry['manifest']}.json"
                manifest = json.loads(bundled.read_text())
                self.assertEqual(manifest["inputs"], record["inputs"])
                argv = json.dumps(node["argv"], separators=(",", ":")).encode()
                self.assertEqual(manifest["argv_sha256"], hashlib.sha256(argv).hexdigest())

            for path in directory.rglob("*"):
                if path.is_file():
                    self.assertNotIn(b"private-argument", path.read_bytes())
                    self.assertNotIn(b"private-value", path.read_bytes())

        self.assertEqual(keys[0], keys[1])
        self.assertEqual(
            self.calls(),
            [
                [[label, "private-argument", *ARGS], str(self.worker), "private-value", str(REPO)]
                for label in ["root", "same", "same", "join"] * 2
            ],
        )
        self.assertFalse((self.root / "injected").exists())

    @unittest.skipUnless(HAS_REFERENCE, "configure the archived Poisson runner and BLAKE3")
    def test_native_reader_recovers_bundled_artifact_without_original_cache(self):
        directory, proc = self.submit("reload", [self.node("root")])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        receipt = json.loads((directory / "engine.json").read_text())
        native = directory / "poisson"
        bundle = (native / "run").rename(self.root / "bundle")
        (native / "cache").rename(self.root / "offline")
        check = """
import sys
from poisson_runner import blake3_file, load_run
artifact = load_run(sys.argv[1]).one()["root"]
print(blake3_file(artifact.path))
"""
        digest = subprocess.check_output(
            [sys.executable, "-B", "-c", check, str(bundle)],
            cwd=self.root,
            env={**os.environ, "PYTHONPATH": os.environ["PRAXIC_POISSON_PYTHON"]},
            text=True,
            timeout=30,
        )
        self.assertEqual(digest.strip(), receipt["nodes"]["root"]["manifest"])

    @unittest.skipUnless(HAS_REFERENCE, "configure the archived Poisson runner and BLAKE3")
    def test_failure_is_not_retried_and_blocks_descendants(self):
        directory, proc = self.submit(
            "failure",
            [
                self.node("child", ["bad"]),
                self.node("bad", ["root"], exit_code=9),
                self.node("root"),
                self.node("leaf", ["child"]),
            ],
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Stage 'bad' failed with exit code 9", proc.stderr)
        self.assertEqual([args[0] for args, *_ in self.calls()], ["root", "bad"])
        requests = directory / "poisson" / "cache" / "requests"
        self.assertEqual(
            [json.loads(p.read_text())["stage"] for p in requests.glob("*.json")], ["root"]
        )
        self.assertFalse((directory / "engine.json").exists())

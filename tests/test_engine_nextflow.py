"""Check Nextflow trace handling and opt in to real, offline workflow runs."""

import csv
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.engines import Node, Plan, nextflow

ROOT = Path(__file__).resolve().parents[1]


class TraceTests(unittest.TestCase):
    def test_require_exactly_one_fresh_success_per_node(self):
        run = Path(self.enterContext(TemporaryDirectory()))
        plan = Plan(run, 1, (Node("a", ("/bin/true",)),))
        (run / "session.txt").write_text("26.10.8\nsession\nname\n")
        header = nextflow._TRACE_FIELDS.replace(",", "\t") + "\n"
        success = (
            f"1\taa/task\t123\tpx_a\tCOMPLETED\t0\t1\t2\t3\t4\t2\t1\t-\t-\t{run}/work/aa/task\n"
        )
        (run / "trace.tsv").write_text(header + success)
        report = nextflow._report(plan, run / "work")
        self.assertEqual(report["nodes"]["a"]["workdir"], "work/aa/task")
        for rows in [
            "",
            success * 2,
            success.split("COMPLETED")[0],
            success.replace("px_a", "px_other"),
            success.replace("COMPLETED", "CACHED"),
            success.replace("\t0\t", "\t1\t"),
            success.replace("\t0\t1\t", "\t0\t2\t"),
        ]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                (run / "trace.tsv").write_text(header + rows)
                nextflow._report(plan, run / "work")


WORKER = """
import json, os, sys, time
from pathlib import Path
root, node = Path(sys.argv[1]), sys.argv[2]

def event(phase):
    with (root / "events").open("a") as out:
        print(json.dumps([node, phase, sys.argv[3:], os.environ["TRIAL_VALUE"]]), file=out)

event("start")
if node == "fail":
    sys.exit(19)
if node in ("left", "right", "middle"):
    if (root / "parallel").exists():
        # All named branches must have started before any can finish.
        peers = (root / "parallel").read_text().split()
        (root / node).touch()
        deadline = time.monotonic() + 10
        while not all((root / peer).exists() for peer in peers):
            if time.monotonic() > deadline:
                sys.exit(20)
            time.sleep(0.01)
    else:
        time.sleep(0.25)
event("end")
"""


@unittest.skipUnless(os.environ.get("PRAXIC_TEST_NEXTFLOW") == "1", "requires standalone Nextflow")
class NextflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.python = self.root / "worker 'python' $test"
        self.python.symlink_to(sys.executable)
        self.args = [
            "",
            "--flag",
            "  α β  ",
            "tab\tnewline\nline two\n",
            "'\"`\\",
            "*?[ab]",
            "${HOME}",
            f"$(touch {self.root}/injected)",
            "; exit 42",
            "private-argument",
            "",
        ]

    def submit(self, run, graph, jobs):
        run.mkdir()
        nodes = [
            {
                "id": node,
                "argv": [str(self.python), "-B", "-c", WORKER, str(self.root), node, *self.args],
                "deps": deps,
            }
            for node, deps in graph.items()
        ]
        plan = self.root / "plan.json"
        plan.write_text(
            json.dumps({"version": 1, "jobs": jobs, "run_dir": str(run), "nodes": nodes})
        )
        env = dict(
            os.environ,
            PYTHONPATH=str(ROOT),
            TRIAL_VALUE="inherited",
            NXF_CLI_OPTS="-stub-run",
            NXF_WORK=str(self.root / "wrong-work"),
        )
        return subprocess.run(
            [sys.executable, "-B", "-m", "praxic_evidence.engines.nextflow", plan],
            check=False,
            env=env,
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=90,
        )

    def events(self):
        return [json.loads(line) for line in (self.root / "events").read_text().splitlines()]

    def test_diamond_and_fresh_rerun_with_different_job_limits(self):
        graph = {
            "join": ["left", "right"],
            "right": ["workflow"],
            "left": ["workflow"],
            "workflow": [],
        }
        (self.root / "parallel").write_text("left right")
        sessions = set()
        for jobs, name in [(2, "run 'first' $literal"), (1, "rerun")]:
            run = self.root / name
            result = self.submit(run, graph, jobs)
            self.assertEqual(result.returncode, 0, result)
            self.assertFalse((self.root / "injected").exists())
            self.assertFalse((self.root / "wrong-work").exists())

            events = self.events()
            self.assertEqual(len(events), 8 * (len(sessions) + 1))
            batch = events[-8:]
            for _, _, args, env in batch:
                self.assertEqual(args, self.args)
                self.assertEqual(env, "inherited")
            order = [(node, phase) for node, phase, *_ in batch]
            self.assertCountEqual(order, [(n, p) for n in graph for p in ("start", "end")])
            self.assertEqual(order[:2], [("workflow", "start"), ("workflow", "end")])
            self.assertEqual(order[-2:], [("join", "start"), ("join", "end")])
            phases = [phase for _, phase in order[2:6]]
            if jobs == 2:
                self.assertEqual(phases, ["start", "start", "end", "end"])
                (self.root / "parallel").unlink()
            else:
                self.assertEqual(phases, ["start", "end", "start", "end"])

            report = json.loads((run / "engine.json").read_text())
            self.assertEqual(report["engine"], "nextflow")
            self.assertTrue(report["version"])
            sessions.add(report["session_id"])
            self.assertEqual(set(report["nodes"]), set(graph))
            for node, row in report["nodes"].items():
                self.assertEqual(row["process"], "px_" + node)
                self.assertEqual(row["status"], "COMPLETED")
                self.assertEqual(row["attempt"], "1")
                self.assertTrue(row["hash"])
                self.assertTrue(row["task_id"].isdigit())
                self.assertEqual((run / row["workdir"] / ".exitcode").read_text().strip(), "0")
            for path in ["main.nf", "engine.json", report["trace"]]:
                self.assertNotIn("private-argument", (run / path).read_text())
        self.assertEqual(len(sessions), 2)

    def test_local_pool_can_exceed_the_jvm_processor_count(self):
        branches = {"left": [], "middle": [], "right": []}
        (self.root / "parallel").write_text(" ".join(branches))
        result = self.submit(self.root / "wide", branches, 3)
        self.assertEqual(result.returncode, 0, result)
        phases = [phase for _, phase, *_ in self.events()]
        self.assertEqual(phases, ["start"] * 3 + ["end"] * 3)

    def test_failure_is_not_retried_and_blocks_descendants(self):
        run = self.root / "failure"
        result = self.submit(run, {"blocked": ["fail"], "fail": []}, 2)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((run / "engine.json").exists())
        self.assertEqual(self.events(), [["fail", "start", self.args, "inherited"]])
        with (run / "trace.tsv").open() as stream:
            (row,) = csv.DictReader(stream, delimiter="\t")
        self.assertEqual((row["process"], row["status"], row["exit"]), ("px_fail", "FAILED", "19"))


if __name__ == "__main__":
    unittest.main()

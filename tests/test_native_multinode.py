"""Multi-node pool workers with a fake Slurm that starts each rank as a local process."""

import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.engines import scheduling
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Resources, Task, WorkerClass, ranks, spec
from praxic_evidence.store import Error, Store
from tests.cli import cli_process, run_cli

_SBATCH = """
import json, os, subprocess, sys
from pathlib import Path
options = dict(arg.split('=', 1) for arg in sys.argv[1:] if '=' in arg)
here = Path(__file__).parent
with (here / 'sbatch.calls').open('a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
job = '412'
root = Path(options['--chdir'])
log = root / options['--output'].replace('%j', job)
env = dict(
    os.environ,
    SLURM_JOB_ID=job,
    SLURM_JOB_NAME=options['--job-name'],
    SLURM_JOB_NUM_NODES=options['--nodes'],
    SLURM_NTASKS=options['--ntasks'],
    SLURM_CPUS_PER_TASK=options['--cpus-per-task'],
    SLURM_MEM_PER_NODE='512',
    SLURM_MEM_PER_CPU_UNUSED='1',
    SLURM_EXPORT_ENV='ALL',
    SECRET_TOKEN='inherited from the login shell',
)
with log.open('x') as out:
    subprocess.run(['/bin/sh'], input=sys.stdin.read(), text=True, env=env, cwd=root,
                   stdout=out, stderr=subprocess.STDOUT, timeout=60, check=True)
(here / 'account').write_text(f"{job}|{options['--job-name']}|COMPLETED|0:0")
print(job)
"""

_SACCT = """
from pathlib import Path
print(Path(__file__).with_name('account').read_text())
"""

# --export=NONE: each rank sees only what slurmstepd and the MPI plugin provide.
_SRUN = """
import json, os, subprocess, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
split = next(i for i, a in enumerate(args) if not a.startswith('--'))
options = dict(a[2:].split('=', 1) if '=' in a else (a[2:], True) for a in args[:split])
command = args[split:]
with (here / 'srun.calls').open('a') as f:
    print(json.dumps({'options': options, 'command': command, 'env': sorted(os.environ)}), file=f)
assert options['export'] == 'NONE' and options['exclusive'] is True
ranks = int(options['ntasks'])
skip = (here / 'skip-rank').exists()
procs = []
for rank in range(ranks):
    if skip and rank:
        continue
    env = {
        'SLURM_JOB_ID': os.environ['SLURM_JOB_ID'],
        'SLURM_STEP_ID': '0',
        'SLURM_PROCID': str(rank),
        'SLURM_LOCALID': '0',
        'SLURMD_NODENAME': f'node{rank}',
        'PMI_RANK': str(rank),
        'PMIX_NAMESPACE': 'slurm.pmix.412.0',
        'LD_PRELOAD': 'set by a site prolog',
    }
    procs.append(subprocess.Popen(command, env=env, cwd=options['chdir']))
raise SystemExit(max(p.wait() for p in procs))
"""

_SCANCEL = """
import sys
from pathlib import Path
with Path(__file__).with_name('scancel.calls').open('a') as f:
    print(' '.join(sys.argv[1:]), file=f)
"""

_RANK = """
import json, os, time
from pathlib import Path
rank = os.environ['SLURM_PROCID']
Path('sleep').exists() and time.sleep(30)
Path(f'rank{rank}').write_text(json.dumps({
    'variables': sorted(os.environ),
    'threads': os.environ['OMP_NUM_THREADS'],
    'node': os.environ.get('SLURMD_NODENAME'),
    'input': Path('input').read_text(),
}))
"""


class MultiNodePool(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pool nodes ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project, self.spool = self.root / "project", self.root / "shared"
        self.src = self.root / "src"
        self.src.mkdir()
        (self.src / "rank.py").write_text(_RANK)
        (self.src / "input").write_text("shared input")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in (
            ("sbatch", _SBATCH),
            ("sacct", _SACCT),
            ("srun", _SRUN),
            ("scancel", _SCANCEL),
        ):
            command = self.bin / name
            command.write_text(f"#!{sys.executable}\n" + body)
            command.chmod(0o700)
        self.config = {
            "run_id": "trial",
            "classes": [{"name": "mpi", "cores": 2, "memory": 512, "nodes": 2}],
            "allocation_limit": 1,
            "slurm_mpi": "pmix",
            "tasks": [
                {
                    "id": "solve",
                    "resources": {"nodes": 2, "cores": 2, "memory": 256},
                    "step": {
                        "name": "solve",
                        "argv": [sys.executable, "-B", "rank.py"],
                        "code": ["rank.py"],
                        "files": ["input"],
                        "outputs": ["rank0", "rank1"],
                    },
                }
            ],
        }
        self.assertEqual(run_cli(self.project, "init").returncode, 0)

    def cli(self, *args, code=0):
        proc = run_cli(self.project, "--json", "--study", "trial", "pool", *args)
        if code is not None:
            self.assertEqual(proc.returncode, code, proc.stderr or proc.stdout)
        return json.loads(proc.stderr if code == 2 else proc.stdout)

    def submit(self):
        (self.src / "plan.json").write_text(json.dumps(self.config))
        saved = self.cli("prepare", self.src / "plan.json", self.spool)
        self.assertEqual(saved["plan"]["launch"], ["mpi"])
        with patch.dict(os.environ, {"PATH": str(self.bin)}, clear=True):
            report = self.cli("submit", self.spool, "--follow", "--poll-seconds", "0.01", code=None)
        return saved, report

    def calls(self, name):
        path = self.bin / f"{name}.calls"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_two_node_step_runs_publishes_and_verifies_offline(self):
        # The decision runs on the batch host of a two-node worker, without srun.
        (self.src / "choose.py").write_text(
            "import os\n"
            "def expand(task, outputs):\n"
            "    assert os.environ['OMP_NUM_THREADS'] == '1'\n"
            "    assert set(outputs) == {'rank0', 'rank1'}\n"
            "    return []\n"
        )
        self.config.update(expand="choose.py")
        self.config["tasks"][0]["expand"] = True
        saved, report = self.submit()
        self.assertEqual((report["reason"], report["status"]), ("complete", "succeeded"))
        (sbatch,) = self.calls("sbatch")
        self.assertTrue({"--nodes=2", "--ntasks=2", "--ntasks-per-node=1"} <= set(sbatch))
        self.assertIn("--cpus-per-task=2", sbatch)
        self.assertIn("--mem=512M", sbatch)

        (step,) = self.calls("srun")
        self.assertEqual(report["jobs"][0]["completed"], 1)
        options = step["options"]
        for key, value in (
            ("nodes", "2"),
            ("ntasks", "2"),
            ("ntasks-per-node", "1"),
            ("cpus-per-task", "2"),
            ("kill-on-bad-exit", "1"),
            ("mpi", "pmix"),
        ):
            self.assertEqual(options[key], value)
        self.assertTrue(options["mem"].endswith("M"))
        # srun learns only which job it belongs to, never the login shell's variables.
        self.assertNotIn("SECRET_TOKEN", step["env"])
        self.assertNotIn("SLURM_MEM_PER_NODE", step["env"])
        self.assertNotIn("SLURM_EXPORT_ENV", step["env"])
        self.assertIn("SLURM_JOB_ID", step["env"])
        self.assertEqual(step["command"][1:4], ["-I", "-B", "-c"])
        self.assertTrue(os.path.samefile(step["command"][0], sys.executable))
        self.assertFalse((self.spool / "steps").exists() and any((self.spool / "steps").iterdir()))

        result = self.cli("collect", self.spool)
        task = result["tasks"]["solve"]
        (attempt,) = task["attempts"]
        (decision,) = task["decisions"]
        self.assertEqual(decision["status"], "succeeded")
        self.assertEqual(task["children"], [])
        self.assertEqual(attempt["request"]["argv"], self.config["tasks"][0]["step"]["argv"])
        self.assertEqual(
            attempt["request"]["conditions"]["launch"],
            {"nodes": 2, "ranks_per_node": 1, "cpus_per_rank": 2, "mpi": "pmix"},
        )
        self.assertEqual(attempt["request"]["launcher"]["executable"], str(self.bin / "srun"))
        reports = attempt["result"]["ranks"]
        self.assertEqual(
            [(r["rank"], r["node"], r["step_id"]) for r in reports],
            [(0, "node0", "0"), (1, "node1", "0")],
        )
        self.assertEqual(
            reports[0]["variables"],
            [
                "PMIX_NAMESPACE",
                "PMI_RANK",
                "SLURM_JOB_ID",
                "SLURM_LOCALID",
                "SLURM_PROCID",
                "SLURM_STEP_ID",
            ],
        )

        published = self.cli("publish", self.spool)
        self.assertEqual(published["submission"], saved["submission"])
        node = published["nodes"]["solve"]
        for name in ("rank0", "rank1"):
            text = cli_process(self.project, "read", node["outputs"][name]).stdout
            seen = json.loads(text)
            self.assertEqual((seen["threads"], seen["input"]), ("2", "shared input"))
            self.assertNotIn("SECRET_TOKEN", seen["variables"])
            self.assertNotIn("LD_PRELOAD", seen["variables"])
            self.assertNotIn("SLURMD_NODENAME", seen["variables"])
            self.assertIn("PMI_RANK", seen["variables"])
        execution = Store(self.project).get(node["execution"])
        self.assertEqual([r["node"] for r in execution["ranks"]], ["node0", "node1"])
        self.spool.rename(self.root / "no-spool")
        with patch("subprocess.Popen", side_effect=AssertionError("process on inspection")):
            self.assertEqual(self.cli("inspect", published["id"]), published)

    def test_missing_rank_report_is_not_success(self):
        self.config["tasks"][0]["step"]["outputs"] = ["rank0"]
        (self.bin / "skip-rank").write_text("")
        _, report = self.submit()
        self.assertEqual(report["status"], "failed")
        task = self.cli("collect", self.spool)["tasks"]["solve"]
        execution = task["attempts"][0]["result"]["execution"]
        self.assertEqual(execution["status"], "output_error")
        self.assertIn("rank reports", execution["error"])
        self.cli("publish", self.spool)

    def test_timeout_cancels_the_step(self):
        (self.src / "sleep").write_text("")
        step = self.config["tasks"][0]["step"]
        step.update(files=["input", "sleep"], timeout=2)
        _, report = self.submit()
        self.assertEqual(report["status"], "failed")
        cancelled = (self.bin / "scancel.calls").read_text().split()
        self.assertEqual(cancelled, ["--quiet", "412.0"])


class Validation(unittest.TestCase):
    def classes(self):
        return [WorkerClass("one", 4, 1024), WorkerClass("pair", 4, 1024, nodes=2)]

    def check(self, resources):
        task = Task("t", {"name": "s", "argv": ["/bin/true"]}, resources)
        spec.check_task(task, {}, Policy(), self.classes(), expandable=False)

    def test_node_count_must_match_a_class_exactly(self):
        self.check(Resources(nodes=2, cores=4))
        self.check(Resources(cores=4))
        with self.assertRaisesRegex(Error, "fits no worker class"):
            self.check(Resources(nodes=3))
        for bad in (Resources(nodes=2, gpu=1), Resources(nodes=2, host="a")):
            with self.subTest(bad=bad), self.assertRaisesRegex(Error, "Multi-node"):
                self.check(bad)

    def test_gpu_multi_node_class_and_mpi_names_are_rejected(self):
        args = {
            "max_allocations": None,
            "failure_mode": "fail_fast",
            "max_tasks": 10,
            "max_attempts": 1,
            "policy": Policy(),
            "partitions": {},
            "slurm_memory": "per_node",
            "lease_seconds": 60,
            "idle_seconds": 60,
            "starvation_seconds": 60,
        }
        with self.assertRaisesRegex(Error, "CPU-only"):
            spec.config("s", "r", [WorkerClass("g", 4, 1024, gpu=1, nodes=2)], 1, **args)
        with self.assertRaisesRegex(Error, "slurm_mpi"):
            spec.config("s", "r", self.classes(), 1, slurm_mpi="pmix --export=ALL", **args)
        plan = spec.config("s", "r", self.classes(), 1, slurm_mpi="pmi2", **args)
        self.assertEqual(plan["slurm_mpi"], "pmi2")

    def test_scheduler_keeps_node_counts_apart(self):
        task = scheduling.TaskView("t", "k", 1, 1, 64, 0, False, (), 0.0, nodes=2)
        one, pair = self.classes()
        self.assertFalse(scheduling.fits_class(task, one))
        self.assertTrue(scheduling.fits_class(task, pair))
        slot = scheduling.SlotView(0, "one", (4, 1024, 0), (4, 1024, 0), True, 100)
        state = scheduling.State(
            0.0, {"t": task}, {0: slot}, {}, {}, 2, 1, classes={"one": one, "pair": pair}
        )
        decision = scheduling.decide(state)
        self.assertEqual(decision.starts, ())
        self.assertEqual(decision.launch, ("pair",))


class RankReports(unittest.TestCase):
    def row(self, rank, **change):
        return {
            "rank": rank,
            "node": f"n{rank}",
            "local_id": 0,
            "job_id": 7,
            "step_id": "3",
            "affinity": [0, 1],
            "variables": ["SLURM_PROCID"],
            **change,
        }

    def test_complete_requires_one_rank_on_each_distinct_node(self):
        good = [self.row(0), self.row(1)]
        for row in good:
            ranks.check_report(row)
        self.assertIsNone(ranks.complete(good, 2, 7))
        for bad in (
            [self.row(0)],
            [self.row(0), self.row(1, node="n0")],
            [self.row(0), self.row(1, job_id=8)],
            [self.row(0), self.row(1, step_id="4")],
            [self.row(0), self.row(1, error="executable changed")],
        ):
            with self.subTest(bad=bad):
                self.assertIsNotNone(ranks.complete(bad, 2, 7))
        with self.assertRaises(Error):
            ranks.check_report(self.row(0, variables=["SECRET_TOKEN"]))

    def test_step_arguments_follow_memory_mode(self):
        launcher = {"executable": "/usr/bin/srun"}
        cond = ranks.launch(3, 4, None)
        args = ranks.step_arguments(launcher, Path("/pool/steps/x"), cond, 1001, "per_cpu")
        self.assertIn("--mem-per-cpu=251M", args)
        self.assertFalse(any(a.startswith("--mpi") for a in args))
        self.assertEqual(args[-1], "/pool/steps/x")
        self.assertEqual(shlex.split(shlex.join(args)), args)

    def test_srun_environment_keeps_only_job_identity(self):
        env = ranks.srun_environment(
            {"SLURM_JOB_ID": "1", "SLURM_MEM_PER_CPU": "9", "HOME": "/h", "SLURM_CONF": "/c"}
        )
        self.assertEqual(
            env, {"LC_ALL": "C", "PATH": "/usr/bin:/bin", "SLURM_JOB_ID": "1", "SLURM_CONF": "/c"}
        )


if __name__ == "__main__":
    unittest.main()

"""Multi-node pool workers with a fake Slurm that starts each rank as a local process."""

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import capture
from praxic_evidence.engines import scheduling
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Pool, Resources, Task, WorkerClass, ranks, spec
from praxic_evidence.pool.journal import Lease
from praxic_evidence.store import Error, Store, canonical
from tests.cli import cli_process, run_cli
from tests.fake_slurm import command, install

# --export=NONE: each rank sees only what slurmstepd and the MPI plugin provide.
# Each call is a new step with its own block of CPUs, bound like task/affinity.
_SRUN = """
import fcntl, json, os, subprocess, sys, time
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
split = next(i for i, a in enumerate(args) if not a.startswith('--'))
options = dict(a[2:].split('=', 1) if '=' in a else (a[2:], True) for a in args[:split])
command = args[split:]
with (here / 'srun.calls').open('a') as f:
    print(json.dumps({'options': options, 'command': command, 'env': sorted(os.environ)}), file=f)
(here / 'srun.pid').write_text(str(os.getpid()))
assert options['export'] == 'NONE' and options['exclusive'] is True
with (here / 'steps').open('a+') as f:
    fcntl.flock(f, fcntl.LOCK_EX)
    f.seek(0)
    step = len(f.read())
    f.write('x')
cores = int(options['cpus-per-task']) + (here / 'wide').exists()
# The payload binds srun to its claim. Slurm places ranks from the whole node.
available = json.loads((here / 'node-cpus').read_text())
block = 0 if (here / 'overlap').exists() else step
cpus = {available[(block * cores + i) % len(available)] for i in range(cores)}
ranks = int(options['ntasks'])
skip = (here / 'skip-rank').exists()
mutate = here / 'mutate'
procs = []
for rank in range(ranks):
    if skip and rank:
        continue
    if rank and mutate.exists():
        # Rank 1 runs on a node where a probed library differs.
        report = Path(options['chdir']) / 'ranks' / '0'
        for _ in range(3000):
            if report.exists():
                break
            time.sleep(0.01)
        Path(mutate.read_text()).write_text('another build')
    env = {
        'SLURM_JOB_ID': os.environ['SLURM_JOB_ID'],
        'SLURM_STEP_ID': str(step),
        'SLURM_PROCID': str(rank),
        'SLURM_LOCALID': '0',
        'SLURMD_NODENAME': f'node{rank}',
        'PMI_RANK': str(rank),
        'PMIX_NAMESPACE': 'slurm.pmix.412.0',
        'LD_PRELOAD': 'set by a site prolog',
    }
    procs.append(subprocess.Popen(
        command, env=env, cwd=options['chdir'], preexec_fn=lambda: os.sched_setaffinity(0, cpus)
    ))
(here / f'step-{step}').write_text(' '.join(str(p.pid) for p in procs))
raise SystemExit(max(p.wait() for p in procs))
"""

_SCANCEL = """
import os, signal, sys
from pathlib import Path
here = Path(__file__).parent
with (here / 'scancel.calls').open('a') as f:
    print(' '.join(sys.argv[1:]), file=f)
# Check the launcher's state before killing its children can make it exit.
try:
    pid = (here / 'srun.pid').read_text()
    alive = Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()[0] != 'Z'
except (FileNotFoundError, ProcessLookupError):
    alive = False
with (here / 'scancel.srun').open('a') as f:
    print('alive' if alive else 'ended', file=f)
if list((here.parent / 'shared' / 'steps').glob('*/command.json')):
    (here / 'command-present').touch()
if (here / 'slow-cancel').exists() and '--quiet' in sys.argv:
    import time
    with (here / 'timeline').open('a') as f:
        print('start', sys.argv[-1], file=f)
    time.sleep(2)
    with (here / 'timeline').open('a') as f:
        print('end', sys.argv[-1], file=f)
step = here / ('step-' + sys.argv[-1].partition('.')[2])
for pid in step.read_text().split() if step.exists() else ():
    try:
        os.kill(int(pid), signal.SIGKILL)
    except ProcessLookupError:
        pass
"""

_RANK = """
import json, os, time
from pathlib import Path
rank = os.environ['SLURM_PROCID']
Path('sleep').exists() and time.sleep(30)
Path('pause').exists() and time.sleep(1.5)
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
        install(self.bin, execute=True, srun=_SRUN, scancel=_SCANCEL)
        (self.bin / "node-cpus").write_text(json.dumps(sorted(os.sched_getaffinity(0))))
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
        reply = json.loads(proc.stdout)
        return reply["causes"][0] if code == 2 else reply["result"]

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

    def test_installed_worker_and_ranks_need_no_submitter_checkout(self):
        env = self.root / "compute"
        venv.EnvBuilder(symlinks=True, with_pip=False).create(env)
        python = str(env / "bin/python")
        site = subprocess.check_output(
            [python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
            text=True,
        ).strip()
        shutil.copytree(
            Path(ranks.__file__).resolve().parents[1],
            Path(site) / "praxic_evidence",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        self.config["classes"][0].update(python=python, installed=True)
        _, report = self.submit()
        self.assertEqual((report["reason"], report["status"]), ("complete", "succeeded"))
        worker = report["jobs"][0]["worker_command"]
        self.assertEqual(worker[:5], [python, "-I", "-B", "-m", "praxic_evidence"])
        self.assertNotIn(ranks._SOURCE, worker)
        (step,) = self.calls("srun")
        self.assertEqual(step["command"][0], python)
        self.assertNotIn("sys.path", step["command"][-2])
        published = self.cli("publish", self.spool)
        shutil.rmtree(env)
        self.assertEqual(self.cli("inspect", published["id"]), published)

    def test_step_can_use_more_than_the_class_average_memory_per_cpu(self):
        self.config["classes"][0].update(cores=4, memory=1000)
        self.config["tasks"][0]["resources"].update(cores=1, memory=512)
        self.config["slurm_memory"] = "per_cpu"
        _, report = self.submit()
        self.assertEqual(report["status"], "succeeded")
        (batch,) = self.calls("sbatch")
        self.assertIn("--mem-per-cpu=250M", batch)
        (step,) = self.calls("srun")
        self.assertEqual(step["options"]["mem"], "512M")
        self.assertNotIn("mem-per-cpu", step["options"])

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

    def test_rank_argument_too_long_is_diagnosed_without_retry(self):
        item = self.config["tasks"][0]
        item["repeatable"] = True
        item["step"]["argv"].append("x" * (32 * os.sysconf("SC_PAGE_SIZE")))
        _, report = self.submit()
        self.assertEqual(report["status"], "failed")
        (attempt,) = self.cli("collect", self.spool)["tasks"]["solve"]["attempts"]
        execution = attempt["result"]["execution"]
        self.assertEqual(execution["status"], "failed")
        self.assertIn(b"E2BIG", (self.spool / "blobs" / execution["stderr_blob"]).read_bytes())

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
        # A late rank must see a withdrawn command before srun is killed.
        self.assertFalse((self.bin / "command-present").exists())
        self.assertEqual((self.bin / "scancel.srun").read_text().split(), ["alive"])
        self.assertEqual(list((self.spool / "steps").iterdir()), [])

    def test_rank_cpu_count_must_equal_cpus_per_rank(self):
        (self.bin / "wide").write_text("")
        _, report = self.submit()
        self.assertEqual(report["status"], "failed")
        task = self.cli("collect", self.spool)["tasks"]["solve"]
        execution = task["attempts"][0]["result"]["execution"]
        self.assertEqual(execution["status"], "output_error")
        self.assertEqual(execution["error"], "rank 0 on node0 ran on 3 CPUs, not 2")
        self.cli("publish", self.spool)

    def concurrent(self, *, overlap):
        """Two two-node steps of 2 CPUs per node share one worker of 4 CPUs per node."""
        (self.src / "pause").write_text("")
        if overlap:
            (self.bin / "overlap").write_text("")
        self.config["classes"][0]["cores"] = 4
        task = self.config["tasks"][0]
        task["step"]["files"] = ["input", "pause"]
        twin = json.loads(json.dumps(task))
        twin["id"], twin["step"]["name"] = "twin", "twin"
        self.config["tasks"].append(twin)
        _, report = self.submit()
        tasks = self.cli("collect", self.spool)["tasks"]
        runs = {name: tasks[name]["attempts"][0]["result"] for name in ("solve", "twin")}
        windows = [r["step_window"] for r in runs.values()]
        self.assertTrue(windows[0][0] < windows[1][1] and windows[1][0] < windows[0][1])
        published = self.cli("publish", self.spool)
        self.spool.rename(self.root / "no-spool")
        self.assertEqual(self.cli("inspect", published["id"]), published)
        return report, runs

    def test_concurrent_steps_on_disjoint_cpus_both_succeed(self):
        report, runs = self.concurrent(overlap=False)
        self.assertEqual(report["status"], "succeeded")
        cpus = [set(r["ranks"][0]["affinity"]) for r in runs.values()]
        self.assertFalse(cpus[0] & cpus[1])

    def test_concurrent_steps_that_share_cpus_refuse_the_later_result(self):
        report, runs = self.concurrent(overlap=True)
        self.assertEqual(report["status"], "failed")
        statuses = sorted(r["execution"]["status"] for r in runs.values())
        self.assertEqual(statuses, ["output_error", "succeeded"])
        (refused,) = (r for r in runs.values() if r["execution"]["status"] == "output_error")
        self.assertIn("shared CPUs [", refused["execution"]["error"])
        self.assertEqual(refused["execution"]["outputs"], {})

    def observe(self, *, match):
        library = self.root / "lib" / "libx.so"
        library.parent.mkdir()
        library.write_text("one build")
        self.config["tasks"][0]["probes"] = {"libraries": {"libx": str(library)}}
        self.config["policy"] = {
            "record": ["architecture", "libraries"],
            "reuse": {"solve": {"mode": "content", "match": ["libraries.libx"] if match else []}},
        }
        (self.bin / "mutate").write_text(str(library))
        _, report = self.submit()
        attempt = self.cli("collect", self.spool)["tasks"]["solve"]["attempts"][0]
        published = self.cli("publish", self.spool)
        self.spool.rename(self.root / "no-spool")
        self.assertEqual(self.cli("inspect", published["id"]), published)
        return report, attempt

    def test_rank_observation_that_differs_on_a_matched_field_refuses_the_result(self):
        report, attempt = self.observe(match=True)
        self.assertEqual(report["status"], "failed")
        execution = attempt["result"]["execution"]
        self.assertEqual(execution["status"], "output_error")
        self.assertEqual(execution["error"], "rank 1 on node1 observed a different libraries.libx")
        observed = [r["observed"] for r in attempt["result"]["ranks"]]
        self.assertEqual(attempt["request"]["observed"]["libraries"], observed[0]["libraries"])
        self.assertNotEqual(observed[0]["libraries"], observed[1]["libraries"])

    def test_rank_observations_are_recorded_beside_the_batch_host(self):
        report, attempt = self.observe(match=False)
        self.assertEqual(report["status"], "succeeded")
        observed = [r["observed"] for r in attempt["result"]["ranks"]]
        self.assertEqual({o["architecture"] for o in observed}, {os.uname().machine})
        # An unmatched difference is evidence, not a reason to refuse the result.
        self.assertNotEqual(observed[0]["libraries"], observed[1]["libraries"])
        self.assertEqual(attempt["request"]["observed"]["libraries"], observed[0]["libraries"])

    def test_forced_cancel_cancels_the_step_before_srun_is_killed(self):
        (self.src / "sleep").write_text("")
        self.config["tasks"][0]["step"]["files"] = ["input", "sleep"]

        def cancel():
            for _ in range(3000):
                if len(list(self.spool.glob("steps/*/ranks/[01]"))) == 2:
                    break
                time.sleep(0.01)
            Pool(self.spool).cancel(reason="stop the solver", force=True)

        thread = threading.Thread(target=cancel)
        thread.start()
        started = time.monotonic()
        _, report = self.submit()
        thread.join()
        self.assertLess(time.monotonic() - started, 25)
        # An interrupted command that is not repeatable has an uncertain outcome.
        self.assertEqual(report["status"], "unknown_outcome")
        calls = (self.bin / "scancel.calls").read_text().splitlines()
        self.assertEqual(calls.count("--quiet 412.0"), 1)
        # The wrapper's stop hook cancelled the step while srun was still running.
        states = (self.bin / "scancel.srun").read_text().split()
        self.assertEqual(states[calls.index("--quiet 412.0")], "alive")
        self.assertEqual(list((self.spool / "steps").iterdir()), [])
        execution = self.cli("collect", self.spool)["tasks"]["solve"]["attempts"][0]["result"]
        self.assertEqual(execution["execution"]["status"], "interrupted")
        self.assertEqual([r["step_id"] for r in execution["ranks"]], ["0", "0"])

    @unittest.skipUnless(len(os.sched_getaffinity(0)) >= 4, "needs four CPUs")
    def test_worker_heartbeats_while_two_slow_step_cancellations_overlap(self):
        (self.src / "sleep").touch()
        (self.bin / "slow-cancel").touch()
        self.config["lease_seconds"] = 1
        self.config["classes"][0]["cores"] = 4
        first = self.config["tasks"][0]
        first["step"]["files"] = ["input", "sleep"]
        second = json.loads(json.dumps(first))
        second["id"], second["step"]["name"] = "twin", "twin"
        self.config["tasks"].append(second)

        def generation():
            (worker,) = (self.spool / "leases").iterdir()
            return Lease(Pool(self.spool), worker.name).generation()

        before = None

        def cancel():
            nonlocal before
            for _ in range(1500):
                if len(list(self.spool.glob("steps/*/ranks/[01]"))) == 4:
                    break
                time.sleep(0.01)
            before = generation()
            Pool(self.spool).cancel(reason="stop both steps", force=True)

        thread = threading.Thread(target=cancel)
        thread.start()
        _, report = self.submit()
        thread.join()
        self.assertEqual(report["status"], "unknown_outcome")
        timeline = (self.bin / "timeline").read_text().splitlines()
        self.assertEqual([line.split()[0] for line in timeline], ["start", "start", "end", "end"])
        ops = [e["op"] for e in Pool(self.spool)._read().history]
        self.assertNotIn("heartbeat", ops)
        self.assertIsNotNone(before)
        self.assertGreaterEqual(generation() - before, 2)
        self.assertEqual(list((self.spool / "steps").iterdir()), [])

    def test_worker_cancels_the_step_of_a_killed_wrapper(self):
        (self.src / "sleep").write_text("")
        self.config["tasks"][0]["step"]["files"] = ["input", "sleep"]

        def kill():
            for _ in range(3000):
                if len(list(self.spool.glob("steps/*/ranks/[01]"))) == 2:
                    break
                time.sleep(0.01)
            srun = (self.bin / "srun.pid").read_text()
            stat = Path(f"/proc/{srun}/stat").read_text()
            wrapper = int(stat.rpartition(")")[2].split()[1])
            os.kill(wrapper, signal.SIGKILL)

        thread = threading.Thread(target=kill)
        thread.start()
        started = time.monotonic()
        _, report = self.submit()
        thread.join()
        self.assertLess(time.monotonic() - started, 25)
        self.assertEqual(report["status"], "unknown_outcome")
        self.assertEqual((self.bin / "scancel.calls").read_text().split(), ["--quiet", "412.0"])
        self.assertEqual(list((self.spool / "steps").iterdir()), [])
        attempt = self.cli("collect", self.spool)["tasks"]["solve"]["attempts"][0]
        self.assertEqual((attempt["status"], attempt["result"]), ("lost", None))


class Shim(unittest.TestCase):
    def test_withdrawn_command_never_starts_after_the_report(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "ranks").mkdir()
        marker = folder / "ran"
        target, sha = capture._executable("/bin/sh")
        data = {
            "argv": ["/bin/sh", "-c", f"touch {marker}"],
            "executable": "/bin/sh",
            "executable_digest": sha,
            "executable_target": target,
            "environment": {"PATH": "/usr/bin:/bin"},
            "cwd": str(folder),
            "observe": {"names": [], "probes": {}},
        }
        (folder / "command.json").write_bytes(canonical(data))
        # The payload withdraws the command just as this rank writes its report.
        script = (
            "import os, sys; sys.path.insert(0, sys.argv.pop(1))\n"
            "from praxic_evidence.pool import ranks\n"
            "write = ranks.canonical\n"
            "def withdraw(row):\n"
            "    os.unlink(os.path.join(sys.argv[1], 'command.json'))\n"
            "    return write(row)\n"
            "ranks.canonical = withdraw\n"
            "ranks.entry()\n"
        )
        env = {"SLURM_PROCID": "0", "SLURM_JOB_ID": "7", "SLURM_STEP_ID": "3", "PATH": "/bin"}
        root = str(Path(__file__).resolve().parents[1])
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script, root, str(folder)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 127, proc.stderr)
        self.assertIn("withdrawn", proc.stderr)
        self.assertEqual(json.loads((folder / "ranks" / "0").read_text())["step_id"], "3")
        self.assertFalse(marker.exists())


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
        launch = ranks.launch(2, 2, None)
        for row in good:
            ranks.check_report(row)
        self.assertIsNone(ranks.complete(good, launch, 7))
        for bad in (
            [self.row(0)],
            [self.row(0), self.row(1, node="n0")],
            [self.row(0), self.row(1, job_id=8)],
            [self.row(0), self.row(1, step_id="4")],
            [self.row(0), self.row(1, error="executable changed")],
            [self.row(0), self.row(1, affinity=[0, 1, 2])],
            [self.row(0), self.row(1, affinity=[5])],
        ):
            with self.subTest(bad=bad):
                self.assertIsNotNone(ranks.complete(bad, launch, 7))
        for bad in (
            self.row(0, variables=["SECRET_TOKEN"]),
            self.row(0, step_id="batch"),
            self.row(0, step_id="4294967294"),
            self.row(0, step_id="1 --signal=KILL"),
            self.row(0, job_id=0),
        ):
            with self.subTest(bad=bad), self.assertRaises(Error):
                ranks.check_report(bad)

    def test_rank_observations_must_agree_on_matched_fields(self):
        same = {"libraries": {"libx": "a" * 64}, "architecture": "x86_64"}
        other = {"libraries": {"libx": "b" * 64}, "architecture": "x86_64"}
        launch = ranks.launch(2, 2, None)
        names = ["architecture", "libraries"]
        rows = [self.row(0, observed=same), self.row(1, observed=other)]
        # Recorded but not matched: the difference stays visible in the reports.
        self.assertIsNone(ranks.complete(rows, launch, 7, names, {"architecture": "x86_64"}))
        problem = ranks.complete(rows, launch, 7, names, {"libraries.libx": "a" * 64})
        self.assertEqual(problem, "rank 1 on n1 observed a different libraries.libx")
        # A field the ranks cannot observe themselves is left to the batch host.
        self.assertIsNone(ranks.complete(rows, launch, 7, names, {"hostname": "n0"}))
        # hwloc compares the node, not each rank's own CPU binding.
        topology = {"version": "2", "topology_digest": "t", "affinity": [0], "locality": {}}
        bound = [
            self.row(0, observed={"hwloc": topology}),
            self.row(1, observed={"hwloc": {**topology, "affinity": [4], "locality": {"x": 1}}}),
        ]
        for path in ("hwloc", "hwloc.affinity", "hwloc.topology_digest"):
            value = {"hwloc": topology}
            expected = ranks._get(value, path)
            self.assertIsNone(ranks.complete(bound, launch, 7, ["hwloc"], {path: expected}))
        changed = [bound[0], self.row(1, observed={"hwloc": {**topology, "version": "3"}})]
        self.assertIsNotNone(ranks.complete(changed, launch, 7, ["hwloc"], {"hwloc": topology}))
        self.assertIsNotNone(ranks.complete([self.row(0), self.row(1)], launch, 7, names))
        self.assertIsNotNone(ranks.complete(rows, launch, 7, ["libraries"]))

    def test_concurrent_steps_may_not_share_cpus_on_a_node(self):
        first = [self.row(0, step_id="1"), self.row(1, step_id="1")]
        second = [self.row(0, step_id="2", affinity=[2, 3]), self.row(1, step_id="2")]
        self.assertIsNone(ranks.overlap(second, [10, 20], first, [20, 30]))
        self.assertIsNone(ranks.overlap(second, [10, 20], first, [0, 10]))
        self.assertEqual(
            ranks.overlap(second, [10, 20], first, [15, 30]),
            "rank 1 on n1 shared CPUs [0, 1] with a concurrent step",
        )
        moved = [self.row(0, step_id="2", affinity=[2, 3]), self.row(1, step_id="2", node="n9")]
        self.assertIsNone(ranks.overlap(moved, [10, 20], first, [15, 30]))
        self.assertIn("reused job step", ranks.overlap(first, [10, 20], first, [15, 30]))

    def test_release_cancels_only_valid_steps_of_the_job_and_removes_the_folder(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tool = root / "bin" / "scancel"
        tool.parent.mkdir()
        command(tool, _SCANCEL)
        launcher = {"executable": str(root / "bin" / "srun")}
        folder = ranks.step_folder(root / "pool", "a" * 32)
        (folder / "ranks").mkdir(parents=True)
        (folder / "command.json").write_text("{}")
        for rank, row in enumerate(
            (self.row(0, step_id="5"), self.row(1, step_id="5"), self.row(2, job_id=8))
        ):
            (folder / "ranks" / str(rank)).write_bytes(canonical(row))
        (folder / "ranks" / "3").write_text('{"step_id": "batch"}')
        self.assertTrue(ranks.release(folder, launcher, 7, 4, {}))
        self.assertEqual((root / "bin" / "scancel.calls").read_text().split(), ["--quiet", "7.5"])
        self.assertFalse(folder.exists())
        self.assertFalse(ranks.release(folder, launcher, 7, 4, {}))
        with self.assertRaises(Error):
            ranks.step_folder(root, "../" + "a" * 29)

    def test_failed_step_cancellation_preserves_the_report_until_retry(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        command(root / "scancel", _SCANCEL)
        launcher = {"executable": str(root / "srun")}
        folder = ranks.step_folder(root, "a" * 32)
        (folder / "ranks").mkdir(parents=True)
        (folder / "command.json").write_text("{}")
        report = folder / "ranks" / "0"
        report.write_bytes(canonical(self.row(0, step_id="5")))
        args = folder, launcher, 7, 1, {}
        for failure in (subprocess.TimeoutExpired("scancel", 15), OSError("no controller")):
            with patch.object(subprocess, "run", side_effect=failure):
                self.assertFalse(ranks.release(*args))
            self.assertFalse((folder / "command.json").exists())
            self.assertTrue(report.exists())
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
            self.assertFalse(ranks.release(*args))
        self.assertTrue(report.exists())
        self.assertTrue(ranks.release(*args, clusters=["--clusters=producer"]))
        self.assertEqual(
            (root / "scancel.calls").read_text().split(), ["--clusters=producer", "--quiet", "7.5"]
        )
        self.assertFalse(folder.exists())

    def test_step_arguments_reserve_exact_per_node_memory(self):
        launcher = {"executable": "/usr/bin/srun"}
        cond = ranks.launch(3, 4, None)
        args = ranks.step_arguments(launcher, Path("/pool/steps/x"), cond, 1001)
        self.assertIn("--mem=1001M", args)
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

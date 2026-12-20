"""Small Slurm command doubles shared by controller and batch execution tests."""

import sys


def command(path, body):
    path.write_text(f"#!{sys.executable}\n" + body)
    path.chmod(0o700)


def install(root, *, execute, **commands):
    """Run batch scripts synchronously or leave jobs for the test to control."""
    command(root / "sbatch", _EXECUTE if execute else _RECORD)
    command(root / "sacct", _SACCT)
    for name, body in commands.items():
        command(root / name, body)


_EXECUTE = """
import json, os, subprocess, sys
from pathlib import Path

here = Path(__file__).parent
options = dict(arg.split('=', 1) for arg in sys.argv[1:] if '=' in arg)
calls = here / 'sbatch.calls'
with calls.open('a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
job = str(411 + len(calls.read_text().splitlines()))
name = options['--job-name']
if os.environ.get('HOLD'):
    state = 'PENDING'
else:
    root = Path(options['--chdir'])
    log = root / options['--output'].replace('%j', job)
    env = dict(os.environ, SLURM_JOB_ID=job, SLURM_JOB_NAME=name,
               SLURM_JOB_NUM_NODES=options['--nodes'], SLURM_NTASKS=options['--ntasks'],
               SLURM_CPUS_PER_TASK=options['--cpus-per-task'],
               SLURM_EXPORT_ENV='ALL', SECRET_TOKEN='inherited from the login shell')
    assert ('--mem' in options) != ('--mem-per-cpu' in options)
    for flag, key in [('--mem', 'SLURM_MEM_PER_NODE'), ('--mem-per-cpu', 'SLURM_MEM_PER_CPU')]:
        env.pop(key, None)
        if flag in options:
            env[key] = options[flag].removesuffix('M')
    with log.open('x') as out:
        subprocess.run(['/bin/sh'], input=sys.stdin.read(), text=True, env=env, cwd=root,
                       stdout=out, stderr=subprocess.STDOUT, timeout=60, check=True)
    state = 'COMPLETED'
with (here / 'queue').open('a') as f:
    print(f'{job}|{name}|{state}|0:0', file=f)
print(job)
"""

_RECORD = """
import json, os, sys
from pathlib import Path

root = Path(__file__).parent
intent = json.loads((root / 'slurm/jobs.json').read_text())['jobs'][-1]
args = sys.argv[1:]
assert intent['state'] == 'UNKNOWN' and intent['job_id'] is None
assert '--job-name=' + intent['name'] in args
assert not any(k.startswith('SBATCH_') for k in os.environ)
with (root / 'calls').open('a') as f:
    print(json.dumps([args, sys.stdin.read()]), file=f)
if os.environ.get('REJECT'):
    raise SystemExit(1)
ident = len((root / 'calls').read_text().splitlines()) + 100
with (root / 'queue').open('a') as f:
    print(f"{ident}|{intent['name']}|RUNNING|0:0", file=f)
print('?' if os.environ.get('LOSE_ID') else str(ident) + os.environ.get('SUFFIX', ';cluster'))
"""

_SACCT = """
import os, sys
from pathlib import Path

root = Path(__file__).parent
with (root / 'lookups').open('a') as f:
    print(' '.join(sys.argv[1:]), file=f)
if os.environ.get('BROKEN'):
    raise SystemExit(1)
if (root / 'queue').exists():
    data = (root / 'queue').read_text()
    if os.environ.get('FINISH'):
        data = data.replace('RUNNING', 'COMPLETED')
    print(data)
"""


class Pool:
    def __init__(self, path):
        self.directory = path
        self.submission = "a" * 64
        self.manifest = {
            "allocation_limit": 2,
            "max_allocations": 4,
            "classes": {
                "cpu": {"cores": 2, "memory": 8192, "walltime": 7200, "gpu": 0},
                "gpu": {"cores": 8, "memory": 65536, "walltime": 601, "gpu": 2},
            },
            "partitions": {"gpu": "accelerated"},
        }
        self.done = False
        self.workers = {}
        self.pending = []
        self.finished = set()

    def journal(self):
        return self

    def refresh(self, *, check=False):
        self.complete, self.stopped = self.done, False
        return self

    def status(self, *, _journal=None):
        return {
            "complete": self.done,
            "workers": self.workers,
            "status": "succeeded" if self.done else "running",
        }

    def recover(self, *, finished_jobs, _journal=None):
        self.finished = finished_jobs
        for worker in self.workers.values():
            if (worker["slurm"] or {}).get("job_id") in finished_jobs and worker["state"] in (
                "active",
                "draining",
            ):
                worker["state"] = "lost"

    def plan(self, *, pending, _journal=None):
        self.pending = pending
        # The submitter must enforce hard budgets even on optimistic retirements.
        return {"launch": ["cpu", "gpu", "cpu"], "retire": list(self.workers)}

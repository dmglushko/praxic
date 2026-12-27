"""Start workers through Slurm. Everything else is the same as on one machine."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from ..store import Error, dumps
from . import engine

_MARGIN = 60  # seconds to hand back unfinished commands before Slurm ends the job
_DEFAULT_MIB_PER_CPU = 2048


def _call(*argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise Error(f"{argv[0]} is not installed here") from None
    except subprocess.TimeoutExpired:
        raise Error(f"{argv[0]} did not answer") from None
    if done.returncode:
        raise Error(f"{argv[0]} failed: {done.stderr.strip() or done.returncode}")
    return done.stdout


def submit(
    batch, *, jobs=1, minutes=60, cores=None, memory=None, gpus=None, nodes=None,
    partition=None, account=None, qos=None, constraint=None, python=None, extra=(),
):
    """Queue ``jobs`` equal workers and return their Slurm IDs.

    ``memory`` is in MiB per node. By default a job is as large as the largest
    operation, with 2048 MiB per CPU if no memory was requested. ``extra``
    passes further sbatch options. ``python`` is the interpreter on the nodes.
    """
    needs = [t["resources"] for t in engine.load(batch)["tasks"].values()]
    size = {}
    for key, given in (("cores", cores), ("memory", memory), ("gpus", gpus), ("nodes", nodes)):
        amounts = [n[key] * (n["ranks"] if key == "cores" else 1) for n in needs]
        size[key] = max(amounts) if given is None else given
        if size[key] < max(amounts):
            raise Error(f"An operation needs {max(amounts)} {key}, more than the {given} requested")
    if len({n["nodes"] > 1 for n in needs}) > 1:
        raise Error("Submit operations on several nodes separately from the others")
    if minutes < 2 or jobs < 1:
        raise Error("Request at least one job of two minutes")
    worker = [
        python or sys.executable, "-m", "praxic.workers", str(batch),
        "--cores", str(size["cores"]), "--nodes", str(size["nodes"]),
        "--walltime", str(minutes * 60 - _MARGIN),
    ]
    options = [
        f"--job-name=praxic-{Path(batch).name}",
        f"--output={batch}/logs/slurm-%j",
        f"--nodes={size['nodes']}",
        f"--cpus-per-task={size['cores']}",
        f"--time={minutes}",
        "--signal=B:USR1@30",
    ]
    supplied = {flag.partition("=")[0] for flag in extra}
    if not supplied.intersection({"--ntasks", "-n"}):
        options.append(f"--ntasks={size['nodes']}")
    if supplied.intersection({"--mem", "--mem-per-cpu", "--mem-per-gpu"}):
        if size["memory"]:
            raise Error("Use --memory or -r memory alone. Remove the extra Slurm memory option")
    else:
        # Slurm rounds the allocation up. Keep the requested limit for scheduling commands.
        budget = size["memory"] or _DEFAULT_MIB_PER_CPU * size["cores"]
        per_cpu = (budget + size["cores"] - 1) // size["cores"]
        options.append(f"--mem-per-cpu={per_cpu}M")
        worker += ["--memory", str(budget)]
    if size["gpus"]:
        options.append(f"--gpus-per-node={size['gpus']}")
        worker += ["--gpus", str(size["gpus"])]
    for key, value in (
        ("partition", partition), ("account", account), ("qos", qos), ("constraint", constraint)
    ):
        if value:
            options.append(f"--{key}={value}")
    source = Path(__file__).resolve().parents[2]
    script = Path(batch) / "job.sh"
    script.write_text(
        f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(source))}\nexec {shlex.join(worker)}\n"
    )
    known = jobs_of(batch)
    for _ in range(jobs):
        reply = _call("sbatch", "--parsable", *options, *extra, str(script))
        known.append(reply.strip().partition(";")[0])
        # Save after each one, so an interruption cannot lose a job.
        temp = Path(batch) / ".jobs"
        temp.write_text(dumps(known))
        os.replace(temp, Path(batch) / "jobs.json")
    return known


def jobs_of(batch):
    path = Path(batch) / "jobs.json"
    return json.loads(path.read_text()) if path.exists() else []


def live(batch):
    """{job: state} of the jobs that Slurm still lists as unfinished."""
    known = jobs_of(batch)
    if not known:
        return {}
    listed = _call("squeue", "--me", "--noheader", "--format=%i %T")
    rows = dict(line.split(None, 1) for line in listed.splitlines() if line.strip())
    return {j: rows[j] for j in known if j in rows}


def cancel(batch):
    if known := live(batch):
        _call("scancel", *known)

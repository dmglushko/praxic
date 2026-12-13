"""Render editable Slurm scripts without inspecting the machine or submitting jobs."""

from __future__ import annotations

import re
from pathlib import Path
from shlex import join, quote

from .resources import time_seconds


def _check(name: str, value: str, pattern: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"invalid {name}: {value!r}")


def render_slurm(
    script: str | Path, *, work_dir: str | Path, cache_dir: str | Path,
    run_id: str, workers: int, cpus: int, mem: str, time: str,
    gpus: int = 0, account: str | None = None, partition: str | None = None,
    python: str = "python3",
) -> dict[str, str]:
    """Return filename -> Bash source for one homogeneous pool.

    Relative script and cache paths use the absolute work_dir. Callers
    resolve machine defaults before rendering. No files are read or written.
    """
    for name, value in (("workers", workers), ("cpus", cpus), ("gpus", gpus)):
        if type(value) is not int or value < (0 if name == "gpus" else 1):
            raise ValueError(f"invalid {name}: {value!r}")
    _check("mem", mem, r"[1-9][0-9]*[KMGT]?")
    _check("time", time, r"[0-9:-]+")
    if time_seconds(time) <= 0:
        raise ValueError("time must be positive")
    _check("run_id", run_id, r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
    options = ["--parsable", "--nodes=1", "--ntasks=1", f"--time={time}", f"--mem={mem}"]
    for name, value in (("account", account), ("partition", partition)):
        if value is not None:
            _check(name, value, r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
            options.append(f"--{name}={value}")

    for name, path in (("work_dir", work_dir), ("script", script), ("cache_dir", cache_dir)):
        _check(name, str(path), r"[^\x00\r\n]+")
    root = Path(work_dir)
    if not root.is_absolute():
        raise ValueError("work_dir must be absolute")
    _check("python", python, r"[^-\x00\r\n][^\x00\r\n]*")
    command = join([python, str(root / script)])
    header = "#!/bin/bash\nset -euo pipefail\n"
    setup = f"""export PRAXIC_CACHE_DIR={quote(str(root / cache_dir))}
cd -- {quote(str(root))}
"""
    spec = str(workers) + (f"@{partition}" if partition else "") + f":cpus={cpus},mem={mem},gpus={gpus}"
    worker_options = [f"--cpus-per-task={cpus}"]
    if gpus:
        worker_options.append(f"--gpus={gpus}")

    worker = header + setup + f"exec srun --cpus-per-task={cpus} {command} --pool-worker {run_id} --time-limit {time}\n"
    collect = header + setup + f'exec {command} --pool-collect {run_id} --out "${{1:?missing results path}}"\n'
    launcher = header + f"""here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
{setup}
# Review allocation and site options before invoking submit.
common=({join(options)})
submit_job() {{
    local reply
    reply=$(sbatch "${{common[@]}}" "$@") || {{
        echo "sbatch failed. Check the queue before retrying." >&2
        return 1
    }}
    if [[ $reply =~ ^([1-9][0-9]*)(\\;[A-Za-z0-9_.-]+)?$ ]]; then
        echo "${{BASH_REMATCH[1]}}"
    else
        echo "Unexpected sbatch response. Check the queue before retrying: $reply" >&2
        return 1
    fi
}}

case "${{1:-}}" in
    submit)
        plan=$(exec {command} --pool-plan {run_id} --workers {spec} --worker-cpus {cpus} --worker-mem {mem}) || {{
            printf '%s\\n' "$plan" >&2
            exit 1
        }}
        ;;
    resume)  # Only after all previous jobs have stopped.
        plan=$(exec {command} --pool-resume {run_id})
        ;;
    status)
        exec {command} --pool-status {run_id}
        ;;
    collect)  # Retry collection alone for a complete pool.
        ;;
    *)
        echo "Usage: $0 submit|status|resume|collect" >&2
        exit 2
        ;;
esac

cd -- "$here"
dependency=()
if [[ $1 != collect ]]; then
    printf '%s\\n' "$plan"
    # Praxic may cap the requested worker count after discovery.
    count=$(awk -F'|' '/^pool-class / {{print $2}}' <<< "$plan")
    if [[ ! $count =~ ^[1-9][0-9]*$ || ${{#count}} -gt {len(str(workers))} ]] || (( count > {workers} )); then
        echo "Expected one pool-class with a valid worker count. Check the plan." >&2
        exit 1
    fi
    array=$(submit_job {join(worker_options)} --array="1-$count" ./worker.sh)
    echo "Worker array $array"
    dependency=("--dependency=afterok:$array" --kill-on-invalid-dep=yes)
fi
job=$(submit_job --cpus-per-task=1 "${{dependency[@]}}" ./collect.sh "$here/results")
echo "Collection job $job"
"""
    return {"launch.sh": launcher, "worker.sh": worker, "collect.sh": collect}

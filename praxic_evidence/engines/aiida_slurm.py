"""One synchronous AiiDA Slurm job per calculation in local.py's offline fixture."""

import hashlib
import json
import os
import re
import runpy
import shutil
import socket
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

_RUN = Path("/run/praxic")
_BIN = _RUN / "root/usr/bin"


def require_fixture():
    """Reject other clusters, host clients and submissions from a batch job."""
    output = Path(os.environ.get("PRAXIC_SLURM_OUTPUT", ""))
    controller = output / "slurm/controller.conf"
    if (
        os.environ.get("PRAXIC_AIIDA_SLURM") != "fixture"
        or os.environ.get("SLURM_CONF") != str(_RUN / "slurm.conf")
        or "SLURM_JOB_ID" in os.environ
        or socket.gethostname() != "praxic"
        or socket.if_nameindex() != [(1, "lo")]
        or not output.is_absolute()
        or (_RUN / "streams").resolve() != output / "slurm"
        or not (_RUN / "slurm-job").is_file()
        or not controller.is_file()
        or "SLURM_VERSION = 25.11.4" not in controller.read_text().splitlines()
        or any(shutil.which(tool) != str(_BIN / tool) for tool in ("sbatch", "squeue", "scancel"))
    ):
        raise ValueError("PRAXIC_AIIDA_SLURM=fixture requires local.py --session")


def _digest(argv):
    return hashlib.sha256(json.dumps(argv, separators=(",", ":")).encode()).hexdigest()


def _worker():
    """Record the actual allocation, then replace this process with the exact worker."""
    command = json.loads(Path("command.json").read_bytes())
    argv = command["argv"]
    allocation = {
        "job_id": int(os.environ["SLURM_JOB_ID"]),
        "name": os.environ["SLURM_JOB_NAME"],
        "hostname": socket.gethostname(),
        "affinity": sorted(os.sched_getaffinity(0)),
        "argv_sha256": _digest(argv),
    }
    with Path("worker.json").open("x") as stream:
        json.dump(allocation, stream)
    os.chdir(command["cwd"])
    os.execv(argv[0], argv)


def _script(scheduler, directory, name):
    from aiida.common.datastructures import CodeRunMode
    from aiida.schedulers.datastructures import JobTemplate, JobTemplateCodeInfo

    template = JobTemplate()
    template.job_name = name
    template.queue_name = "local"
    template.job_resource = scheduler.create_job_resource(
        num_machines=1, num_mpiprocs_per_machine=1, num_cores_per_mpiproc=1
    )
    template.max_wallclock_seconds = 600
    template.rerunnable = False
    template.sched_output_path = str(directory / "stdout")
    template.sched_error_path = str(directory / "stderr")
    template.prepend_text = "unset LD_LIBRARY_PATH PRAXIC_AIIDA_SLURM\nexport PATH=/usr/bin:/bin"
    template.codes_run_mode = CodeRunMode.SERIAL
    template.codes_info = [
        JobTemplateCodeInfo(
            cmdline_params=[
                "exec",
                "/usr/bin/python3",
                "-IB",
                str(Path(__file__).resolve()),
                "--worker",
            ]
        )
    ]
    return scheduler.get_submit_script(template)


def _wait(scheduler, directory, job_id, name):
    from aiida.schedulers.datastructures import JobState

    # local.py mounts this read-only client even when examples are not installed.
    # Reuse its identity, signal and terminal-state checks without its submit path.
    client = runpy.run_path(str(_RUN / "slurm-job"))
    receipt = {"cluster": "praxic", "job_id": int(job_id), "name": name}
    deadline = time.monotonic() + 660
    while time.monotonic() < deadline:
        job = scheduler.get_jobs(jobs=[job_id], as_dict=True).get(job_id)
        if job is None or job.job_state in (JobState.DONE, JobState.UNDETERMINED):
            # AiiDA maps failures to DONE too. This fixture has no sacct database.
            raw = subprocess.check_output(
                [_BIN / "scontrol", "--json", "show", "job", job_id], timeout=15
            )
            result = client["summarize"](receipt, json.loads(raw))
            if client["finished"](result["job_state"]):
                (directory / "controller.json").write_bytes(raw)
                return result
        time.sleep(0.25)
    raise TimeoutError(f"Slurm job {job_id} did not finish")


def run_job(node, argv):
    """Submit once, retaining the native job identity even on worker failure."""
    require_fixture()
    from aiida import orm
    from aiida.engine import ExitCode, Process
    from aiida.schedulers import SchedulerError
    from aiida.schedulers.plugins.slurm import SlurmScheduler
    from aiida.transports.plugins.local import LocalTransport

    calculation = Process.current().node
    name = f"aiida-{calculation.uuid}"
    # This fixture symlink also keeps Slurm's %j expansion away from user paths.
    directory = _RUN / "streams" / name
    scheduler = SlurmScheduler()
    try:
        directory.mkdir(mode=0o700)
        (directory / "command.json").write_text(json.dumps({"argv": argv, "cwd": os.getcwd()}))
        (directory / "submit.sh").write_text(_script(scheduler, directory, name))
        with LocalTransport(use_login_shell=False) as transport:
            scheduler.set_transport(transport)
            job_id = scheduler.submit_job(str(directory), "submit.sh")
            if not isinstance(job_id, str) or not re.fullmatch(r"[1-9][0-9]*", job_id):
                raise ValueError(f"Unexpected Slurm submission response {job_id!r}")
            try:
                calculation.base.extras.set("slurm", {"job_id": int(job_id), "name": name})
                result = _wait(scheduler, directory, job_id, name)
            except BaseException:
                with suppress(OSError, SchedulerError):
                    scheduler.kill_job(job_id)
                raise
        worker = directory / "worker.json"
        result["worker"] = json.loads(worker.read_bytes()) if worker.exists() else None
        calculation.base.extras.set("slurm", result)
        if (
            result["job_state"] != ["COMPLETED"]
            or result["exit_code"] != 0
            or result["signal"] != 0
        ):
            return ExitCode(
                402,
                f"Slurm job {job_id} for {node} {result['job_state'][0]}, "
                f"exit {result['exit_code']}, signal {result['signal']}. See slurm/{name}/stderr",
            )
        if (
            result["partition"] != "local"
            or result["batch_host"] != "praxic"
            or not result["sluid"]
            or result["cpus"] != 1
            or result["restart_cnt"] != 0
            or result["worker"]
            != {
                "job_id": int(job_id),
                "name": name,
                "hostname": result["batch_host"],
                "affinity": sorted(os.sched_getaffinity(0)),
                "argv_sha256": _digest(argv),
            }
        ):
            raise ValueError("Unexpected Slurm allocation or worker command")
    except (OSError, ValueError, KeyError, SchedulerError, subprocess.SubprocessError) as exc:
        return ExitCode(401, f"Could not run Slurm job for {node}: {exc}")
    return orm.Dict({"id": node, "returncode": 0})


if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    _worker()

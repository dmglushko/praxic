#!/usr/bin/python3 -IB
"""Submit once, inspect or recover one job inside local.py's live session."""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

RUN = Path("/run/praxic")
BIN = RUN / "root/usr/bin"
TERMINAL = {
    "BOOT_FAIL",
    "CANCELLED",
    "COMPLETED",
    "DEADLINE",
    "FAILED",
    "NODE_FAIL",
    "OUT_OF_MEMORY",
    "PREEMPTED",
    "REVOKED",
    "TIMEOUT",
}


def save(path, data):
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def submit(directory, command):
    if not command or not Path(command[0]).is_absolute():
        raise ValueError("expected an absolute executable")
    # Never blindly retry an ambiguous submission, even if sbatch is interrupted.
    name = "praxic-" + secrets.token_hex(12)
    try:
        with (RUN / "submitted").open("x") as stream:
            stream.write(name)
    except FileExistsError:
        raise ValueError("one submission per session, use slurm-job status or wait") from None
    raw = subprocess.check_output(
        [
            BIN / "sbatch",
            "--parsable",
            "--no-requeue",
            "--nodes=1",
            "--ntasks=1",
            "--cpus-per-task=1",
            f"--job-name={name}",
            f"--chdir={directory.parent}",
            f"--output={RUN}/streams/stdout",
            f"--error={RUN}/streams/stderr",
            "--",
            RUN / "batch.sh",
            *command,
        ],
        text=True,
        timeout=15,
    ).strip()
    if not re.fullmatch(r"[1-9][0-9]*(;praxic)?", raw):
        raise ValueError(f"unexpected sbatch job ID {raw!r}")
    receipt = {"job_id": int(raw.split(";")[0]), "name": name, "cluster": "praxic", "argv": command}
    save(directory / "submission.json", receipt)
    return receipt


def finished(states):
    return len(states) == 1 and states[0] in TERMINAL


def summarize(receipt, response):
    if response["errors"] or len(response["jobs"]) != 1:
        raise ValueError("scontrol did not return exactly one job")
    job = response["jobs"][0]
    if any(receipt[key] != job[key] for key in ("cluster", "job_id", "name")):
        raise ValueError("controller response does not match the submission")
    fields = (
        "cluster",
        "job_id",
        "name",
        "job_state",
        "state_reason",
        "batch_host",
        "nodes",
        "partition",
        "restart_cnt",
    )
    result = {key: job[key] for key in fields}
    done = finished(job["job_state"])
    code = job["exit_code"]["return_code"]
    result.update(
        version=response["meta"]["slurm"]["release"],
        sluid=job["step_id"]["sluid"],
        cpus=job["cpus"]["number"],
        exit_code=code["number"] if done and code["set"] else None,
        signal=job["exit_code"]["signal"]["id"]["number"] if done else None,
    )
    for key in ("submit_time", "start_time"):
        result[key] = job[key]["number"] if job[key]["set"] else None
    # While running, Slurm shows the allocation deadline here.
    result["end_time"] = job["end_time"]["number"] if done and job["end_time"]["set"] else None
    return result


def query(directory, wait):
    receipt = json.loads((directory / "submission.json").read_text())
    job_id = receipt["job_id"]
    if type(job_id) is not int or job_id <= 0 or receipt["name"] != (RUN / "submitted").read_text():
        raise ValueError("invalid submission for this session")
    deadline = time.monotonic() + 660
    while True:
        raw = subprocess.check_output(
            [BIN / "scontrol", "--json", "show", "job", str(job_id)], timeout=15
        )
        result = summarize(receipt, json.loads(raw))
        if not wait:
            print(json.dumps(result))
            return 0
        states = result["job_state"]
        if finished(states):
            save(directory / "result.json", result)
            print(json.dumps(result))
            if result["signal"]:
                return 128 + result["signal"]
            if states == ["COMPLETED"] and result["exit_code"] == 0:
                return 0
            return result["exit_code"] or 1
        if time.monotonic() >= deadline:
            raise TimeoutError("no terminal Slurm state within 11 minutes")
        time.sleep(0.25)


def main(args):
    if Path(__file__).parent != RUN or os.environ.get("SLURM_CONF") != str(RUN / "slurm.conf"):
        raise ValueError("use local.py --session to run slurm-job")
    directory = Path(os.environ["PRAXIC_SLURM_OUTPUT"]) / "slurm"
    if args[:1] == ["submit"]:
        print(json.dumps(submit(directory, args[1:])))
        return 0
    if args in (["wait"], ["status"]):
        return query(directory, wait=args == ["wait"])
    raise ValueError("usage: slurm-job {submit /absolute/program [args...] | status | wait}")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"slurm-job: {error}")

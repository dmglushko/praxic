"""Run one validated command graph through Nextflow, locally by default."""

from __future__ import annotations

import csv
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from . import Plan, nextflow_slurm, read_plan

_TRACE_FIELDS = (
    "task_id,hash,native_id,process,status,exit,attempt,submit,start,complete,"
    "duration,realtime,%cpu,peak_rss,workdir"
)


def _workflow(plan: Plan, *, slurm: bool = False) -> str:
    # Only validated identifiers enter the DSL. A value channel emits once,
    # after its process succeeds, and can feed any number of dependents.
    processes = []
    calls = []
    setup = nextflow_slurm.WORKER if slurm else ""
    for node in plan.nodes:
        inputs = "    input:\n" if node.deps else ""
        inputs += "".join(f"    val dep{i}\n" for i in range(len(node.deps)))
        processes.append(f"""process px_{node.id} {{
{inputs}    output:
    val '{node.id}'
    script:
    '''
{setup}    mapfile -d "" -t argv < "$PRAXIC_NEXTFLOW_ARGV/{node.id}"
    unset PRAXIC_NEXTFLOW_ARGV
    exec "${{argv[@]}}"
    '''
}}
""")
        args = ", ".join(f"px_{dep}.out" for dep in node.deps)
        calls.append(f"    px_{node.id}({args})")
    session = (
        "    file('session.txt').text = "
        r'"${nextflow.version}\n${workflow.sessionId}\n${workflow.runName}\n"'
    )
    return "\n".join([*processes, "workflow {", session, *calls, "}", ""])


def _trace_fields(slurm: bool) -> str:
    return _TRACE_FIELDS + (",queue" if slurm else "")


def _config(jobs: int, *, slurm: bool = False) -> str:
    # The local executor's submission queue and thread pool otherwise default
    # to the JVM's processor count, even when executor.cpus is higher.
    executor = (
        nextflow_slurm.CONFIG if slurm else f"process.executor = 'local'\nexecutor.cpus = {jobs}"
    )
    return f"""\
poolSize = {max(2, jobs)}
{executor}
executor.queueSize = {jobs}
process.cpus = 1
process.cache = false
process.errorStrategy = 'terminate'
process.maxRetries = 0

trace {{
    enabled = true
    file = 'trace.tsv'
    fields = '{_trace_fields(slurm)}'
    raw = true
}}
"""


def _report(plan: Plan, work: Path, *, slurm: bool = False) -> dict:
    version, session, name = (plan.run_dir / "session.txt").read_text(encoding="utf-8").splitlines()
    expected = {f"px_{node.id}": node.id for node in plan.nodes}
    nodes = {}
    with (plan.run_dir / "trace.tsv").open(encoding="utf-8", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        if rows.fieldnames != _trace_fields(slurm).split(","):
            raise ValueError("Unexpected Nextflow trace columns")
        for row in rows:
            if None in row or None in row.values():
                raise ValueError("Malformed Nextflow trace row")
            node = expected.pop(row["process"], None)
            if node is None:
                raise ValueError(f"Unknown or duplicate Nextflow process: {row['process']}")
            if (row["status"], row["exit"], row["attempt"]) != ("COMPLETED", "0", "1"):
                raise ValueError(f"Expected one fresh, successful Nextflow attempt for {node}")
            task = Path(row["workdir"]).relative_to(work)
            row["workdir"] = str(Path("work") / task)
            nodes[node] = row
    if expected:
        raise ValueError(f"Missing Nextflow tasks: {', '.join(expected)}")
    return {
        "engine": "nextflow",
        "version": version,
        "session_id": session,
        "run_name": name,
        "trace": "trace.tsv",
        "nodes": nodes,
    }


def _run(plan: Plan) -> int:
    # Exclude inherited Nextflow overrides such as NXF_CLI_OPTS=-resume.
    env = {k: v for k, v in os.environ.items() if not k.startswith("NXF_")}
    slurm = nextflow_slurm.configure(env)
    binary = Path(sys.executable).with_name("nextflow")
    if not os.access(binary, os.X_OK):
        raise FileNotFoundError(f"Install the standalone Nextflow executable at {binary}")

    directory = plan.run_dir.resolve(strict=True)
    if slurm and any(directory.iterdir()):
        raise ValueError("The Slurm fixture needs a fresh Nextflow run directory")
    (directory / "main.nf").write_text(_workflow(plan, slurm=slurm), encoding="utf-8")
    config = _config(min(plan.jobs, len(plan.nodes)), slurm=slurm)
    (directory / "nextflow.config").write_text(config, encoding="utf-8")
    # Nextflow embeds the absolute work path in Bash scripts and can expand
    # shell syntax in it. Give those scripts a safe alias when needed.
    work = directory / "work"
    alias = shlex.quote(str(work)) != str(work) or (slurm and "%" in str(work))
    with TemporaryDirectory(dir="/tmp" if alias else directory) as temp:
        staging = Path(temp)
        if alias:
            (staging / "_run").symlink_to(directory, target_is_directory=True)
            work = staging / "_run" / "work"

        # NUL-delimited records preserve even empty and multiline arguments.
        for node in plan.nodes:
            (staging / node.id).write_bytes(b"".join(os.fsencode(arg) + b"\0" for arg in node.argv))

        env.update(
            PRAXIC_NEXTFLOW_ARGV=str(staging),
            NXF_HOME=str(directory / ".nxf-home"),
            NXF_OFFLINE="true",
            NXF_PLUGINS_DEFAULT="false",
            NXF_OPTS="-XX:ActiveProcessorCount=2 -XX:TieredStopAtLevel=1 -Xmx384m",
        )
        command = [binary, "-q", "-C", "nextflow.config", "run", "main.nf", "-w", work]
        if slurm:
            command.extend(["-profile", "praxicFixture"])
        result = subprocess.run(command, check=False, cwd=directory, env=env)
        if slurm:
            snapshot = nextflow_slurm.capture(directory, env)
        if result.returncode:
            return result.returncode
        report = _report(plan, work, slurm=slurm)
        if slurm:
            report.update(executor="slurm", slurm=snapshot)
            nextflow_slurm.validate(report, directory)
    (directory / "engine.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m praxic_evidence.engines.nextflow PLAN.json")
    try:
        return _run(read_plan(sys.argv[1]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f"nextflow: {error}") from error


if __name__ == "__main__":
    raise SystemExit(main())

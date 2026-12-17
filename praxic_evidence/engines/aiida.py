"""Run a trusted command graph as a brokerless AiiDA workflow."""

import json
import os
import subprocess
import sys
from contextlib import chdir
from pathlib import Path

from . import read_plan


def _load_profile(directory: Path):
    # AiiDA creates its config directory at import time. A relative AIIDA_PATH
    # keeps even paths containing the search path separator inside this run.
    folder = directory / ".aiida"
    folder.mkdir(mode=0o700)
    original = os.environ.get("AIIDA_PATH")
    try:
        with chdir(directory):
            os.environ["AIIDA_PATH"] = "."
            from aiida import load_profile
            from aiida.manage.configuration import AiiDAConfigDir, create_profile, get_config

            AiiDAConfigDir.set(folder)
    finally:
        if original is None:
            os.environ.pop("AIIDA_PATH", None)
        else:
            os.environ["AIIDA_PATH"] = original

    from sqlalchemy.engine import make_url

    config = get_config(create=True)
    if Path(config.filepath).parent != folder:
        raise RuntimeError("AiiDA is already configured outside this run")
    config.set_option("logging.aiida_core_loglevel", "WARNING")
    # Both sqlite_dos and its object store interpolate resolved paths into
    # SQLite URLs. A '?' or percent escape could redirect writes elsewhere.
    storage = str(folder.resolve() / "storage")
    if make_url(f"sqlite:///{storage}").database != storage:
        from aiida.storage.sqlite_temp import SqliteTempBackend

        return load_profile(
            SqliteTempBackend.create_profile("praxic", "praxic@localhost", filepath=folder)
        )
    profile = create_profile(
        config,
        name="praxic",
        email="praxic@localhost",
        storage_backend="core.sqlite_dos",
        storage_config={"filepath": storage},
        broker_backend=None,
    )
    config.set_default_profile(profile.name).store()
    return load_profile(profile.name)


def _export(profile, archive: Path) -> None:
    from aiida.manage.configuration import get_config
    from aiida.tools.archive import create_archive

    # Exported command lines should be as private as the live profile.
    original = os.umask(0o077)
    try:
        create_archive(None, filename=archive)
    finally:
        os.umask(original)
    if profile.storage_backend == "core.sqlite_temp":
        # Reopen the completed graph through the same profile name.
        saved = profile.copy()
        saved.set_storage("core.sqlite_zip", {"filepath": str(archive)})
        get_config().add_profile(saved).set_default_profile(saved.name).store()


def run_command(command, *parents):
    """Consume successful parent receipts and run the worker exactly once."""
    from aiida import orm
    from aiida.engine import ExitCode

    name = command["id"]
    if [parent["id"] for parent in parents] != command["deps"] or any(
        parent["returncode"] for parent in parents
    ):
        return ExitCode(400, f"Unexpected dependencies for {name}")
    if "PRAXIC_AIIDA_SLURM" in os.environ:
        from .aiida_slurm import run_job

        return run_job(name, command["argv"])
    try:
        result = subprocess.run(command["argv"], check=False)
    except OSError as exc:
        return ExitCode(401, f"Could not start worker {name}: {exc.strerror}")
    if result.returncode:
        return ExitCode(402, f"Worker {name} returned {result.returncode}")
    return orm.Dict({"id": name, "returncode": result.returncode})


def run_commands(*commands):
    """Call calculations in the validated plan order and return their receipts."""
    from aiida.engine import ExitCode, calcfunction

    calculate = calcfunction(run_command)
    receipts = {}
    for index, command in enumerate(commands):
        name = command["id"]
        parents = [receipts[dep] for dep in command["deps"]]
        # AiiDA reserves some valid plan IDs, including those ending in "_".
        receipt, child = calculate.run_get_node(
            command,
            *parents,
            metadata={"label": name, "call_link_label": f"step_{index}", "disable_cache": True},
        )
        if not child.is_finished_ok:
            return ExitCode(child.exit_status, child.exit_message)
        receipts[name] = receipt
    return {f"receipt_{i}": receipt for i, receipt in enumerate(receipts.values())}


def main(path: str) -> int:
    plan = read_plan(path)
    fixture = "PRAXIC_AIIDA_SLURM" in os.environ
    if fixture:
        from .aiida_slurm import require_fixture

        require_fixture()
    profile = _load_profile(plan.run_dir)

    import aiida
    from aiida import orm
    from aiida.engine import workfunction

    commands = [
        orm.Dict({"id": node.id, "argv": list(node.argv), "deps": list(node.deps)})
        for node in plan.nodes
    ]
    outputs, workflow = workfunction(run_commands).run_get_node(
        *commands, metadata={"disable_cache": True}
    )
    archive = plan.run_dir / "provenance.aiida"
    _export(profile, archive)
    if not workflow.is_finished_ok:
        print(workflow.exit_message, file=sys.stderr)
        return 1

    children = {child.label: child for child in workflow.called}
    record = {
        "engine": "aiida",
        "jobs": 1,
        "version": aiida.__version__,
        "profile": profile.name,
        "execution_storage": profile.storage_backend,
        "archive": archive.name,
        "workflow": {"uuid": workflow.uuid, "pk": workflow.pk},
        "nodes": {
            node.id: {
                "uuid": children[node.id].uuid,
                "pk": children[node.id].pk,
                "command_uuid": commands[i].uuid,
                "receipt_uuid": outputs[f"receipt_{i}"].uuid,
            }
            for i, node in enumerate(plan.nodes)
        },
    }
    if fixture:
        record.update(scheduler="core.slurm", transport="core.local")
        for name, item in record["nodes"].items():
            item["slurm"] = children[name].base.extras.get("slurm")
    (plan.run_dir / "engine.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    # Give stored process types importable module names even under python -m.
    from importlib import import_module

    if len(sys.argv) != 2:
        sys.exit("usage: python -m praxic_evidence.engines.aiida /path/to/plan.json")
    sys.exit(import_module(__spec__.name).main(sys.argv[1]))

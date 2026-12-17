"""Run a trusted command graph with the original Poisson experiment driver."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from functools import partial
from pathlib import Path

from . import Node, Plan, read_plan, slurm_bridge

REVISION = "44ec91d8b4f5e07a42e0ce4fc9477820bd4ba051"
SOURCE_SHA256 = "3f4bb470f4108379e1f9f00e8c7ffb94c2470b6cb22ca8f3a5611c8c292f6551"


def _reference():
    # The trial checkout also has a package named poisson_runner, with a different driver.
    root = Path(os.environ.get("PRAXIC_POISSON_PYTHON", ""))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Set PRAXIC_POISSON_PYTHON to the absolute archived python directory")
    digest = hashlib.sha256()
    for package in ("poisson_runner", "poisson_test_solver"):
        for path in sorted((root / package).rglob("*.py")):
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != SOURCE_SHA256:
        raise ValueError(f"PRAXIC_POISSON_PYTHON does not match Poisson {REVISION}")
    library = Path(os.environ.get("POISSON_BLAKE3_LIB", ""))
    if not library.is_absolute() or not library.is_file():
        raise ValueError("Set POISSON_BLAKE3_LIB to the absolute path of libpoisson_blake3.so")

    # Keep the worker's PYTHONPATH intact.
    sys.path.insert(0, str(root))
    try:
        import poisson_runner
    finally:
        sys.path.pop(0)
    if not (root / "poisson_runner" / "__init__.py").samefile(poisson_runner.__file__):
        raise RuntimeError("Imported poisson_runner from outside PRAXIC_POISSON_PYTHON")
    return poisson_runner


def _command(node: Node, call) -> list[str]:
    # A Stage needs a file output. Poisson publishes this manifest only on success.
    # It carries native dependency edges without asking the worker to write extra files.
    manifest = {
        "node": node.id,
        "argv_sha256": call.settings["argv_sha256"],
        "inputs": {name: artifact.content_id for name, artifact in call.inputs.items()},
    }
    call.outputs["manifest"].write_text(
        json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8"
    )
    return list(node.argv)


def _run(plan: Plan) -> None:
    bridge = slurm_bridge.connect(plan)
    runner = _reference()

    class BridgeExecutor(runner.Executor):
        def run(self, request):
            # Only the serial adapter's plain stage requests reach this hook.
            if request.env or request.cancel_token or request.resources:
                raise ValueError("Unsupported Poisson execution options for the Slurm bridge")
            directory = plan.run_dir / "slurm" / request.stage_name
            start = time.monotonic()
            result = bridge(request.stage_name, request.command, cwd=request.cwd or Path.cwd())
            return runner.ExecutionResult(
                exit_code=result["exit_code"],
                wall_time_s=time.monotonic() - start,
                max_rss_kb=None,
                stdout=(directory / "stdout").read_text(errors="replace"),
                stderr=(directory / "stderr").read_text(errors="replace"),
                hostname=result["worker"]["hostname"],
                environment={
                    "slurm": {"SLURM_JOB_ID": str(result["job_id"])},
                    "slurm_bridge": result,
                },
            )

    class ReportCache(runner.Cache):
        def store(self, *, execution, **kwargs):
            # Keep Poisson's measurements but never persist the worker's raw arguments.
            safe = {k: v for k, v in execution.items() if k != "command"}
            return super().store(execution=safe, **kwargs)

    def pipeline(run):
        outputs = {}
        for node in plan.nodes:
            # Stage names enter the request key. Even in refresh mode Poisson coalesces
            # identical keys within one experiment, so use the unique plan ID.
            stage = runner.Stage(
                name=node.id,
                executable=Path(node.argv[0]),
                build_command=partial(_command, node),
                output_specs={"manifest": ".json"},
                track_shared_libs=False,
            )
            argv = json.dumps(node.argv, separators=(",", ":")).encode()
            result = run.run_stage(
                stage,
                inputs={dep: outputs[dep] for dep in node.deps},
                settings={"argv_sha256": hashlib.sha256(argv).hexdigest()},
            )
            outputs[node.id] = result["manifest"]
        return outputs

    native = plan.run_dir / "poisson"
    native.mkdir()
    # The parallel engine pins CPUs, sets thread counts and can requeue preempted stages.
    report = runner.run_experiment(
        pipeline,
        cache=ReportCache(native / "cache"),
        force_cache_mode="refresh",
        cores=1,
        executor=BridgeExecutor() if bridge else None,
    )
    (branch,) = report.branches
    if (
        not branch.ok
        or [s.stage for s in branch.stages] != [node.id for node in plan.nodes]
        or any(s.status != "MISS" for s in branch.stages)
    ):
        raise RuntimeError("Expected one fresh Poisson execution per node")
    report.save(native / "run", bundle="link_or_copy", include="stages")
    receipt = {
        "engine": "poisson",
        "version": REVISION,
        "source_sha256": SOURCE_SHA256,
        "blake3_version": runner.blake3_version(),
        "jobs": 1,
        "cache_mode": "refresh",
        "report": "poisson/run/report.json",
        "nodes": {
            s.stage: {
                "status": s.status,
                "request_key": s.request_key,
                "manifest": s.content_ids["manifest"],
                "wall_time_s": s.wall_time_s,
            }
            for s in branch.stages
        },
    }
    if bridge:
        receipt["slurm_bridge"] = slurm_bridge.MODE
        for stage in branch.stages:
            receipt["nodes"][stage.stage]["slurm"] = stage.execution["environment"]["slurm_bridge"]
        slurm_bridge.validate(plan, receipt)
    pending = native / "engine.json.tmp"
    pending.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    pending.replace(plan.run_dir / "engine.json")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m praxic_evidence.engines.poisson PLAN.json")
    _run(read_plan(sys.argv[1]))

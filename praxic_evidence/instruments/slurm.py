"""Observe a worker's existing Slurm allocation. This module never submits a job."""

import os

from ..records import nonempty, require

_TEXT = {
    "cluster": "SLURM_CLUSTER_NAME",
    "partition": "SLURM_JOB_PARTITION",
    "node_list": "SLURM_JOB_NODELIST",
    "step_id": "SLURM_STEP_ID",
    "name": "SLURM_JOB_NAME",
}
_COUNTS = {
    "job_id": "SLURM_JOB_ID",
    "nodes": "SLURM_JOB_NUM_NODES",
    "tasks": "SLURM_NTASKS",
    "cpus_per_task": "SLURM_CPUS_PER_TASK",
    "memory_per_node_mb": "SLURM_MEM_PER_NODE",
    "memory_per_cpu_mb": "SLURM_MEM_PER_CPU",
}
_CONSTRAINTS = {
    "cluster",
    "partition",
    "nodes",
    "cpus_per_task",
    "tasks",
    "memory_per_node_mb",
    "memory_per_cpu_mb",
}


def validate(required):
    """Match declared values exactly. An absent value never satisfies a request."""
    require(
        isinstance(required, dict) and required.keys() <= _CONSTRAINTS,
        "Unknown Slurm placement requirement",
    )
    for field, value in required.items():
        valid = nonempty(value) if field in _TEXT else type(value) is int and value > 0
        require(valid, f"Invalid Slurm requirement for {field}")
    require(
        not {"memory_per_node_mb", "memory_per_cpu_mb"} <= required.keys(),
        "Choose a single Slurm memory unit",
    )


def collect():
    """Only copy explicitly recognized Slurm fields, before the program environment is cleared."""
    if not os.environ.get("SLURM_JOB_ID"):
        return None
    facts = {k: os.environ[name] for k, name in _TEXT.items() if os.environ.get(name)}
    for k, name in _COUNTS.items():
        raw = os.environ.get(name)
        if raw is not None:
            require(
                raw.isascii() and raw.isdecimal() and len(raw) <= 20,
                f"Malformed {name} in the worker allocation",
            )
            facts[k] = int(raw)
    require(facts["job_id"] > 0, "Invalid Slurm job ID")
    return facts


def check(facts, required):
    require(
        isinstance(facts, dict) and type(facts.get("job_id")) is int and facts["job_id"] > 0,
        "Expected a Slurm worker allocation",
        "placement_mismatch",
    )
    for field, value in required.items():
        require(
            type(facts.get(field)) is type(value) and facts[field] == value,
            f"Slurm allocation does not match {field}",
            "placement_mismatch",
        )

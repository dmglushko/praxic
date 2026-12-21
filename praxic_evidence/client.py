"""Public client for Praxic evidence projects."""

from .assessment import SCHEMA, GateError, Report
from .dispatch import Stage
from .policy import Policy
from .pool import Pool, Resources, Task, WorkerClass
from .project import (
    Artifact,
    Assumption,
    Decision,
    Discredit,
    Experiment,
    File,
    Plan,
    Project,
    Proof,
    Reading,
    Ref,
    Retraction,
    Run,
    Selection,
    Statement,
    quantity,
    readout,
)
from .science_lean import fact
from .selection import column, decimal, metric
from .store import Error
from .transfer import verify_bundle


def open(root=".", *, study="default") -> Project:
    """Open without creating records or running code."""
    return Project(root, study=study)


__all__ = [
    "SCHEMA",
    "Artifact",
    "Assumption",
    "Decision",
    "Discredit",
    "Error",
    "Experiment",
    "File",
    "GateError",
    "Plan",
    "Policy",
    "Pool",
    "Project",
    "Proof",
    "Reading",
    "Ref",
    "Report",
    "Resources",
    "Retraction",
    "Run",
    "Selection",
    "Stage",
    "Statement",
    "Task",
    "WorkerClass",
    "column",
    "decimal",
    "fact",
    "metric",
    "open",
    "quantity",
    "readout",
    "verify_bundle",
]

"""Public client for Praxic evidence projects."""

from .assessment import SCHEMA, GateError, Report
from .dispatch import Stage
from .policy import Policy
from .project import (
    Artifact,
    Assumption,
    Decision,
    Experiment,
    File,
    Plan,
    Project,
    Proof,
    Reading,
    Ref,
    Run,
    Selection,
    Statement,
    quantity,
    readout,
)
from .science_lean import fact
from .selection import column, decimal, metric
from .store import Error


def open(root=".", *, study="default") -> Project:
    """Open without creating records or running code."""
    return Project(root, study=study)


__all__ = [
    "SCHEMA",
    "Artifact",
    "Assumption",
    "Decision",
    "Error",
    "Experiment",
    "File",
    "GateError",
    "Plan",
    "Policy",
    "Project",
    "Proof",
    "Reading",
    "Ref",
    "Report",
    "Run",
    "Selection",
    "Stage",
    "Statement",
    "column",
    "decimal",
    "fact",
    "metric",
    "open",
    "quantity",
    "readout",
]

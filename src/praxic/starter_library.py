"""Offline working starters. The only stored metadata is the versioned path and archive pin."""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from ._evidence import is_number, load_json
from ._review_protocol import parse
from .catalog import _publish
from .comparison import _identity
from .modules import _NAME_RE, _sha256_file
from .presets import preset_catalog, preset_protocol
from .project import _file, _local, _unpack
from .workflow import load_workflow


def _selection(starter: str) -> tuple[str, str]:
    if not isinstance(starter, str):
        raise ValueError("expected ID@VERSION")
    name, _, version = starter.partition("@")
    if not _NAME_RE.fullmatch(name) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", version) or len(version) > 64:
        raise ValueError("expected a lowercase starter ID and exact version, e.g. decay@1.0.0")
    return name, version


def _pin(sha256: str) -> None:
    if not isinstance(sha256, str) or not re.fullmatch("[0-9a-f]{64}", sha256):
        raise ValueError("expected a lowercase 64-digit SHA-256 pin")


def _check_project(root: Path, files: list[dict]) -> dict:
    if not all(record["included"] for record in files):
        raise ValueError("starter inputs were omitted. Review data before packing with --include-inputs")
    roles = {record["role"] for record in files}
    if not {"preset", "protocol"} <= roles:
        raise ValueError("starters require both --preset and --protocol when packing")
    preset = load_json((root / "preset.json").read_bytes())
    protocol = load_json((root / "review.json").read_bytes())
    plan = parse(protocol)
    review = plan.review
    expected = preset_protocol(
        preset, baseline=review["baseline"], candidate=review["candidate"],
        cases=[case["match"] for case in protocol["cases"]], units=plan.units,
        target=review.get("target"), budget=review.get("budget"),
    )
    if review != expected["review"] or plan.constraints != parse(expected).constraints:
        raise ValueError("review roles, direction and constraints must match the preset")
    if plan.reference_column or plan.unit_columns != expected["unit_columns"]:
        raise ValueError("starters require standard unit columns and no reference column")
    if "settings" in roles:
        settings = load_json((root / "praxic.json").read_bytes())
        if settings.keys() - {"format", "version", "scope", "profile", "preset"}:
            raise ValueError("starter settings support only profile and matching preset")
        if "preset" in settings and preset_catalog().get(settings["preset"]) != preset:
            raise ValueError("project settings conflict with starter preset")

    _check_workflow(load_workflow(root), preset, plan)
    if any(Path(record["path"]).parts[0].lower() == "run" for record in files):
        raise ValueError("run is reserved for starter results")
    return {"title": preset["title"], "preset": preset, "protocol": protocol, "files": files}


def _check_workflow(graph, preset, plan):
    review = plan.review
    if any(graph.labels.get(column) != plan.units[role] for role, column in plan.unit_columns.items()):
        raise ValueError("workflow unit labels must match the preset")
    methods = graph.sweeps.get(review["method"], [])
    required = {review["baseline"], review["candidate"]}
    if (not all(isinstance(m, str) and m.strip() for m in methods)
            or not required <= set(methods) or len(methods) != len(set(methods))):
        raise ValueError("workflow must sweep both review methods")
    progress = graph.sweeps.get(review["progress"])
    if not progress or not all(map(is_number, progress)) or len(set(progress)) != len(progress):
        raise ValueError("workflow must sweep distinct numeric progress values")
    matched = {*review["match"], review["method"], review["progress"]}
    if any(len(values) > 1 for key, values in graph.sweeps.items() if key not in matched):
        raise ValueError("include every varying sweep in match, method or progress to avoid duplicate observations")
    for role in ("quality", "cost"):
        column = review[role]
        if column not in graph.metrics:
            raise ValueError(f"missing workflow {role} metric: {column}")
        node, key = graph.metrics[column].split(".")
        metric = graph.modules[node].metrics[key]
        direction = "maximize" if preset["metrics"][role]["direction"] == "higher" else "minimize"
        if metric.unit != plan.units[role] or metric.direction != direction:
            raise ValueError(f"inconsistent {role} metric unit or direction")
    if graph.metrics[review["quality"]] == graph.metrics[review["cost"]]:
        raise ValueError("quality and cost must use distinct metrics")
    for constraint in plan.constraints:
        if constraint.column not in graph.metrics and constraint.column != review["progress"]:
            raise ValueError(f"unsupported constraint column: {constraint.column}")

    # Check coverage without expanding the Cartesian product of untrusted sweep axes.
    axes = []
    for column in review["match"]:
        choices = [graph.labels[column]] if column in graph.labels else graph.sweeps.get(column, [])
        axis = {_identity(value, column) for value in choices}
        if len(axis) != len(choices):
            raise ValueError(f"duplicate workflow case value in {column}")
        axes.append(axis)
    if len(plan.cases) != math.prod(map(len, axes)) or any(
        item not in axis for case in plan.cases for item, axis in zip(case.key, axes, strict=True)
    ):
        raise ValueError("review cases must match workflow labels and sweeps")


def _inspect(archive: Path, sha256: str, root: Path) -> dict:
    # Validate a private snapshot. A concurrent change cannot swap bytes between
    # the whole-archive pin check and unpacking or publication.
    snapshot = root.parent / "snapshot.praxic"
    shutil.copyfile(_file(archive), snapshot)
    if _sha256_file(snapshot) != sha256:
        raise ValueError("starter archive SHA-256 mismatch")
    root.mkdir()
    return _check_project(root, _unpack(snapshot, root)["files"])


def _summary(starter: str, sha256: str, details: dict) -> dict:
    name, version = _selection(starter)
    return {"id": name, "version": version, "sha256": sha256, "title": details["title"],
            "publisher_verified": False}


def add_starter(library: str | Path, starter: str, archive: str | Path, *, sha256: str) -> dict:
    """Add an explicitly packed project under a new ID@VERSION, without replacing anything."""
    _selection(starter)
    _pin(sha256)
    folder = _local(library)
    folder.mkdir(exist_ok=True)
    target = _local(folder / starter, new=True)
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        details = _inspect(Path(archive), sha256, stage / "project")
        entry = stage / "entry"
        entry.mkdir()
        (stage / "snapshot.praxic").rename(entry / f"{sha256}.praxic")
        _publish(entry, target)
    return _summary(starter, sha256, details)


def _entry(library: str | Path, starter: str) -> Path:
    _selection(starter)
    folder = _local(Path(library) / starter)
    entries = list(folder.iterdir())
    if len(entries) != 1 or entries[0].suffix != ".praxic":
        raise ValueError(f"expected exactly one pinned archive for {starter}")
    _pin(entries[0].stem)
    return _file(entries[0])


def _read_starter(library, starter, sha256, destination=None) -> dict:
    _pin(sha256)
    archive = _entry(library, starter)
    if archive.stem != sha256:
        raise ValueError("starter SHA-256 pin differs from library")
    try:
        target = _local(destination, new=True) if destination is not None else None
    except FileNotFoundError as exc:
        raise ValueError(f"Choose an existing parent directory or create it first: {exc.filename}") from None
    with TemporaryDirectory(dir=target.parent if target else None) as tmp:
        root = Path(tmp) / "project"
        details = _inspect(archive, sha256, root)
        if target:
            _publish(root, target)
    return {**_summary(starter, sha256, details), **details}


def show_starter(library: str | Path, starter: str, *, sha256: str) -> dict:
    """Check a pinned starter and return its preset, review protocol and file inventory."""
    return _read_starter(library, starter, sha256)


def verify_starter(library: str | Path, starter: str, *, sha256: str) -> dict:
    """Check a pinned starter and return a compact receipt."""
    return _summary(starter, sha256, show_starter(library, starter, sha256=sha256))


def list_starters(library: str | Path) -> list[dict]:
    """Discover entries, checking their local pins without authenticating a publisher."""
    rows = []
    for path in sorted(_local(library).iterdir()):
        if "@" in path.name:
            archive = _entry(library, path.name)
            rows.append(verify_starter(library, path.name, sha256=archive.stem))
    return rows

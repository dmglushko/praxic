"""Reproduce a packaged experiment and check its evidence outside the experiment process."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from . import _replay_linux
from ._replay_package import _File, _copy_file, _publish, _relative, _snapshot, check_replay, pack_replay
from .bundle import descriptor_object_name, iter_report_artifacts
from ._evidence import is_number as _number, load_json
from .hashing import blake3_file
from .inspection import inspect_run
from .measurements import audit_measurements
from .reproduction import compare_reproduction
from .verification import verify

__all__ = ["check_replay", "pack_replay", "run_replay"]


def _checks(report: Path, protocol: Path) -> dict[str, Any]:
    checks = verify(report, protocol)
    checks["protocol"]["path"] = "protocol.json"
    checks["report"]["path"] = "run/report.json" if report.name == "report.json" else "baseline.json"
    return checks


def _artifacts(source: Path, saved: Path, payload: dict[str, Any], files: Path) -> int:
    """Verify inputs against the private snapshot, and import referenced regular objects."""
    sizes: dict[str, int] = {}
    inputs: dict[str, tuple[str, int]] = {}
    for desc in iter_report_artifacts(payload, include="stages"):
        if desc.get("stage") == "input" and desc.get("location") == "external":
            path = desc.get("path")
            if not isinstance(path, str) or not path.startswith("/project/"):
                raise ValueError("A replay input must be a declared project file")
            # The snapshot contains only declared regular files. It was mounted
            # read-only, and the child never saw the parent directory.
            relative = _relative(path.removeprefix("/project/"))
            if relative not in inputs:
                target = files / relative
                if not target.is_file():
                    raise ValueError(f"Undeclared replay input: {relative}")
                inputs[relative] = (blake3_file(target), target.stat().st_size)
            digest, size = inputs[relative]
            if (desc.get("content_id") != digest or type(desc.get("size_bytes")) is not int
                    or desc["size_bytes"] != size):
                raise ValueError(f"Replayed input failed its BLAKE3 or size check: {relative}")
            continue
        name = descriptor_object_name(desc)
        if name is None:
            raise ValueError("A replay output does not have a portable artifact descriptor")
        if name not in sizes:
            target = saved / "objects" / name
            _copy_file(source, "run/objects/" + name, target, executable=False)
            if blake3_file(target) != desc["content_id"]:
                raise ValueError(f"Replayed artifact failed its BLAKE3 check: {name}")
            sizes[name] = target.stat().st_size
            target.chmod(0o400)
        if type(desc.get("size_bytes")) is not int or sizes[name] != desc["size_bytes"]:
            raise ValueError(f"Replayed artifact has inconsistent size: {name}")
    return len(sizes) + len(inputs)


def _measurement_ids(report: Path) -> set[str]:
    branches = json.loads(report.read_bytes())["branches"]
    return {
        execution["measurement_id"] for branch in branches for call in branch["stages"]
        if isinstance(execution := call.get("execution"), dict) and isinstance(execution.get("measurement_id"), str)
    }


def _measurement_policy(baseline: Path, report: Path, issues: list[str]) -> dict[str, Any]:
    """Distinguish agreement on values from agreement on measurement defaults."""
    from .config import validate_config

    original = load_json(baseline.read_bytes()).get("configuration")
    current = load_json(report.read_bytes()).get("configuration")
    if original is None:
        return {"status": "unrecorded", "changes": []}
    if current is None:
        issues.append("The replay lost the baseline's measurement settings")
        return {"status": "missing", "changes": []}
    old, new = (validate_config(doc, scope="project") for doc in (original, current))
    changes = []
    for group, key, fallback in (("execution", "repeats", 1), ("execution", "warmup", 0),
                                 ("cache", "mode", None)):
        before = old.get(group, {}).get(key, fallback)
        after = new.get(group, {}).get(key, fallback)
        if before != after:
            changes.append({"setting": f"{group}.{key}", "baseline": before, "replay": after})
    if changes:
        fields = ", ".join(item["setting"] for item in changes)
        issues.append(f"Measurement settings changed ({fields}). Pack matching defaults with --input praxic.json.")
    return {"status": "changed" if changes else "consistent", "changes": changes}


def _freshness(report: Path, baseline: Path, issues: list[str]) -> dict[str, Any]:
    """A hit within this replay is valid only if this replay also produced it."""
    audit = audit_measurements(report)
    issues.extend(audit["issues"])
    if audit["flags"]:
        issues.append("The replay contains duplicate or inconsistent measurements")
    older = _measurement_ids(baseline)
    missing = stale = unrelated = 0
    for request in audit["requests"]:
        for obs in request["observations"]:
            if obs["kind"] == "fresh":
                missing += obs["measurement_id"] is None
                stale += obs["measurement_id"] in older
            elif obs["kind"] in {"cached", "reused"}:
                unrelated += obs["same_execution_as"] is None
    if missing:
        issues.append(f"{missing} fresh measurement(s) lack an execution ID")
    if stale:
        issues.append(f"{stale} measurement ID(s) already appeared in the baseline")
    if unrelated:
        issues.append(f"{unrelated} hit(s) have no fresh producer in this replay")
    if older and not audit["counts"]["fresh"]:
        issues.append("The baseline recorded stage executions but the replay measured none")
    return {"counts": audit["counts"], "flags": audit["flags"],
            "policy": _measurement_policy(baseline, report, issues)}


def _evaluate(source: Path, out: Path, result: dict[str, Any], *, files: Path, atol: float, rtol: float) -> None:
    saved = out / "run"
    report = saved / "report.json"
    baseline, protocol = out / "baseline.json", out / "protocol.json"
    _copy_file(source, "run/report.json", report, executable=False)
    comparison = compare_reproduction(baseline, report, atol=atol, rtol=rtol)
    result["comparison"] = comparison
    result["issues"].extend(comparison["issues"])
    if comparison["status"] == "incomplete":
        return
    if comparison["decisions"]["lost"]:
        result["issues"].append("Replay is missing decision evidence recorded by the baseline")
    inspection = inspect_run(report)
    result["issues"].extend(inspection["issues"])
    if inspection["status"] != "complete":
        return
    payload = load_json(report.read_bytes())
    result["artifacts_checked"] = _artifacts(source, saved, payload, files)
    result["measurements"] = _freshness(report, baseline, result["issues"])
    result["verification"] = _checks(report, protocol)
    for filename in ("report.csv", "report_long.csv"):
        _copy_file(source, "run/" + filename, saved / filename, executable=False)
    statuses = {result[key]["status"] for key in ("baseline_verification", "verification")}
    if comparison["status"] == "different" or "fail" in statuses:
        result["status"] = "fail"
    elif "incomplete" not in statuses and not result["issues"]:
        result["status"] = "pass"


def run_replay(
    directory: _File,
    destination: _File,
    *,
    expected_sha256: str | None = None,
    timeout_s: float = 120,
    memory_mb: int = 1024,
    scratch_mb: int = 512,
    cores: int = 1,
    atol: float = 0.0,
    rtol: float = 0.0,
) -> dict[str, Any]:
    """Run a trusted experiment in Bubblewrap and compare all named outputs.

    A digest mismatch or invalid package raises before any experiment code can
    run. A failed process or missing evidence produces an incomplete result.
    The optional tolerances apply only to the baseline comparison.
    """
    for name, value in (("atol", atol), ("rtol", rtol)):
        if not _number(value) or value < 0:
            raise ValueError(f"{name} must be a nonnegative finite number")
    bounds = _replay_linux.limits(timeout_s, memory_mb, scratch_mb, cores)
    with _publish(Path(destination)) as out, TemporaryDirectory(prefix="praxic-replay-") as temp:
        work = Path(temp)
        snapshot = work / "package"
        summary = _snapshot(Path(directory), snapshot, expected_sha256)
        for name in ("manifest.json", "baseline.json", "protocol.json"):
            _copy_file(snapshot, name, out / name, executable=False)
        result: dict[str, Any] = {
            "format": "praxic-replay-evidence", "version": 1, "status": "incomplete",
            "manifest_sha256": summary["manifest_sha256"],
            "baseline_verification": _checks(out / "baseline.json", out / "protocol.json"),
            "verification": None, "measurements": None, "comparison": None,
            "artifacts_checked": None, "issues": [],
        }
        execution = _replay_linux.execute(work, snapshot / "files", summary["script"], bounds)
        result["execution"] = execution
        for log in ("stdout.log", "stderr.log"):
            _copy_file(work, log, out / log, executable=False)
        if execution["timed_out"]:
            result["issues"].append("Replay exceeded its wall time limit")
        elif execution["returncode"] != 0:
            result["issues"].append("Replay process failed. See stderr.log and stdout.log")
        else:
            try:
                _evaluate(work / "result", out, result, files=snapshot / "files", atol=atol, rtol=rtol)
            except (OSError, ValueError, RecursionError) as exc:
                result["issues"].append(f"Cannot validate replay output: {exc}")
        (out / "evidence.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        return result

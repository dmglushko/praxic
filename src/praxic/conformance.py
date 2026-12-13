"""Passive validation and opt-in local execution of researcher module checks."""

from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
from fractions import Fraction
from pathlib import Path, PureWindowsPath
from typing import Any

from .cache import Artifact, Cache
from .config import load_config
from .hashing import blake3_file
from .modules import (
    Module, Port, _TYPE_RE, _declared_artifact, _no_constant, _no_duplicate_keys,
    _read_regular, _sha256_file, _validate_contract, load_module, run_module,
)


def _object(value: Any, where: str, *fields: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    if fields and (unknown := value.keys() - set(fields)):
        raise ValueError(f"{where}: unknown field {min(unknown)!r}")
    return value


def _relative(root: Path, value: Any) -> Path:
    if (not isinstance(value, str) or not value.strip() or PureWindowsPath(value).anchor
            or "\\" in value or "\0" in value):
        raise ValueError(f"expected a relative path, got {value!r}")
    return root / value


def _digest(value: Any, where: str) -> None:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError(f"{where} must be 64 lowercase hex digits")


def _number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _measure(root: Path, spec: dict) -> tuple[Path, str]:
    path = _relative(root, spec.get("path"))
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"expected a regular fixture file at {path}")
    digest = _sha256_file(path)
    if "sha256" in spec:
        _digest(spec["sha256"], "sha256")
        if digest != spec["sha256"]:
            raise ValueError(f"{path}: expected SHA-256 {spec['sha256']}, measured {digest}")
    return path, digest


def _fixture(root: Path, key: str, value: Any) -> tuple[Path | Artifact, dict]:
    spec = _object(value, "fixture", "path", "sha256", "type", "contract")
    path, digest = _measure(root, spec)
    record = {**spec, "sha256": digest}
    if "type" not in spec and "contract" not in spec:
        return path, record
    kind = spec.get("type")
    if not isinstance(kind, str) or not _TYPE_RE.fullmatch(kind):
        raise ValueError(f"inputs.{key}: invalid fixture type {kind!r}")
    if "contract" in spec:
        _validate_contract(spec["contract"], f"inputs.{key}")
    # As in a workflow, attach provenance to a raw file without opening a cache.
    raw = Artifact(path.resolve(), blake3_file(path), name=key, cached=True, size_bytes=path.stat().st_size)
    return _declared_artifact(raw, Port(key, kind, contract=spec.get("contract"))), record


def _prepare(module: Module, root: Path, case: dict[str, Any]) -> tuple[dict, dict]:
    inputs, fixtures = {}, {}
    for key, spec in _object(case.get("inputs", {}), "inputs").items():
        if isinstance(spec, list):
            if not spec:
                raise ValueError(f"empty fixture list for {key}")
            items = [_fixture(root, key, item) for item in spec]
            inputs[key] = [item for item, _ in items]
            fixtures[key] = [record for _, record in items]
        else:
            inputs[key], fixtures[key] = _fixture(root, key, spec)
    module.check_inputs(inputs)
    settings = module.resolve_settings(_object(case.get("settings", {}), "settings"))
    outputs = _object(case.get("outputs", {}), "outputs")
    metrics = _object(case.get("metrics", {}), "metrics")
    if not outputs and not metrics:
        raise ValueError("expected at least one output or metric")
    for key, digest in outputs.items():
        if key not in module.outputs:
            raise ValueError(f"unknown output {key!r}")
        _digest(digest, key)
    for key, spec in metrics.items():
        if key not in module.metrics:
            raise ValueError(f"unknown metric {key!r}")
        _object(spec, key, "value", "atol", "rtol")
        if not _number(spec.get("value")):
            raise ValueError(f"{key}.value must be a finite number")
        for field in ("atol", "rtol"):
            tolerance = spec.get(field, 0)
            if not _number(tolerance) or tolerance < 0:
                raise ValueError(f"{key}.{field} must be finite and nonnegative")
    return inputs, {
        "name": case["name"], "inputs": fixtures, "settings": settings,
        "expected": {"outputs": outputs, "metrics": metrics}, "status": "valid",
    }


def _run_case(module: Module, inputs: dict, result: dict, cpu_limit: int | None) -> None:
    with tempfile.TemporaryDirectory(prefix="praxic-conformance-") as directory:
        artifacts = run_module(module, inputs, result["settings"],
                               cache=Cache(directory), mode="refresh", cpu_limit=cpu_limit)
        if any(artifact.cached for artifact in artifacts.values()):
            raise RuntimeError("expected fresh outputs")
        outputs = {key: artifact.content_id for key, artifact in artifacts.items()}
        metrics = module.metrics_of(artifacts)
        measured = {}
        result["measured"] = {"outputs": outputs, "metrics": measured}
        expected = result["expected"]
        failures = [f"output {k}" for k, v in expected["outputs"].items() if outputs.get(k) != v]
        for key, spec in expected["metrics"].items():
            value = metrics[key]["value"]
            if not _number(value):
                measured[key] = None
                failures.append(f"metric {key} missing or not finite numeric data ({value!r})")
                continue
            measured[key] = value
            # Preserve exact integer comparisons and avoid overflow in tolerance products.
            target = Fraction(spec["value"])
            limit = max(Fraction(spec.get("atol", 0)), Fraction(spec.get("rtol", 0)) * abs(target))
            if abs(Fraction(value) - target) > limit:
                failures.append(f"metric {key}")
        result.update(status="failed" if failures else "passed", failures=failures)


def _suite(path: str | Path, *, execute: bool, expected_validation: str | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {"status": "invalid", "cases": []}
    try:
        source = Path(path).absolute()
        raw = _read_regular(source, what="suite")
        report["suite_sha256"] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constant)
        _object(data, "suite", "praxic_conformance", "module", "cases")
        version = data.get("praxic_conformance")
        if type(version) is not int or version != 1:
            raise ValueError("expected praxic_conformance version 1")
        module = load_module(_relative(source.parent, data.get("module")))
        description = module.to_dict()
        report["module"] = {k: description[k] for k in ("name", "version", "manifest_sha256", "files")}
        report["module"]["path"] = data["module"]
        if not isinstance(data.get("cases"), list) or not data["cases"]:
            raise ValueError("cases must be a nonempty array")
    except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        return {**report, "error": str(exc)}

    names = set()
    prepared = []
    for index, value in enumerate(data["cases"], 1):
        name = value.get("name") if isinstance(value, dict) else None
        try:
            case = _object(value, "case", "name", "inputs", "settings", "outputs", "metrics")
            if not isinstance(name, str) or not name.strip() or name in names:
                raise ValueError("case names must be nonempty and unique")
            names.add(name)
            inputs, result = _prepare(module, source.parent, case)
            prepared.append((inputs, result))
        except (OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
            result = {"name": name if isinstance(name, str) else f"#{index}", "status": "invalid", "error": str(exc)}
        report["cases"].append(result)
    if len(prepared) != len(data["cases"]):
        report["error"] = "invalid cases, no cases executed"
        return report
    # Freeze the portable validation report before adding any execution results.
    report["status"] = "valid"
    snapshot = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
    report["validation_sha256"] = digest
    if not execute:
        return report
    if expected_validation is not None and expected_validation != digest:
        return {**report, "status": "invalid",
                "error": f"validation SHA-256 mismatch: expected {expected_validation}, measured {digest}, no cases executed"}
    try:
        cpu_limit = load_config().get("machine.max_cores")
    except (OSError, ValueError) as exc:
        return {**report, "status": "error", "error": str(exc)}

    def recheck(case):
        if _sha256_file(source) != report["suite_sha256"]:
            raise RuntimeError("test suite changed after validation")
        if module.to_dict()["files"] != report["module"]["files"]:
            raise RuntimeError("module files changed after validation")
        for fixtures in case["inputs"].values():
            for fixture in fixtures if isinstance(fixtures, list) else [fixtures]:
                _measure(source.parent, fixture)

    for inputs, result in prepared:
        try:
            # Check both sides of execution, including the final test case.
            recheck(result)
            _run_case(module, inputs, result, cpu_limit)
            recheck(result)
        except Exception as exc:
            # One failed program must not suppress the remaining results.
            result.update(status="error", error=str(exc))
    statuses = {case["status"] for case in report["cases"]}
    report["status"] = "error" if "error" in statuses else "failed" if "failed" in statuses else "passed"
    return report


def validate_suite(path: str | Path) -> dict[str, Any]:
    """Check all cases without importing or executing module code. Return a JSON-ready report."""
    return _suite(path, execute=False)


def run_suite(path: str | Path, *, expected_validation: str | None = None) -> dict[str, Any]:
    """Run trusted cases only if valid and, when supplied, matching the reviewed validation digest."""
    return _suite(path, execute=True, expected_validation=expected_validation)

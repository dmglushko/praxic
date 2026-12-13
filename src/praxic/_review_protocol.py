"""Parse and apply versioned review protocols. See docs/review-protocol.md."""

from __future__ import annotations

import json
import operator
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .comparison import _Key, _identity, _invalid_constant, _match_values, _number, _unique_object

PROTOCOL_FORMAT = "praxic-review-protocol"
PROTOCOL_VERSION = 1

_REVIEW_FIELDS = {"match", "method", "baseline", "candidate", "progress", "quality", "better", "cost",
                  "target", "budget"}
_ROLES = ("progress", "quality", "cost")
_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
        "==": operator.eq, "!=": operator.ne}
_HEX64 = re.compile(r"[0-9a-f]{64}")

# (row index, row, case key, method name) for each observation of a requested method.
Observation = tuple[int, Mapping[str, Any], _Key, str]


def coerce(value: Any, from_csv: bool) -> Any:
    """Read CSV text as int, then float. Other values pass through unchanged."""
    if from_csv and isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                pass
    return value


@dataclass(frozen=True)
class Constraint:
    name: str
    column: str
    op: str
    value: int | float | None
    on_failure: str

    def holds(self, value: Any) -> bool:
        if not _number(value):
            return False
        if self.op == "integer":
            return type(value) is int or value.is_integer()
        return _OPS[self.op](value, self.value)


@dataclass(frozen=True)
class Case:
    key: _Key
    reference: str | None


@dataclass(frozen=True)
class Protocol:
    name: str
    review: dict[str, Any]
    units: dict[str, str]
    unit_columns: dict[str, str]
    reference_column: str | None
    cases: tuple[Case, ...]
    constraints: tuple[Constraint, ...]

    def summary(self, digest: str | None) -> dict[str, Any]:
        return {"format": PROTOCOL_FORMAT, "version": PROTOCOL_VERSION, "name": self.name, "sha256": digest}


def _keys(obj: Any, where: str, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"{where} must be an object")
    missing = sorted(required - obj.keys())
    unknown = sorted(obj.keys() - required - optional)
    if missing:
        raise ValueError(f"{where} lacks {', '.join(missing)}")
    if unknown:
        raise ValueError(f"{where} has unknown field {', '.join(unknown)}")
    return obj


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a nonempty string")
    return value


def _case_key(values: Any, match: list[str], where: str) -> _Key:
    values = _keys(values, where, set(match))
    key = []
    for column in match:
        value = values[column]
        if isinstance(value, dict):
            _keys(value, f"{where} {column!r}", {"content_id"})
            cid = value["content_id"]
            if not isinstance(cid, str) or not _HEX64.fullmatch(cid):
                raise ValueError(f"{where} {column!r} needs a lowercase 64-digit hex content_id")
            key.append(("artifact", cid))
        else:
            item = _identity(value, f"{where} {column!r}")
            if isinstance(value, str) and not value.strip():
                raise ValueError(f"{where} {column!r} is blank")
            key.append(item)
    return tuple(key)


def parse(raw: bytes | Mapping[str, Any]) -> Protocol:
    """Validate a protocol given as JSON bytes or a decoded mapping. Raises ValueError."""
    try:
        doc = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant) \
            if isinstance(raw, bytes) else json.loads(json.dumps(dict(raw), allow_nan=False),
                                                      object_pairs_hook=_unique_object)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"protocol is not valid JSON: {exc}") from None
    try:
        return _parse(doc)
    except ValueError as exc:
        raise ValueError(f"protocol: {exc}") from None


def _parse(doc: Any) -> Protocol:
    _keys(doc, "document", {"format", "version", "name", "review", "units", "cases"},
          {"description", "unit_columns", "reference_column", "constraints"})
    if doc["format"] != PROTOCOL_FORMAT:
        raise ValueError(f"format must be {PROTOCOL_FORMAT!r}")
    if type(doc["version"]) is not int or doc["version"] != PROTOCOL_VERSION:
        raise ValueError(f"unsupported version, expected {PROTOCOL_VERSION}")
    name = _name(doc["name"], "name")
    if "description" in doc and not isinstance(doc["description"], str):
        raise ValueError("description must be a string")

    review = dict(_keys(doc["review"], "review", _REVIEW_FIELDS - {"target", "budget"}, {"target", "budget"}))
    match = review["match"]
    if not isinstance(match, list) or not match:
        raise ValueError("review.match must be a nonempty list")
    if review.get("target") is None and review.get("budget") is None:
        raise ValueError("review needs exactly one of target or budget")
    named = [*match, *(review[f] for f in ("method", "progress", "quality", "cost", "baseline", "candidate"))]
    if any(not isinstance(c, str) for c in named):
        raise ValueError("review columns and method names must be strings")
    review["match"] = list(match)
    columns = {*match, review["method"], review["progress"], review["quality"], review["cost"]}

    units = _keys(doc["units"], "units", {"quality", "cost"}, {"progress"})
    for role, unit in units.items():
        _name(unit, f"units.{role}")
    unit_columns = _keys(doc.get("unit_columns", {}), "unit_columns", set(), set(units))
    for role, column in unit_columns.items():
        _name(column, f"unit_columns.{role}")
    if len(set(unit_columns.values())) != len(unit_columns):
        raise ValueError("unit_columns must name distinct columns")

    reference_column = doc.get("reference_column")
    if reference_column is not None:
        _name(reference_column, "reference_column")
    extra = [*unit_columns.values(), *([reference_column] if reference_column else [])]
    if columns & set(extra) or len(extra) != len(set(extra)):
        raise ValueError("unit and reference columns must differ from each other and from review columns")

    entries = doc["cases"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("cases must be a nonempty list")
    cases: dict[_Key, Case] = {}
    for i, entry in enumerate(entries):
        _keys(entry, f"cases[{i}]", {"match"}, {"reference"})
        key = _case_key(entry["match"], match, f"cases[{i}].match")
        if key in cases:
            raise ValueError(f"cases[{i}] repeats case {_match_values(match, key)}")
        reference = entry.get("reference")
        if reference is not None:
            if reference_column is None:
                raise ValueError(f"cases[{i}] declares a reference without reference_column")
            if not isinstance(reference, str) or not _HEX64.fullmatch(reference):
                raise ValueError(f"cases[{i}].reference must be a lowercase 64-digit hex digest")
        cases[key] = Case(key, reference)

    constraints = []
    items = doc.get("constraints", [])
    if not isinstance(items, list):
        raise ValueError("constraints must be a list")
    for i, item in enumerate(items):
        where = f"constraints[{i}]"
        _keys(item, where, {"name", "column", "op"}, {"value", "on_failure", "description"})
        op = item["op"]
        if op not in (*_OPS, "integer"):
            raise ValueError(f"{where}.op must be one of {', '.join([*_OPS, 'integer'])}")
        if (op == "integer") == ("value" in item):
            raise ValueError(f"{where}.value is {'not allowed' if op == 'integer' else 'required'} for {op!r}")
        if op != "integer" and not _number(item["value"]):
            raise ValueError(f"{where}.value must be a finite number")
        on_failure = item.get("on_failure", "invalidate")
        if on_failure not in ("invalidate", "exclude"):
            raise ValueError(f"{where}.on_failure must be 'invalidate' or 'exclude'")
        if "description" in item and not isinstance(item["description"], str):
            raise ValueError(f"{where}.description must be a string")
        constraints.append(Constraint(_name(item["name"], f"{where}.name"), _name(item["column"], f"{where}.column"),
                                      op, item.get("value"), on_failure))
    if len({c.name for c in constraints}) != len(constraints):
        raise ValueError("constraint names must be distinct")

    return Protocol(name, review, dict(units), dict(unit_columns), reference_column,
                    tuple(cases.values()), tuple(constraints))


def _reference(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    try:
        kind, cid = _identity(value, "reference")
    except ValueError:
        return None
    return cid if kind == "artifact" else None


def check(protocol: Protocol, observations: Iterable[Observation], *, from_csv: bool,
          ) -> tuple[list[str], set[int], dict[str, Any]]:
    """Apply case, reference, unit and constraint declarations to parsed observations.

    Returns issues that invalidate the review, the row indices excluded from
    selection by constraints with on_failure "exclude", and a summary.
    """
    review = protocol.review
    match, names = review["match"], (review["baseline"], review["candidate"])
    roles = {role: review[role] for role in _ROLES}
    declared = {case.key: case for case in protocol.cases}
    seen: dict[_Key, set[str]] = {key: set() for key in declared}
    issues: list[str] = []
    excluded: set[int] = set()
    failures = {c.name: [] for c in protocol.constraints}
    count = 0

    for index, row, key, name in observations:
        count += 1
        case = declared.get(key)
        if case is None:
            issues.append(f"row {index} has undeclared case {_match_values(match, key)}")
            continue
        seen[key].add(name)
        if case.reference is not None:
            found = _reference(row.get(protocol.reference_column))
            if found != case.reference:
                issues.append(f"row {index} reference {protocol.reference_column!r} does not match "
                              f"the declared digest for {_match_values(match, key)}")
        for role, column in protocol.unit_columns.items():
            if row.get(column) != protocol.units[role]:
                issues.append(f"row {index} {roles[role]!r} unit {row.get(column)!r} in {column!r} "
                              f"differs from declared {protocol.units[role]!r}")
        for constraint in protocol.constraints:
            if not constraint.holds(coerce(row.get(constraint.column), from_csv)):
                failures[constraint.name].append(index)
                if constraint.on_failure == "exclude":
                    excluded.add(index)
                else:
                    issues.append(f"row {index} fails constraint {constraint.name!r}")

    for key, present in seen.items():
        absent = [n for n in names if n not in present]
        if absent:
            which = "both methods" if len(absent) == 2 else repr(absent[0])
            issues.append(f"missing case {_match_values(match, key)}: no observations of {which}")

    summary = {
        "declared_cases": len(declared),
        "observations": count,
        "references": sum(c.reference is not None for c in protocol.cases),
        "units": dict(protocol.units),
        "unit_columns": dict(protocol.unit_columns),
        "constraints": [
            {"name": c.name, "on_failure": c.on_failure, "failed_rows": failures[c.name]}
            for c in protocol.constraints
        ],
    }
    return issues, excluded, summary

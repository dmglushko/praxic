"""Pinned comparison targets, local approvals and trials that run them.

A ``target`` fixes, for every case, the exact baseline and candidate commands
as ``capture.PINNED`` request fields (argv, working directory, executable
digest, code and input blobs, conditions, timeout), plus the number of
repetitions and the required speed-up factor. A trial runs one slot
(method, case, repetition) through ``capture.run`` and refuses to launch if
the executable, arguments or files no longer match the pinned fields.

An ``approval`` records which records were visible when a target was approved
locally. It shows ordering within this store only, never independent
prespecification.
"""

from __future__ import annotations

from pathlib import Path

from . import capture
from .graph import View
from .store import Error, Store, canonical, parse

__all__ = [
    "DEFAULT_TIMEOUT",
    "MAX_SLOTS",
    "METHODS",
    "approve",
    "matches",
    "slot",
    "target",
    "trial",
]

METHODS = ("baseline", "candidate")
MAX_SLOTS = 10_000  # cases x methods x repetitions
DEFAULT_TIMEOUT = 60  # seconds per invocation
_PLAN_KEYS = {"cases", "repetitions", "factor", "conditions", "timeout"}
_INVOCATION_KEYS = {"argv", "code", "inputs"}


def target(store: Store, study: str, plan: Path, *, supersedes=None) -> dict:
    """Pin the commands of a JSON plan and record them as a ``target``.

    Commands run in the plan's resolved parent directory. The same plan and
    files yield the same record.
    """
    path = Path(plan).resolve()
    spec = parse(capture._read_file(str(path), capture.MAX_FILE_BYTES))
    cases, repetitions, factor, conditions, timeout = _check_plan(spec)
    parents = []
    if supersedes is not None:
        parents.append(_record(store, study, supersedes, "target")["id"])
    pinned = {
        name: {
            method: capture.prepare(
                store,
                call["argv"],
                cwd=path.parent,
                code=call.get("code", []),
                inputs=call.get("inputs", []),
                conditions=conditions,
                timeout=timeout,
            )
            for method, call in methods.items()
        }
        for name, methods in cases.items()
    }
    fields = {
        "cases": pinned,
        "repetitions": repetitions,
        "factor": factor,
        "supersedes": supersedes,
    }
    return store.add("target", study, fields, parents=parents)


def approve(store: Store, study: str, target: str, *, reason) -> dict:
    """Record a local approval of ``target`` with the records visible now."""
    record = _record(store, study, target, "target")
    if not isinstance(reason, str) or not reason.strip():
        raise Error("invalid_argument", "Supply a nonempty reason")
    view = View(store)
    fields = {
        "target": record["id"],
        "reason": reason,
        "inventory": view.inventory,
        "snapshot": view.snapshot,
    }
    return store.add("approval", study, fields, parents=[record["id"]])


def slot(store: Store, study: str, target: str, *, method, case, rep, approval=None) -> dict:
    """Validate one slot of ``target`` and return its ``trial`` dict."""
    record = _record(store, study, target, "target")
    if method not in METHODS:
        raise Error("invalid_argument", f"method must be one of {', '.join(METHODS)}: {method!r}")
    if not isinstance(case, str) or case not in record["cases"]:
        raise Error("unknown_case", f"target {target} has no case {case!r}")
    if type(rep) is not int or not 1 <= rep <= record["repetitions"]:
        raise Error(
            "invalid_argument",
            f"rep must be an integer from 1 to {record['repetitions']}: {rep!r}",
        )
    if approval is not None:
        granted = _record(store, study, approval, "approval")
        if granted.get("target") != record["id"]:
            raise Error("wrong_target", f"approval {approval} approves a different target")
    return {
        "target": record["id"],
        "method": method,
        "case": case,
        "rep": rep,
        "approval": approval,
    }


def matches(request: dict, expected: dict) -> bool:
    """Return whether ``request`` has exactly the pinned fields of ``expected``."""
    return capture.pinned_equal(request, expected)


def trial(
    store: Store,
    study: str,
    target: str,
    *,
    method,
    case,
    rep,
    approval=None,
    token=None,
    retry_of=None,
) -> dict:
    """Run one pinned slot of ``target``; return the ``capture.run`` result.

    ``retry_of`` must be an execution of the same slot, approval and pinned
    command in this study.
    """
    spec = slot(store, study, target, method=method, case=case, rep=rep, approval=approval)
    pinned = store.get(spec["target"])["cases"][case][method]
    if retry_of is not None:
        _check_retry(store, study, retry_of, spec, pinned)
    return capture.run(
        store,
        study,
        pinned["argv"],
        cwd=Path(pinned["cwd"]),
        code=[f["path"] for f in pinned["code"]],
        inputs=[f["path"] for f in pinned["inputs"]],
        conditions=pinned["conditions"],
        timeout=pinned["timeout_ms"] / 1000,
        token=token,
        retry_of=retry_of,
        trial=spec,
        expected=pinned,
    )


# --- Validation -----------------------------------------------------------------


def _record(store, study, key, kind):
    if not isinstance(key, str):
        raise Error("invalid_argument", f"expected a {kind} id, got {key!r}")
    record = store.get(key)
    if record["kind"] != kind:
        raise Error("wrong_kind", f"record {key} is a {record['kind']}, not a {kind}")
    if record["study"] != study:
        raise Error("wrong_study", f"{kind} {key} belongs to study {record['study']!r}")
    return record


def _check_retry(store, study, retry_of, spec, pinned):
    execution = _record(store, study, retry_of, "execution")
    request = _record(store, study, execution.get("request"), "request")
    if request.get("trial") != spec or not matches(request, pinned):
        raise Error(
            "retry_mismatch", f"execution {retry_of} did not run the same slot of this target"
        )


def _positive(value, name):
    if type(value) is not int or value < 1:
        raise Error("invalid_plan", f"{name} must be a positive integer: {value!r}")
    return value


def _paths(value, where):
    if not isinstance(value, list) or not all(isinstance(p, str) and p for p in value):
        raise Error("invalid_plan", f"{where} must be a list of nonempty path strings")


def _check_plan(spec):
    if not isinstance(spec, dict):
        raise Error("invalid_plan", "plan must be a JSON object")
    extra = sorted(spec.keys() - _PLAN_KEYS)
    if extra:
        raise Error("invalid_plan", f"unsupported plan fields: {', '.join(extra)}")
    for name in ("cases", "repetitions", "factor"):
        if name not in spec:
            raise Error("invalid_plan", f"plan lacks {name}")
    repetitions = _positive(spec["repetitions"], "repetitions")
    factor = _positive(spec["factor"], "factor")
    timeout = _positive(spec.get("timeout", DEFAULT_TIMEOUT), "timeout")
    conditions = spec.get("conditions", {})
    if not isinstance(conditions, dict):
        raise Error("invalid_plan", "conditions must be a JSON object")
    canonical(conditions)
    cases = spec["cases"]
    if not isinstance(cases, dict) or not cases:
        raise Error("invalid_plan", "cases must be a nonempty JSON object")
    slots = len(cases) * len(METHODS) * repetitions
    if slots > MAX_SLOTS:
        raise Error("invalid_plan", f"plan has {slots} slots; the limit is {MAX_SLOTS}")
    for name, methods in cases.items():
        if not name.strip():
            raise Error("invalid_plan", "case names must be nonempty")
        if not isinstance(methods, dict) or set(methods) != set(METHODS):
            raise Error(
                "invalid_plan", f"case {name!r} must define exactly {' and '.join(METHODS)}"
            )
        for method, call in methods.items():
            where = f"cases.{name}.{method}"
            if not isinstance(call, dict):
                raise Error("invalid_plan", f"{where} must be a JSON object")
            extra = sorted(call.keys() - _INVOCATION_KEYS)
            if extra:
                raise Error("invalid_plan", f"unsupported fields in {where}: {', '.join(extra)}")
            argv = call.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                raise Error("invalid_plan", f"{where}.argv must be a nonempty list of strings")
            for role in ("code", "inputs"):
                if role in call:
                    _paths(call[role], f"{where}.{role}")
    return cases, repetitions, factor, conditions, timeout

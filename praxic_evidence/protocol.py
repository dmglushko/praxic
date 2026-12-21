"""One versioned, explicit allowlist for the CLI and programmatic JSON requests."""

import base64
import inspect
import subprocess
from pathlib import Path

from .assessment import SCHEMA, GateError, report
from .pool import Pool, _freeze
from .project import Discredit, File, Ref, Retraction, Selection
from .records import require
from .store import Error, canonical

OPERATIONS = frozenset(
    [
        "describe",
        "snapshot",
        "find",
        "get",
        "file",
        "label",
        "status",
        "review",
        "verify",
        "trace",
        "impact",
        "what_if",
        "preview_change",
        "capture",
        "provenance",
        "reinterpret",
        "discredit",
        "plan",
        "pool_plan",
        "prepare_pool",
        "open_pool",
        "publish_pool",
        "preview",
        "history",
        "configure",
        "launch",
        "run_report",
        "run_outputs",
        "run_file",
        "experiment",
        "from_runs",
        "manifest",
        "preview_selection",
        "select",
        "legend",
        "state",
        "assume",
        "reference",
        "note",
        "accept",
        "support",
        "retract",
        "object",
        "draft",
        "justify",
        "resolve",
        "external",
        "prove",
        "proof_source",
        "preview_export",
        "export_evidence",
        "verify_bundle",
        "verify_export",
        "pack",
        "check_handoff",
        "diff",
        "reproduce",
        "lean.export",
        "lean.check_drafts",
        "lean.import_project",
        "lean.source",
        "lean.aliases",
        "read_file",
        "lean.agree",
    ]
)


def _wire(value):
    if isinstance(value, Pool):
        return {
            "submission": value.submission,
            "directory": str(value.directory),
            "status": value.status(),
        }
    if isinstance(value, Ref):
        row = value.record
        data = {"kind": row.kind, "id": value.id}
        if value.display_name is not None:
            data["display_name"] = value.display_name
        if isinstance(value, File):
            if value.reused is not None:
                data.update(reused=value.reused, occurrence=value.occurrence)
            data.update(matches=list(value.matches), artifact=row.artifact)
        if isinstance(value, Selection):
            data.update(order=row.order, members=row.members, coverage=row.coverage)
            if "slots" in row:
                data.update(slots=row.slots, groups=row.groups)
        if "status" in row:
            data["status"] = row.status
        return data
    if isinstance(value, dict):
        return {k: _wire(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_wire(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode()}
    return value


def failure(exc, operation=None):
    if isinstance(exc, GateError):
        # A transfer may fail inside verification of one of its selected roots.
        if operation and operation != exc.result.operation:
            return report({**exc.result, "operation": operation})
        return exc.result
    code = (
        exc.code
        if isinstance(exc, Error)
        else (
            "io_error"
            if isinstance(exc, OSError)
            else "timeout"
            if isinstance(exc, subprocess.TimeoutExpired)
            else "invalid_request"
        )
    )
    if code in {
        "corrupt",
        "snapshot_mismatch",
        "target_mismatch",
        "unsafe_path",
        "handoff_mismatch",
        "export_mismatch",
        "root_mismatch",
        "missing_evidence",
        "result_mismatch",
        "producer_mismatch",
        "occurrence_mismatch",
        "selection_mismatch",
        "lean_binding_mismatch",
        "lean_report",
        "digest_mismatch",
        "external_mismatch",
    }:
        status = 5
    elif code in {
        "lean_import",
        "lean_version",
        "lean_unavailable",
        "lean_timeout",
        "lean_output_limit",
        "external_unavailable",
        "replay_budget",
        "timeout",
        "manager_timeout",
        "external_required",
        "archived_engine",
    }:
        status = 4
    elif code in {
        "lean_target_mismatch",
        "source_withdrawn",
        "source_unavailable",
        "roster_not_independent",
        "missing_column",
        "invalid_csv",
        "invalid_key",
        "invalid_measurement",
        "missing_value",
        "unmatched_filter",
        "empty_selection",
        "invalid_roster",
        "duplicate_roster_key",
        "inactive_decision",
        "binding_withdrawn",
        "interpretation_withdrawn",
        "unsupported",
        "check_failed",
        "incomplete_coverage",
        "requirement_failed",
        "duplicate_key",
        "reproduction_failed",
        "occurrence_discredited",
    }:
        status = 3
    elif code in {
        "internal_error",
        "io_error",
        "launch_failed",
        "run_failed",
        "workflow_failed",
        "manager_failed",
        "stage_failed",
        "execution_failed",
        "unknown_outcome",
    }:
        status = 1
    else:
        status = 2
    cause = {"code": code, "message": str(exc)}
    if hasattr(exc, "details"):
        cause["details"] = exc.details
    if hasattr(exc, "diagnostics"):
        cause["diagnostics"] = exc.diagnostics
    return report(
        {"schema": SCHEMA, "operation": operation, "exit_code": status, "causes": [cause]}
    )


def _method(project, operation):
    owner = project.lean if operation.startswith("lean.") else project
    return getattr(owner, operation.split(".")[-1])


def _parameters(project, name):
    params = inspect.signature(_method(project, name)).parameters
    if name == "pool_plan":
        # The public API forwards these optional settings to the pool recipe.
        params = {k: v for k, v in params.items() if v.kind != inspect.Parameter.VAR_KEYWORD}
        params.update(
            (k, v)
            for k, v in inspect.signature(_freeze).parameters.items()
            if v.default is not inspect.Parameter.empty
        )
    return params


def _types(operation, key, param):
    if type(param.default) is bool:
        return (bool,)
    if type(param.default) is int or key in {
        "jobs",
        "stage_seconds",
        "size",
        "allocation_limit",
        "max_proofs",
        "max_allocations",
        "max_compute_seconds",
        "max_storage_bytes",
    }:
        return (int,)
    if key in {"scope", "origin"}:
        return (str, dict)
    if key == "include":
        return (list, str)
    if key == "fields":
        return (dict, list)
    if key in {
        "roots",
        "also",
        "withdraw",
        "digests",
        "selections",
        "using",
        "evidence",
        "about",
        "required_for",
        "runs",
        "stages",
        "tasks",
        "classes",
        "candidates",
        "sources",
        "runtimes",
        "cache_slots",
    }:
        return (list,)
    if key in {
        "resolve",
        "change",
        "env",
        "names",
        "targets",
        "groups",
        "pool",
        "slurm",
        "csv",
        "policy",
        "partitions",
    } or (operation == "lean.import_project" and key == "reasoning"):
        return (dict,)
    return (str,)


def _validate(project, operation, args):
    params = _parameters(project, operation)
    missing = {k for k, p in params.items() if p.default is inspect.Parameter.empty} - args.keys()
    extra = args.keys() - params.keys()
    require(not missing, f"Missing arguments: {sorted(missing)}", "invalid_request")
    require(not extra, f"Unknown arguments: {sorted(extra)}", "invalid_request")
    for key, value in args.items():
        param = params[key]
        if value is None and param.default is None:
            continue
        types = _types(operation, key, param)
        require(type(value) in types, f"Invalid type for {key}", "invalid_request")
        if isinstance(value, list) and key != "fields":
            kind = dict if key in {"stages", "tasks", "classes"} else str
            require(
                all(isinstance(v, kind) for v in value), f"Invalid {key} entry", "invalid_request"
            )
        if key in {"names", "targets", "resolve", "env", "partitions"}:
            require(
                all(isinstance(v, str) for v in value.values()),
                f"Invalid {key} mapping",
                "invalid_request",
            )
        if key in {
            "toolchain",
            "lean",
            "path",
            "directory",
            "destination",
            "cwd",
            "manifest",
        } and isinstance(value, str):
            require(value.strip() and "\0" not in value, f"Invalid {key}", "invalid_request")


def describe(project, operation=None):
    require(
        operation is None or (isinstance(operation, str) and operation in OPERATIONS),
        "Unknown project operation",
        "invalid_request",
    )
    result = {}
    for name in sorted(OPERATIONS) if operation is None else [operation]:
        params = _parameters(project, name)
        result[name] = {
            "required": [k for k, p in params.items() if p.default is inspect.Parameter.empty],
            "defaults": {
                k: _wire(p.default)
                for k, p in params.items()
                if p.default is not inspect.Parameter.empty
            },
        }
    return report(result)


def execute(project, request):
    operation = None
    try:
        canonical(request)
        require(
            isinstance(request, dict)
            and set(request) == {"schema", "operation", "args"}
            and request["schema"] == SCHEMA,
            f"Expected {SCHEMA} schema, operation and args",
        )
        operation, args = request["operation"], request["args"]
        require(
            isinstance(operation, str) and operation in OPERATIONS and isinstance(args, dict),
            "Unknown operation or invalid args",
        )
        _validate(project, operation, args)
        if operation == "preview_change":
            change = dict(args["change"])
            action = change.pop("kind", None)
            require(action in ("retract", "discredit"), "Expected retract or discredit")
            cls = Retraction if action == "retract" else Discredit
            try:
                args = {"change": cls(**change), "snapshot": args["snapshot"]}
            except TypeError as exc:
                raise Error("invalid_request", str(exc)) from exc
        method = _method(project, operation)
        result = method(**args)
        if operation in {"review", "verify", "verify_export", "verify_bundle"}:
            body = result
        else:
            data = _wire(result)
            if operation == "get":
                data["record"] = result.record
            body = {
                "schema": SCHEMA,
                "operation": operation,
                "exit_code": 0,
                "causes": [],
                "result": data,
            }
            if operation == "prove" and data.get("status") != "accepted":
                # Lean refused the term (3) or ran out of time (4). Either way only
                # a diagnostic attempt was recorded.
                cause = {"code": data["status"], "attempt": data["id"], "lean": data.get("code")}
                body.update(exit_code=3 if data["status"] == "rejected" else 4, causes=[cause])
        try:
            canonical(body)
        except Error as exc:
            raise Error(
                "internal_error",
                "Operation returned an invalid response. Inspect the inventory before retrying.",
            ) from exc
        return report(body)
    except (Error, OSError, subprocess.TimeoutExpired) as exc:
        return failure(exc, operation)
    except (
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        ValueError,
        RuntimeError,
        ArithmeticError,
    ) as exc:
        return failure(
            Error(
                "internal_error",
                f"{type(exc).__name__} while processing the operation. Inspect the inventory before retrying.",
            ),
            operation,
        )

"""One versioned, explicit allowlist for the CLI and programmatic JSON requests."""

import base64
import inspect
import subprocess
from pathlib import Path

from .assessment import SCHEMA, GateError, report
from .pool import Pool, _freeze
from .project import Discredit, File, Ref, Retraction, Run, Selection
from .records import require
from .store import Error, canonical

# (project access, execution, project requirement). Export targets and
# scratch directories count as writes even when the source stays unchanged.
OPERATIONS = {
    key: (access, execution, project)
    for access, execution, project, names in (
        ("read", "never", "none", "describe verify_bundle"),
        (
            "read",
            "never",
            "existing",
            (
                "snapshot find get file status review trace impact what_if preview_change "
                "provenance open_pool preview history run_report run_outputs manifest preview_selection "
                "legend proof_source preview_export verify_export check_handoff diff lean.source "
                "lean.aliases read_file"
            ),
        ),
        ("read", "if_toolchain", "existing", "verify"),
        ("read", "always", "none", "lean.check_drafts"),
        (
            "write",
            "never",
            "create",
            "capture plan pool_plan experiment state assume reference note",
        ),
        (
            "write",
            "never",
            "existing",
            (
                "label reinterpret discredit prepare_pool publish_pool configure run_file from_runs "
                "select accept support retract object draft justify resolve external export_evidence "
                "pack lean.export lean.agree"
            ),
        ),
        ("write", "always", "create", "lean.import_project"),
        ("write", "always", "existing", "launch prove reproduce"),
    )
    for key in names.split()
}
_GATES = {"review", "verify", "verify_export", "verify_bundle"}
_JSON_TYPES = {str: "string", bool: "boolean", int: "integer", list: "array", dict: "object"}


def envelope(operation, result=None, exit_code=0, causes=()):
    return report(
        {
            "schema": SCHEMA,
            "operation": operation,
            "exit_code": exit_code,
            "causes": list(causes),
            "result": result,
        }
    )


def _assessment(operation, result):
    data = {
        k: v for k, v in result.items() if k not in {"schema", "operation", "exit_code", "causes"}
    }
    return envelope(operation or result.operation, data, result.exit_code, result.causes)


def _wire(value):
    if isinstance(value, Pool):
        return {
            "submission": value.submission,
            "directory": str(value.directory),
            "status": value.status(),
        }
    if isinstance(value, Run) and value.launch is not None:
        return {"kind": "manager_run", **_wire(value.launch)}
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
        return _assessment(operation, exc.result)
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
        "pool_busy",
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
        "plan_unavailable",
        "experiment_drift",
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
    if getattr(exc, "result", {}).get("outcome") == "incomplete":
        status = 4
    cause = {"code": code, "message": str(exc)}
    if hasattr(exc, "details"):
        cause["details"] = exc.details
    if hasattr(exc, "diagnostics"):
        cause["diagnostics"] = exc.diagnostics
    return envelope(operation, getattr(exc, "result", None), status, [cause])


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
    if name in _GATES:
        params = {k: v for k, v in params.items() if k not in ("require_support", "require_fresh")}
        params["require"] = inspect.Parameter(
            "require", inspect.Parameter.KEYWORD_ONLY, default=None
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


def _argument(name, key, param):
    types = [_JSON_TYPES[t] for t in _types(name, key, param)]
    if param.default is None:
        types.append("null")
    spec = {"types": types}
    if "array" in types and key != "fields":
        spec["items"] = "object" if key in {"stages", "tasks", "classes"} else "string"
    if key in {"names", "targets", "resolve", "env", "partitions"} or (
        name == "lean.import_project" and key == "reasoning"
    ):
        spec["values"] = "string"
    if key == "require":
        spec["choices"] = [None, "supported", "fresh"] if name == "verify" else [None, "supported"]
    if key == "language":
        spec["choices"] = ["lean", "restricted"]
    if key in {
        "toolchain",
        "path",
        "directory",
        "destination",
        "cwd",
        "manifest",
        "expand",
        "sharing",
    }:
        spec["path"] = True
    if key == "change":
        spec["variants"] = {
            "retract": {"required": ["root", "reason"], "optional": ["replacement"]},
            "discredit": {"required": ["root", "reason"], "optional": []},
        }
    return spec


def _definition(project, name):
    access, execution, source = OPERATIONS[name]
    params = _parameters(project, name)
    return {
        "access": access,
        "execution": execution,
        "project": source,
        "requires_project": source == "existing",
        "arguments": {k: _argument(name, k, v) for k, v in params.items()},
        "required": [k for k, p in params.items() if p.default is inspect.Parameter.empty],
        "defaults": {
            k: _wire(p.default)
            for k, p in params.items()
            if p.default is not inspect.Parameter.empty
        },
    }


def describe(project, operation=None):
    require(
        operation is None or (isinstance(operation, str) and operation in OPERATIONS),
        "Unknown project operation",
        "invalid_request",
    )
    names = sorted(OPERATIONS) if operation is None else [operation]
    return report({name: _definition(project, name) for name in names})


def _type(value):
    if isinstance(value, dict):
        return "object"
    return "null" if value is None else _JSON_TYPES.get(type(value))


def _arguments(project, operation, args):
    definition = _definition(project, operation)
    missing = set(definition["required"]) - args.keys()
    extra = args.keys() - definition["arguments"].keys()
    require(not missing, f"Missing arguments: {sorted(missing)}", "invalid_request")
    require(not extra, f"Unknown arguments: {sorted(extra)}", "invalid_request")
    args = dict(args)
    for key, value in args.items():
        spec = definition["arguments"][key]
        valid = _type(value) in spec["types"]
        if value is not None and valid:
            if "choices" in spec:
                valid = value in spec["choices"]
            if isinstance(value, list) and "items" in spec:
                valid = all(_type(v) == spec["items"] for v in value)
            if "values" in spec:
                valid = all(_type(v) == spec["values"] for v in value.values())
            if spec.get("path"):
                valid = value.strip() and "\0" not in value
        require(valid, f"Invalid {key}, expected {spec}", "invalid_request")
    if operation in _GATES:
        gate = args.pop("require", None)
        args["require_support"] = gate is not None
        if gate == "fresh":
            require(
                args.get("toolchain"), "Fresh verification needs a toolchain", "invalid_request"
            )
            args["require_fresh"] = True
    if operation == "preview_change":
        change = dict(args["change"])
        action = change.pop("kind", None)
        variants = definition["arguments"]["change"]["variants"]
        require(isinstance(action, str) and action in variants, "Expected retract or discredit")
        variant = variants[action]
        required = set(variant["required"])
        require(required <= change.keys() <= required.union(variant["optional"]), "Invalid change")
        args["change"] = (Retraction if action == "retract" else Discredit)(**change)
    return args


def _unconfirmed(args, result, exc):
    # A transport or serialization failure may follow completed work. Do
    # not retry the method to obtain a better report.
    info = {"plan": args["root"], "name": args["name"], "outcome": "unknown_outcome"}
    if isinstance(result, Run):
        info["id"] = result.id
        if result.launch:
            info["submission"] = result.launch.get("submission")
    return envelope(
        "launch",
        info,
        1,
        [
            {
                "code": "unknown_outcome",
                "message": f"{type(exc).__name__} during launch. Inspect the submission before any retry.",
            }
        ],
    )


def execute(project, request):
    operation = result = None
    launching = False
    try:
        canonical(request)
        require(
            isinstance(request, dict)
            and set(request) == {"schema", "operation", "args"}
            and request["schema"] == SCHEMA,
            f"Expected {SCHEMA} schema, operation and args",
            "invalid_request",
        )
        require(
            isinstance(request["operation"], str), "Expected an operation name", "invalid_request"
        )
        operation, args = request["operation"], request["args"]
        require(
            operation in OPERATIONS and isinstance(args, dict),
            "Unknown operation or invalid args",
            "invalid_request",
        )
        args = _arguments(project, operation, args)
        launching = operation == "launch"
        result = _method(project, operation)(**args)
        if operation in _GATES:
            body = _assessment(operation, result)
        else:
            data = _wire(result)
            if operation == "get":
                data["record"] = result.record
            elif operation == "assume":
                standing = project.status(result)
                data.update(status=standing.status, usable=standing.usable)
            body = envelope(operation, data)
            if operation == "prove" and data.get("status") != "accepted":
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
        if launching and (result is not None or not isinstance(exc, Error)):
            return _unconfirmed(args, result, exc)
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
        if launching:
            return _unconfirmed(args, result, exc)
        return failure(
            Error(
                "internal_error",
                f"{type(exc).__name__} while processing the operation. Inspect the inventory before retrying.",
            ),
            operation,
        )

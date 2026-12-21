"""Bind files to scientific scopes, inspect saved plans and reproduce runs on a copy.

A file Result interprets one *occurrence*: an imported artifact, or the
original captured output behind a selected run output. A cache hit shares the
occurrence of the output it reuses. Withdrawing a file Result withdraws one
scoped interpretation. Discrediting an occurrence blocks every interpretation of
it, including later ones, and every computation that staged it.

Reading never launches a worker. ``launch``, ``launch_slurm`` and
``reproduce`` are the only functions here that execute saved code. Only
``launch_slurm``, or ``reproduce`` given ``slurm``, submits Slurm jobs.
``reproduce`` writes only to a new scratch copy and its queue.
"""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import asdict
from pathlib import Path

from . import capture, dispatch, experiments, stage_effects, workflow
from .graph import View
from .inspection import EvidenceView
from .mountinfo import mounts
from .policy import Policy
from .records import nonempty, require, typed
from .science import (
    _DISCREDIT,
    _FILE,
    Science,
    _file_bytes,
    _occurrence,
    _output,
    _Review,
    _scope,
)
from .store import SCHEMA, Error, canonical, digest

__all__ = [
    "PROPAGATION",
    "DiagnosticError",
    "capture_file",
    "discredit",
    "historic_bytes",
    "launch",
    "launch_report",
    "launch_slurm",
    "preview",
    "provenance",
    "reinterpret",
    "reproduce",
    "run_file",
]

PROPAGATION = "occurrence/v1"
LOG_LIMIT = 4096  # bytes kept from the end of each log excerpt
LOG_LINES = 40
LAUNCH_TIMEOUT = 600
SLURM_POLL = 15  # seconds between Slurm accounting checks
# SQLite needs working POSIX locks. Keep evidence copies off these filesystems.
_SHARED_FILESYSTEMS = frozenset(
    {
        "afs",
        "beegfs",
        "ceph",
        "cifs",
        "fuse.ceph",
        "fuse.glusterfs",
        "fuse.sshfs",
        "glusterfs",
        "gpfs",
        "lustre",
        "nfs",
        "nfs4",
        "panfs",
        "smb3",
        "smbfs",
    }
)


class DiagnosticError(Error):
    """A structured failure. ``diagnostics`` is a JSON-compatible mapping."""

    def __init__(self, code, message, diagnostics=None):
        super().__init__(code, message)
        self.diagnostics = diagnostics or {}


# --- Shared helpers ----------------------------------------------------------


def _science(source):
    if isinstance(source, Science):
        return source
    if isinstance(source, View):
        return Science(source.store)
    return Science(source)


def _review(science, snapshot=None):
    return _Review(science.store, snapshot)


def _origin(origin):
    require(
        origin is None or nonempty(origin) or (isinstance(origin, dict) and origin),
        "Declare the origin as text or a nonempty JSON object",
        "invalid_argument",
    )
    if origin is not None:
        canonical(origin)
    return origin


def _summary(review, row):
    """A short JSON description of one interpretation and its current state."""
    state = review.status(row["id"])
    info = {
        "id": row["id"],
        "text": row["text"],
        "scope": row["scope"],
        "study": row["study"],
        "sha256": row["sha256"],
        "artifact": row["artifact"],
        "status": state["status"],
    }
    for field in ("key", "declared_origin", "run", "node", "output", "reinterprets"):
        if field in row:
            info[field] = row[field]
    try:
        info["occurrence"] = _occurrence(review.view, row["artifact"])[0]
    except (Error, KeyError, TypeError):
        info["occurrence"] = None
    if "issue" in state:
        info["issue"] = state["issue"]
    return info


def _matches(review, sha256, exclude):
    """Equal bytes are a hint, never an identity. Report them for the caller to judge."""
    return [
        _summary(review, row)
        for row in sorted(review.view.by_kind[_FILE], key=lambda r: r["id"])
        if row.get("sha256") == sha256 and row["id"] != exclude
    ]


def _withdrawals(review, key):
    return [
        {"id": c["id"], "reason": c["reason"], "replacement": c["replacement"]}
        for c in review.changes[key]
    ]


def _record_id(science, fields, parents):
    """The ID store.add would assign, so a refused binding leaves no record behind."""
    record = {
        **fields,
        "schema": SCHEMA,
        "kind": _FILE,
        "study": science.study,
        "parents": sorted(set(parents)),
    }
    return digest(canonical(record))


def _require_usable_binding(review, key, row=None):
    """Never hand back a withdrawn binding or a discredited occurrence as if it were new."""
    row = review.view.get(key) if row is None else {**row, "id": key}
    found = review.discredited(row["artifact"])
    if found:
        raise DiagnosticError(
            "occurrence_discredited",
            f"File {key} reads a discredited occurrence",
            {"file": key, "discredits": found},
        )
    withdrawals = _withdrawals(review, key)
    if withdrawals:
        alternatives = sorted(
            r["id"]
            for r in review.view.by_kind[_FILE]
            if r.get("reinterprets") == key and review.status(r["id"])["status"] == "available"
        )
        hint = (
            "Available reinterpretations: " + ", ".join(alternatives)
            if alternatives
            else "Use reinterpret() with a reason."
        )
        raise DiagnosticError(
            "binding_withdrawn",
            f"File {key} was withdrawn. {hint}",
            {"file": key, "withdrawals": withdrawals, "reinterpretations": alternatives},
        )
    siblings = review.withdrawn_siblings(row)
    if siblings:
        raise DiagnosticError(
            "interpretation_withdrawn",
            "This occurrence was withdrawn in the same scope. Use reinterpret() with a reason.",
            {"file": key, "withdrawals": siblings},
        )


def _add_file(science, fields, parents):
    return science.store.add(_FILE, science.study, fields, parents=parents)["id"]


# --- File bindings -----------------------------------------------------------


def capture_file(science, path, *, scope, origin=None, key=None, text=None):
    """Import one file as a scoped file Result.

    Without ``key`` every call is a new occurrence with its own ID, even for
    identical bytes. ``matches`` lists other file Results with equal digests.
    With ``key`` an existing binding is reused when its digest, declared origin
    and scope agree, whatever the file is called now. Any disagreement fails
    with ``key_conflict``. ``text`` defaults to the file name.
    """
    _scope(scope)
    origin = _origin(origin)
    require(key is None or nonempty(key), "Use a nonempty key", "invalid_argument")
    path = Path(path)
    text = path.name if text is None else text
    require(nonempty(text), "Describe the file", "invalid_argument")
    science._init()
    store = science.store
    if key is None:
        return _capture(science, path, scope, origin, None, text)
    with store.lock("file-key:" + key):
        review = _review(science)
        rows = [r for r in review.view.by_kind[_FILE] if r.get("key") == key]
        if not rows:
            return _capture(science, path, scope, origin, key, text)
        if len(rows) > 1:
            raise DiagnosticError(
                "key_conflict",
                f"Key {key!r} names {len(rows)} file Results",
                {"key": key, "files": sorted(r["id"] for r in rows)},
            )
        row = rows[0]
        # Read like capture.import_file: absolute path, final symbolic link refused.
        sha256 = capture.snapshot_file(None, os.path.abspath(path))
        differs = [
            field
            for field, same in (
                ("sha256", row["sha256"] == sha256),
                ("origin", canonical(row.get("declared_origin")) == canonical(origin)),
                ("scope", _scope(row["scope"]) == _scope(scope)),
            )
            if not same
        ]
        if differs:
            raise DiagnosticError(
                "key_conflict",
                f"Key {key!r} is bound to file {row['id']} with a different {', '.join(differs)}",
                {"key": key, "file": row["id"], "differs": differs, "sha256": sha256},
            )
        _require_usable_binding(review, row["id"])
        return {
            "id": row["id"],
            "reused": True,
            "key": key,
            "artifact": row["artifact"],
            "occurrence": _occurrence(review.view, row["artifact"])[0],
            "sha256": row["sha256"],
            "status": review.status(row["id"])["status"],
            "matches": _matches(review, row["sha256"], row["id"]),
        }


def _capture(science, path, scope, origin, key, text):
    with science.store.batch():
        artifact = capture.import_file(science.store, science.study, path)
        fields = {
            "text": text,
            "scope": scope,
            "artifact": artifact["id"],
            "sha256": artifact["blob"],
            "occurrence": artifact["id"],
        }
        if origin is not None:
            fields["declared_origin"] = origin
        if key is not None:
            fields["key"] = key
        file = _add_file(science, fields, [artifact["id"]])
    review = _review(science)
    return {
        "id": file,
        "reused": False,
        "key": key,
        "artifact": artifact["id"],
        "occurrence": artifact["id"],
        "sha256": artifact["blob"],
        "status": review.status(file)["status"],
        "matches": _matches(review, artifact["blob"], file),
    }


def run_file(science, run_id, node, output, *, scope, text=None):
    """Bind one declared output of a completed run, keeping its original producer.

    The same selection in the same scope and text returns the same ID.
    """
    _scope(scope)
    artifact = _output(science.store, run_id, node, output)
    occurrence, producer = _occurrence(science.store, artifact)
    row = typed(science.store, artifact, "artifact")
    fields = {
        "text": f"{node}/{output}" if text is None else text,
        "scope": scope,
        "run": run_id,
        "node": node,
        "output": output,
        "artifact": artifact,
        "sha256": row["blob"],
        "occurrence": occurrence,
        "producer": producer,
    }
    require(nonempty(fields["text"]), "Describe the file", "invalid_argument")
    with science.store.batch():
        review = _review(science)
        found = review.discredited(artifact)
        if found:
            raise DiagnosticError(
                "occurrence_discredited",
                "This output reads a discredited occurrence",
                {"artifact": artifact, "occurrence": occurrence, "discredits": found},
            )
        parents = [artifact, run_id]
        _require_usable_binding(review, _record_id(science, fields, parents), fields)
        return _add_file(science, fields, parents)


def reinterpret(science, file_id, *, scope, reason, text=None):
    """Interpret the same occurrence again, explicitly linking earlier withdrawals.

    Refused for a discredited occurrence and for a scope that already has a
    current interpretation of it. The new file Result acknowledges every
    withdrawal of an interpretation of this occurrence visible now.
    """
    _scope(scope)
    require(nonempty(reason), "Explain the reinterpretation", "invalid_argument")
    with science.store.batch():
        return _reinterpret(science, file_id, scope, reason, text)


def _reinterpret(science, file_id, scope, reason, text):
    review = _review(science)
    source = typed(review.view, file_id, _FILE)
    occurrence, producer = _occurrence(review.view, source["artifact"])
    found = review.discredited(source["artifact"])
    if found:
        raise DiagnosticError(
            "occurrence_discredited",
            "A reinterpretation cannot restore a discredited occurrence",
            {"file": file_id, "occurrence": occurrence, "discredits": found},
        )
    siblings = review.interpretations[occurrence]
    acknowledged = sorted(change["id"] for row in siblings for change in review.changes[row["id"]])
    fields = {
        "text": source["text"] if text is None else text,
        "scope": scope,
        **{k: source[k] for k in ("run", "node", "output") if k in source},
        "artifact": source["artifact"],
        "sha256": source["sha256"],
        "occurrence": occurrence,
        **({"producer": producer} if producer is not None else {}),
        "reinterprets": file_id,
        "reason": reason,
        "acknowledges": acknowledged,
    }
    require(nonempty(fields["text"]), "Describe the file", "invalid_argument")
    current = [
        row["id"]
        for row in siblings
        if _scope(row["scope"]) == _scope(scope)
        and review.status(row["id"])["status"] == "available"
    ]
    for key in current:
        row = review.view.get(key)
        if canonical({k: row.get(k) for k in fields}) == canonical(fields):
            return key  # The same reinterpretation was already recorded.
    if current:
        raise DiagnosticError(
            "interpretation_exists",
            "This occurrence already has a current interpretation in that scope",
            {"file": file_id, "current": current},
        )
    parents = [source["artifact"], file_id, *acknowledged]
    if "run" in source:
        parents.append(source["run"])
    return _add_file(science, fields, parents)


def discredit(science, file_id, *, reason, snapshot=None):
    """Record that the occurrence behind a file is unreliable, for every interpretation.

    This blocks every file Result of the occurrence, including later ones,
    and every plan, run output or experiment that staged it. A different
    acquisition with identical bytes is unaffected. History stays readable.
    """
    with science.store.batch():
        review = _review(science, snapshot)
        fields, parents = _discredit(review, file_id, reason)
        return science.store.add(_DISCREDIT, science.study, fields, parents=parents)["id"]


def _discredit(review, file_id, reason):
    require(nonempty(reason), "Explain why the source is discredited", "invalid_argument")
    row = typed(review.view, file_id, _FILE)
    occurrence, producer = _occurrence(review.view, row["artifact"])
    fields = {
        "target": occurrence,
        "file": file_id,
        "reason": reason,
        "propagation": PROPAGATION,
        "snapshot": review.view.snapshot,
    }
    if producer is not None:
        fields["producer"] = producer
    return fields, [file_id, occurrence]


def historic_bytes(science, file_id, *, snapshot=None):
    """Return the original bytes, also for withdrawn and discredited files."""
    return science.read_file(file_id, snapshot=snapshot)


# --- Provenance --------------------------------------------------------------


def _bytes(view, row):
    info = {"sha256": row.get("sha256"), "present": False, "verified": False, "size": None}
    try:
        info["present"] = view.store.blob_present(row["sha256"])
        info["size"] = _file_bytes(view, row, size_only=True)
        info["verified"] = True
    except (Error, KeyError, TypeError) as exc:
        info["error"] = {"code": getattr(exc, "code", "invalid_record"), "message": str(exc)}
    return info


def _artifact_origin(view, artifact):
    row = view.get(artifact)
    info = {"artifact": artifact, "origin": row["origin"]}
    if row["origin"] == "imported":
        info.update(source=row["source"], imported_ns=row["imported_ns"])
    else:
        info.update(execution=row["execution"], stream=row["stream"], source=row["source"])
        if row["origin"] == "reused":
            info.update(original=row["original"], hit=row["hit"])
    return info


def _producer(view, execution):
    """The execution that actually wrote the bytes, and the request it ran."""
    row = view.get(execution)
    request = view.get(row["request"])
    info = {
        "execution": execution,
        "attempt": row["attempt"],
        "worker": row.get("worker"),
        "request": request["id"],
        "status": row["status"],
        "study": row["study"],
        "step": request.get("step"),
    }
    if "pool" in request:
        from .pool.origins import producer_submission

        submission = producer_submission(view, row["study"], request)
        info.update(submission=submission["id"], name=submission["run_id"], node=request["node"])
        return info
    run = view.records.get(request.get("workflow"))
    if run and run["kind"] == "workflow_run":
        info["workflow"] = run["id"]
        submission = view.records.get(run["run_id"])
        if submission and submission["kind"] == "submission":
            info.update(submission=submission["id"], name=submission["run_id"])
    return info


def _workflow(view, row):
    run_id, node = row["run"], row["node"]
    info = {"run": run_id, "node": node, "output": row["output"]}
    try:
        manager = typed(view, run_id, "manager_run")
        submission = typed(view, manager["submission"], "submission")
        info.update(
            submission=submission["id"],
            name=submission["run_id"],
            study=submission["study"],
            engine=submission["engine"],
            plan=(experiments.plan_ids(view, submission) or [None])[0],
            attempts=sorted(
                r["id"] for r in view.by_kind["manager_run"] if r["submission"] == submission["id"]
            ),
            failures=[
                {"id": r["id"], "reason": r["reason"]}
                for r in view.by_kind["manager_failure"]
                if r["submission"] == submission["id"]
            ],
        )
        report = dispatch.inspect_run(view, run_id)
        task = report["nodes"][node]
        result = view.get(task["result"])
        reuse = "cached" if task["cached"] else "duplicate" if task["duplicate"] else "fresh"
        if report["engine"] == "native":
            info.update(task_attempts=task["attempts"], origin=task["origin"])
        info.update(
            verified=True,
            scheduled_step=task["id"],
            step_result=task["result"],
            request=task["request"],
            producer=task["producer"],
            execution=task["execution"],
            attempt=view.get(task["execution"])["attempt"],
            worker=task["worker"],
            reuse=reuse,
            fresh=task["fresh"],
            elapsed_ns=task["elapsed_ns"],
            cache_hit=result["hit"],
            cache_binding=result.get("binding"),
            decision=task["decision"],
            artifact=task["outputs"][row["output"]],
        )
    except (Error, KeyError, TypeError) as exc:
        info.update(
            verified=False,
            error={"code": getattr(exc, "code", "invalid_record"), "message": str(exc)},
        )
    return info


def provenance(view, file_id, *, snapshot=None):
    """Describe a file Result's origin, interpretations, decisions and producing attempt.

    ``view`` is a Science, Store, project path or graph View. Reading never
    launches a worker and never records a decision.
    """
    science = _science(view)
    if isinstance(view, View):
        snapshot = view.snapshot if snapshot is None else snapshot
    review = (
        _Review(view.context(), snapshot)
        if isinstance(view, EvidenceView)
        else _review(science, snapshot)
    )
    view = review.view
    row = typed(view, file_id, _FILE)
    state = review.status(file_id)
    occurrence, producer = _occurrence(view, row["artifact"])
    interpretations = []
    for other in sorted(review.interpretations[occurrence], key=lambda r: r["id"]):
        item = _summary(review, other)
        item["withdrawals"] = _withdrawals(review, other["id"])
        interpretations.append(item)
    direct = [
        {k: d[k] for k in ("id", "reason", "file", "propagation", "snapshot")}
        for d in review.discredits[occurrence]
    ]
    named = {d["id"] for d in direct}
    upstream = [k for k in review.discredited(row["artifact"]) if k not in named]
    result = {
        "id": file_id,
        "snapshot": view.snapshot,
        "text": row["text"],
        "scope": row["scope"],
        "study": row["study"],
        "status": state["status"],
        "key": row.get("key"),
        "declared_origin": row.get("declared_origin"),
        "selection": {k: row.get(k) for k in ("artifact", "run", "node", "output")},
        "occurrence": {
            "id": occurrence,
            "producer": producer,
            **_artifact_origin(view, occurrence),
        },
        "bytes": _bytes(view, row),
        "withdrawals": _withdrawals(review, file_id),
        "scoped_withdrawals": review.withdrawn_siblings(row),
        "discredits": direct,
        "upstream_discredits": upstream,
        "interpretations": interpretations,
        "reinterprets": row.get("reinterprets"),
        "reason": row.get("reason"),
        "acknowledges": row.get("acknowledges", []),
        "workflow": _workflow(view, row) if "run" in row else None,
        "original_producer": _producer(view, producer) if producer else None,
        "provenance": "recorded_receipts",
    }
    if row["artifact"] != occurrence:
        result["selection"]["reused"] = _artifact_origin(view, row["artifact"])
    if "issue" in state:
        result["issue"] = state["issue"]
    return result


# --- Plans -------------------------------------------------------------------


def _input(science, review, path, ref):
    if isinstance(ref, dict):
        return {"path": path, "kind": "upstream", "node": ref["step"], "output": ref["output"]}
    row = review.view.get(ref)
    if row["kind"] == _FILE:
        state = review.status(ref)
        return {
            "path": path,
            "kind": "file",
            "id": ref,
            "artifact": row["artifact"],
            "sha256": row["sha256"],
            "scope": row["scope"],
            "occurrence": _occurrence(review.view, row["artifact"])[0],
            "status": state["status"],
            **({"issue": state["issue"]} if "issue" in state else {}),
        }
    return {
        "path": path,
        "kind": "bytes",
        "id": ref,
        "sha256": row["blob"],
        "occurrence": _occurrence(review.view, ref)[0],
        "scoped": False,
        "discredits": review.discredited(ref),
        "note": "Byte-only input. Withdrawing an interpretation does not reach this plan.",
    }


def _executable(pin):
    check = {"path": pin["executable"], "target": pin["executable_target"]}
    try:
        target, sha = capture._executable(pin["executable"])
    except Error as exc:
        return {**check, "present": False, "error": {"code": exc.code, "message": str(exc)}}
    return {
        **check,
        "present": True,
        "target_matches": target == pin["executable_target"],
        "digest_matches": sha == pin["executable_digest"],
    }


def preview(plan):
    """Show what a launch would stage and run, and why it would be refused. Runs nothing."""
    science, row = plan.science, plan.record
    review = _review(science)
    state = review.status(plan.id)
    blockers = []
    if state["status"] != "available":
        blockers.append(
            {
                "code": "plan_unavailable",
                "message": state.get("issue") or f"Plan is {state['status']}",
            }
        )
    if row["engine"] == "native":
        from .pool.experiments import preview as pool_preview

        limits, entries, details = pool_preview(row, _executable, blockers)
    else:
        try:
            dispatch.require_local(row["engine"])
        except Error as exc:
            blockers.append({"code": exc.code, "message": str(exc)})
        limits = {"jobs": row["jobs"], "stage_seconds": row["stage_seconds"]}
        details, entries = {}, []
        for entry in row["stages"]:
            stage = dispatch.Stage(**entry)
            pin = row["materials"][stage.id]
            entries.append((stage, pin, _executable(pin), {}))
    policy = Policy(**row["policy"])
    stages = []
    unavailable = set()
    for stage, pin, check, stage_details in entries:
        step = stage.step
        inputs = [_input(science, review, p, r) for p, r in step.get("inputs", {}).items()]
        for item in inputs:
            if item.get("status", "available") != "available" or item.get("discredits"):
                unavailable.add(item["id"])
                blockers.append(
                    {
                        "code": "input_unavailable",
                        "node": stage.id,
                        "path": item["path"],
                        "message": item.get("issue") or f"Input {item['id']} is unavailable",
                    }
                )
        if not (check["present"] and check["target_matches"] and check["digest_matches"]):
            blockers.append(
                {
                    "code": "experiment_drift",
                    "node": stage.id,
                    "message": f"Executable {pin['executable']} differs from the saved plan",
                }
            )
        sources = [
            {
                "path": f["path"],
                "blob": f["blob"],
                "role": role,
                "present": science.store.blob_present(f["blob"]),
            }
            for role in ("code", "inputs")
            for f in pin[role]
        ]
        for f in sources:
            if not f["present"]:
                blockers.append(
                    {"code": "missing_blob", "node": stage.id, "message": f"Missing {f['path']}"}
                )
        rule = policy.reuse.get(step["name"], policy.reuse.get("*", {"mode": "fresh"}))
        stages.append(
            {
                "id": stage.id,
                "name": step["name"],
                "argv": step["argv"],
                "dependencies": stage.dependencies,
                "inputs": inputs,
                "sources": sources,
                "outputs": sorted(step.get("outputs", [])),
                "conditions": step.get("conditions"),
                "probes": stage.probes,
                "reuse": rule["mode"],
                "executable": check,
            }
        )
        stages[-1].update(stage_details)
    return {
        "plan": plan.id,
        **details,
        "text": row["text"],
        "scope": row["scope"],
        "study": row["study"],
        "engine": row["engine"],
        "status": state["status"],
        "snapshot": review.view.snapshot,
        "launchable": not blockers,
        "stage_effects": (
            [stage_effects.blocked_recipe(review, row, unavailable)]
            if state["status"] != "available"
            else []
        ),
        "blockers": blockers,
        "policy": row["policy"],
        "limits": {
            **limits,
            "launch_timeout": LAUNCH_TIMEOUT,
            "max_stream_bytes": capture.MAX_STREAM_BYTES,
        },
        "stages": stages,
        "history": plan.history(),
        "unchecked": [
            "Shared libraries, worker probes and devices are observed only at launch",
            "Program behaviour and the files a program actually reads",
        ],
    }


def _tail(data, size):
    text = data[-LOG_LIMIT:].decode("utf-8", "replace")
    lines = text.splitlines()[-LOG_LINES:]
    return {
        "excerpt": "\n".join(lines),
        "bytes": size,
        "truncated": size > LOG_LIMIT or len(text.splitlines()) > LOG_LINES,
    }


def _log_tail(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(path.parent, flags | os.O_DIRECTORY)
    try:
        fd = os.open(path.name, flags, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Expected a regular manager log")
        offset = max(0, info.st_size - LOG_LIMIT)
        return _tail(os.pread(fd, info.st_size - offset, offset), info.st_size)
    finally:
        os.close(fd)


class _Excerpt:
    """Keep the tail while verifying the complete captured stream."""

    def __init__(self):
        self.data = b""

    def write(self, chunk):
        self.data = (self.data + chunk[-LOG_LIMIT:])[-LOG_LIMIT:]
        return len(chunk)


def _stream(view, execution, stream):
    for row in view.related("artifact", execution):
        if (
            row.get("execution") == execution
            and row.get("stream") == stream
            and row["origin"] == "captured"
        ):
            try:
                tail = _Excerpt()
                size = capture.copy_artifact(view, row, tail, diagnostic=True)
                return {"artifact": row["id"], **_tail(tail.data, size)}
            except Error as exc:
                return {"artifact": row["id"], "error": {"code": exc.code, "message": str(exc)}}
    return None


def _diagnostics(plan, name):
    """Collect structured evidence of a failed launch from the records and the manager log."""
    store = plan.science.store
    view = View(store)
    row = plan.record
    result = {"plan": plan.id, "name": name, "submissions": []}
    for sub in view.by_kind["submission"]:
        if sub["study"] != row["study"] or sub["run_id"] != name:
            continue
        info = {"id": sub["id"], "plan": plan.id in sub["parents"], "nodes": {}, "failures": []}
        for failure in view.by_kind["manager_failure"]:
            if failure["submission"] != sub["id"]:
                continue
            entry = {"id": failure["id"], "reason": failure["reason"]}
            log = Path(failure["attempt_dir"]) / "manager.log"
            try:
                entry["log"] = {"path": str(log), **_log_tail(log)}
            except OSError as exc:
                entry["log"] = {"path": str(log), "error": str(exc)}
            info["failures"].append(entry)
        info["runs"] = sorted(
            r["id"] for r in view.by_kind["manager_run"] if r["submission"] == sub["id"]
        )
        if sub["engine"] == "native":
            info["directory"] = sub["directory"]
            if info["plan"]:
                try:
                    status = plan.open_pool(name).status()
                    info["status"] = status["status"]
                    info["nodes"] = {
                        k: {"status": v, "error": status["failures"].get(k)}
                        for k, v in status["statuses"].items()
                    }
                except (Error, OSError) as exc:
                    info["error"] = str(exc)
            result["submissions"].append(info)
            continue
        for node in sub["stages"]:
            study = f"{sub['study']}/stage/{node}"
            try:
                steps = workflow.status(store, study, sub["id"])["steps"]
            except Error as exc:
                state = "not_started" if exc.code == "not_found" else "unknown"
                info["nodes"][node] = {"status": state, "reason": exc.code, "message": str(exc)}
                continue
            states = []
            for step in steps:
                state = {
                    k: step[k]
                    for k in ("request", "attempt", "execution", "status", "cached", "error")
                }
                execution = view.records.get(step["execution"]) if step["execution"] else None
                if execution:
                    state.update(
                        exit_code=execution.get("exit_code"),
                        signal=execution.get("signal"),
                        original_producer=_producer(view, execution["id"]),
                        producer_elapsed_ns=execution.get("elapsed_ns"),
                        stderr=_stream(view, execution["id"], "stderr"),
                    )
                states.append(state)
            info["nodes"][node] = {"steps": states}
        result["submissions"].append(info)
    return result


def _require_launchable(plan, name):
    require(nonempty(name), "Supply a run name", "invalid_argument")
    info = preview(plan)
    if info["blockers"]:
        first = info["blockers"][0]
        raise DiagnosticError(
            first["code"],
            first["message"],
            {"plan": plan.id, "name": name, "blockers": info["blockers"], "submissions": []},
        )


def _launch_error(plan, name, code, message):
    try:
        details = _diagnostics(plan, name)
    except (Error, OSError) as exc:
        # A second read failure must not hide the original launch error.
        details = {"plan": plan.id, "name": name, "submissions": [], "inspection_error": str(exc)}
    return DiagnosticError(code, message, details)


def _diagnosed(plan, name, call):
    try:
        return call()
    except DiagnosticError:
        raise
    except Error as exc:
        raise _launch_error(plan, name, exc.code, exc.message) from exc
    except subprocess.TimeoutExpired as exc:
        raise _launch_error(
            plan, name, "manager_timeout", f"The scheduler exceeded {exc.timeout} seconds"
        ) from exc
    except OSError as exc:
        raise _launch_error(plan, name, "launch_failed", str(exc)) from exc


def launch(plan, name, **kwargs):
    """Run a saved plan under a run name and return the manager-run ID.

    Refuses before any submission when ``preview`` reports a blocker. Every
    failure is a ``DiagnosticError`` whose ``diagnostics`` holds the records
    found for that name and bounded log excerpts.
    """
    _require_launchable(plan, name)
    return _diagnosed(plan, name, lambda: plan.run(name, **kwargs))


def _launch_failure(error):
    """Distinguish a worker's terminal receipt from loss of the coordinator."""
    details = error.diagnostics
    if "blockers" in details or error.code not in {
        "corrupt",
        "io_error",
        "manager_failed",
        "manager_timeout",
        "launch_failed",
        "run_failed",
        "incomplete_graph",
        "unknown_outcome",
        "missing_pool",
        "pool_busy",
    }:
        return
    error.result = {
        "plan": details["plan"],
        "name": details["name"],
        "outcome": "unknown_outcome",
    }
    submissions = [s for s in details["submissions"] if s["plan"]]
    if len(submissions) != 1:
        return
    sub = submissions[0]
    error.result.update(submission=sub["id"], runs=sub["runs"])
    if error.code in {"corrupt", "io_error"}:
        return  # Keep the original diagnostic and avoid inferring success from a partial read.
    statuses = {
        step["status"] for node in sub["nodes"].values() for step in node.get("steps", [node])
    }
    uncertain = statuses.intersection(
        {
            "unknown", "unknown_outcome", "pending", "running", "needs_resume",
            "interrupted", "worker_error",
        }
    )
    if uncertain or sub.get("status") == "unknown_outcome":
        outcome = "unknown_outcome"
    elif statuses.intersection({"failed", "timeout", "output_error", "launch_failed"}):
        outcome = "execution_failed"
    elif sub.get("status") in {"incomplete", "budget_exhausted", "cancelled"}:
        outcome = "incomplete"
    else:
        outcome = "unknown_outcome"
    error.result.update(outcome=outcome, nodes=sub["nodes"])
    if outcome != "incomplete":
        details["manager_error"] = error.code
        error.code = outcome


def launch_report(plan, name, **options):
    """Report only timings attributable to this launch, including a resumed pool."""
    prior = next((h for h in plan.history() if h["name"] == name), None)
    completed, attempts = set(), set()
    if prior and plan.record["engine"] == "native":
        try:
            state = plan.open_pool(name)._read()
        except (Error, OSError):
            # Preparation itself may have been interrupted. The pool verifies
            # the saved journal before allowing any continuation.
            attempts = None
        else:
            completed = {k for k, row in state.nodes.items() if row["status"] == "succeeded"}
            attempts = state.tokens
    try:
        key = launch(plan, name, **options)
    except DiagnosticError as error:
        _launch_failure(error)
        raise
    try:
        return _launch_receipt(plan, name, key, prior, completed, attempts)
    except (Error, OSError) as exc:
        # The manager has already published this run. Keep its ID even if
        # inspecting the receipt is no longer possible.
        error = _launch_error(plan, name, getattr(exc, "code", "io_error"), str(exc))
        error.result = {"plan": plan.id, "name": name, "id": key, "outcome": "published"}
        for sub in error.diagnostics["submissions"]:
            if sub["plan"] and key in sub["runs"]:
                error.result["submission"] = sub["id"]
                break
        raise error from exc


def _launch_receipt(plan, name, key, prior, completed, attempts):
    view = View(plan.science.store)
    run = dispatch.inspect_run(view, key)
    nodes = {}
    for node, step in run["nodes"].items():
        producer = _producer(view, step["execution"])
        recovered = step["duplicate"] or node in completed
        if run["engine"] == "native" and not step["cached"]:
            token = view.get(producer["attempt"])["nonce"]
            recovered = recovered or attempts is None or token in attempts
        fresh = step["fresh"] and not recovered
        nodes[node] = {
            **step,
            "original_producer": producer,
            "recovered": recovered,
            "fresh": fresh,
            "elapsed_ns": step["elapsed_ns"] if fresh else None,
        }
    return {
        **run,
        "nodes": nodes,
        "plan": plan.id,
        "name": name,
        "outcome": "succeeded",
        "resumed": prior is not None,
        "recovered": any(n["recovered"] for n in nodes.values()),
        "cached": any(n["cached"] for n in nodes.values()),
        "fresh_timings_ns": {k: v["elapsed_ns"] for k, v in nodes.items() if v["fresh"]},
    }


def launch_slurm(plan, name, directory, *, timeout=LAUNCH_TIMEOUT, poll_seconds=SLURM_POLL):
    """Submit a saved pool to Slurm, follow it and publish the final run.

    Unlike ``launch``, this calls ``sbatch``. Workers read only the shared
    queue ``directory``. The project database is used only on this
    host, before submission and at publication. On a deadline or an incomplete
    queue the jobs are left as they are and the diagnostics name the queue.
    """
    from .pool import slurm

    require(
        type(timeout) is int and timeout > 0,
        "Supply a positive timeout in seconds",
        "invalid_argument",
    )
    require(
        type(poll_seconds) in (int, float) and 0 < poll_seconds <= timeout,
        "Supply a positive poll interval no longer than the timeout",
        "invalid_argument",
    )
    require(plan.record["engine"] == "native", "Slurm runs need a saved pool", "invalid_argument")
    _require_launchable(plan, name)

    def follow():
        pool = plan.prepare_pool(name, directory=directory)
        state = slurm.submit(pool, follow=True, poll_seconds=poll_seconds, timeout=timeout)
        if state["reason"] == "timeout":
            raise DiagnosticError(
                "manager_timeout",
                f"Slurm workers did not finish within {timeout} seconds. "
                f"Jobs may still be queued for {pool.directory}.",
                {**_diagnostics(plan, name), "slurm": state},
            )
        if not state["complete"]:
            raise DiagnosticError(
                "incomplete_graph",
                f"Slurm submission stopped ({state['reason']}). Inspect {pool.directory}.",
                {**_diagnostics(plan, name), "slurm": state},
            )
        run = pool.publish(plan.science.store)
        if run["status"] != "succeeded":
            raise DiagnosticError(
                "run_failed",
                f"Native run {run['id']} ended with status {run['status']}",
                {**_diagnostics(plan, name), "slurm": state},
            )
        return run["id"]

    return _diagnosed(plan, name, follow)


# --- Reproduction ------------------------------------------------------------


def _filesystem(path):
    """Return the type of the mounted filesystem that holds ``path``, if known."""
    path = Path(path).resolve()
    depth, kind = -1, None
    for _, point, fstype, _ in mounts():
        mount = Path(point)
        if path.is_relative_to(mount) and len(mount.parts) > depth:
            depth, kind = len(mount.parts), fstype
    return kind


def _slurm_options(store, destination, slurm):
    """Check an explicit cluster request before anything is copied or submitted."""
    require(
        isinstance(slurm, dict)
        and "directory" in slurm
        and set(slurm) <= {"directory", "poll_seconds", "pool"},
        "Supply slurm as {directory, poll_seconds, pool}",
        "invalid_argument",
    )
    queue = slurm["directory"]
    require(
        isinstance(queue, (str, Path)) and nonempty(str(queue)) and Path(queue).is_absolute(),
        "Supply an absolute shared queue directory",
        "invalid_argument",
    )
    queue = Path(queue).resolve()
    target = Path(destination).absolute().resolve()
    require(
        not queue.is_relative_to(target)
        and not target.is_relative_to(queue)
        and not queue.is_relative_to(store.path.resolve()),
        "Keep the queue directory apart from the copy and outside .praxic",
        "invalid_argument",
    )
    # Workers only see the queue. The copy's SQLite database stays on this host.
    fstype = _filesystem(target.parent)
    require(
        fstype not in _SHARED_FILESYSTEMS,
        f"Keep the evidence copy on a local filesystem, not {fstype}. Only the queue is shared.",
        "invalid_argument",
    )
    pool = slurm.get("pool") or {}
    require(isinstance(pool, dict), "Supply pool settings as a mapping", "invalid_argument")
    require(
        "sharing" not in pool or pool["sharing"] is None,
        "A fresh reproduction cannot join a shared computation directory",
        "invalid_argument",
    )
    poll = slurm.get("poll_seconds", SLURM_POLL)
    require(
        type(poll) in (int, float) and poll > 0,
        "Supply a positive poll interval",
        "invalid_argument",
    )
    return {
        "directory": queue,
        "poll_seconds": poll,
        "pool": pool,
    }


def reproduce(
    science,
    run_id,
    destination,
    *,
    snapshot,
    name,
    timeout=LAUNCH_TIMEOUT,
    env=None,
    slurm=None,
):
    """Repeat a saved run with fresh execution on a scratch copy of the project.

    The original project is only read. The copy derives a local plan that
    requests fresh execution of every stage, runs it under ``name`` and confirms
    that each node has a new producer. Outputs are compared byte for byte per
    stage and path. Logical comparisons of selected values are separate.

    ``slurm={"directory": queue}`` runs a saved pool's copy through ``sbatch``
    instead of local workers. Without it nothing is submitted to Slurm. The
    optional ``pool`` mapping adjusts cluster settings of the copy, such as
    ``classes`` or ``partitions``. ``poll_seconds`` sets the accounting interval.
    """
    require(nonempty(name), "Supply a run name", "invalid_argument")
    store = science.store
    if slurm is not None:
        slurm = _slurm_options(store, destination, slurm)
        require(env is None, "Pool commands use the declared environment", "invalid_argument")
    view = View(store)
    view.require_complete()
    require(
        view.snapshot == snapshot,
        "Record inventory differs from the requested snapshot",
        "snapshot_mismatch",
    )
    original = dispatch.inspect_run(view, run_id)
    native = original["engine"] == "native"
    require(
        native or slurm is None,
        "Slurm reproduction needs a saved worker pool",
        "invalid_argument",
    )
    if native:
        require(
            original["complete"] and original["status"] == "succeeded",
            "Reproduction requires a complete successful pool publication",
            "incomplete_graph",
        )
    submission = view.get(original["submission"])
    plans = experiments.plan_ids(view, submission)
    require(len(plans) == 1, "The run has no saved plan to reproduce", "no_saved_plan")
    if slurm is not None:
        from .pool.experiments import settings

        # Reject cluster settings before anything is copied.
        row = typed(view, plans[0], experiments.KIND)
        settings(store, row, Policy(**row["policy"]), {"sharing": None, **slurm["pool"]})
    from .handoff import rebuild

    root = rebuild(store, destination, snapshot=snapshot)["destination"]
    copy = Science(root, study=submission["study"])
    plan = copy.open_experiment(plans[0])
    saved = asdict(Policy(**plan.record["policy"]))
    policy = Policy(**{**saved, "reuse": {"*": {"mode": "fresh"}}})
    if native:
        # A shared computation directory could hand back another submission's result.
        changes = {"sharing": None, **(slurm["pool"] if slurm else {})}
        local = plan.configure(policy=policy, pool=changes)
    else:
        local = plan.configure(policy=policy)
    if slurm is None:
        fresh_id = launch(local, name, timeout=timeout, env=env)
    else:
        fresh_id = launch_slurm(
            local, name, slurm["directory"], timeout=timeout, poll_seconds=slurm["poll_seconds"]
        )
    fresh = dispatch.inspect_run(copy.store, fresh_id)
    if native:

        def inventory(report):
            return {k: sorted(v["outputs"]) for k, v in report["nodes"].items()}

        if inventory(original) != inventory(fresh):
            raise DiagnosticError(
                "reproduction_failed",
                "The pool released a different task or output inventory",
                {"run": fresh_id, "original": inventory(original), "fresh": inventory(fresh)},
            )
    before = set(view.inventory)
    producers, outputs = {}, {}
    for node, old in original["nodes"].items():
        new = fresh["nodes"][node]
        reasons = []
        if not new["fresh"]:
            reasons.append("cached" if new["cached"] else "duplicate")
        if new["producer"] != new["request"]:
            reasons.append("producer_differs_from_request")
        for field in ("execution", "worker", "request"):
            if new[field] in before:
                reasons.append(f"{field}_predates_reproduction")
        producers[node] = {
            "original": {k: old[k] for k in ("execution", "producer", "worker", "fresh", "cached")},
            "fresh": {
                k: new[k] for k in ("execution", "producer", "worker", "request", "elapsed_ns")
            },
            "confirmed": not reasons,
            "reasons": reasons,
        }
        outputs[node] = {}
        for path, artifact in old["outputs"].items():
            a = view.get(artifact)
            b = copy.store.get(new["outputs"][path])
            outputs[node][path] = {
                "original": {"artifact": artifact, "sha256": a["blob"]},
                "fresh": {"artifact": b["id"], "sha256": b["blob"]},
                "bytes_equal": a["blob"] == b["blob"],
            }
    require(
        View(store).snapshot == snapshot,
        "The original project changed during reproduction",
        "snapshot_mismatch",
    )
    return {
        "original": run_id,
        "run": fresh_id,
        "root": str(root),
        "executor": "local" if slurm is None else "slurm",
        **({"queue": str(slurm["directory"])} if slurm else {}),
        "plan": local.id,
        "source_plan": plans[0],
        "snapshot": snapshot,
        "fresh": all(p["confirmed"] for p in producers.values()),
        "identical": all(o["bytes_equal"] for node in outputs.values() for o in node.values()),
        "producers": producers,
        "outputs": outputs,
        "original_preserved": True,
    }

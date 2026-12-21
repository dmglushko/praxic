"""Opt-in reuse of verified workflow step results.

A ``cache_binding`` names one successful producer execution and its captured
artifacts under a study-scoped slot: the content key of the producer's
``identity`` or, when a step gives ``cache_name``, that explicit name. Bindings
are append-only. A refresh appends a binding that ``supersedes`` the head; a
slot with several heads is ambiguous and refused. A ``cache_hit`` records that
a new request reused a binding, with any identity ``drift`` and no timing.

Every lookup re-reads the producer request, execution, artifacts and blob
bytes, and refuses (``corrupt``) rather than reuse anything it cannot verify.
A newer binding could be missing. Lookup and publication reject gaps in
publication order and check the binding records they read.

Two independent worker pools can freeze the same empty slot. The first
publisher owns the study head. A later producer in the other pool remains
available to its own recorded followers via a pool-scoped binding. A
different pool can cite that private binding only through a recorded
shared claim from the same opted-in study and sharing directory.

The caller holds the study lock around ``publish`` and ``hit`` and passes a
view built under that lock. Policy (``off``, ``read_only``, ``refresh``) is
applied by the caller; this module only refuses publish outside ``use`` and
``refresh``.
"""

from __future__ import annotations

from .capture import STREAMS
from .records import nonempty, require
from .store import Error, canonical, digest, parse

__all__ = ["IDENTITY", "hit", "identity", "key", "lookup", "publish"]

# Request fields that can change what a step produces.
IDENTITY = (
    "argv",
    "code",
    "conditions",
    "environment",
    "executable",
    "executable_digest",
    "executable_target",
    "inputs",
    "output_limit",
    "stream_limit",
    "outputs",
    "timeout_ms",
)
REUSE = ("use", "read_only")
PUBLISH = ("use", "refresh")


def _bad(message):
    raise Error("invalid_argument", message)


def _files(entries, what):
    if not isinstance(entries, list):
        _bad(f"{what} must be a list")
    result = []
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("path"), str)
            or not isinstance(entry.get("blob"), str)
        ):
            _bad(f"{what} entries need a path and blob")
        result.append({"path": entry["path"], "blob": entry["blob"]})
    return sorted(result, key=lambda f: (f["path"], f["blob"]))


def identity(request: dict) -> dict:
    """Return the output-affecting fields of a request in canonical form.

    Excludes the source ``cwd`` (steps run in fresh staging directories),
    workflow, step, occurrence, cache settings and annotations. Optional
    ``artifact`` IDs on inputs are ignored; only paths and blobs count.
    """
    if not isinstance(request, dict):
        _bad("request must be a dict")
    # Older local receipts pinned one limit for files and diagnostics. Adding
    # the new key while reading them would invalidate their content addresses.
    fields = IDENTITY
    if "stream_limit" not in request and request.get("output_limit") == 16 << 20:
        fields = tuple(k for k in fields if k != "stream_limit")
    missing = [k for k in fields if k not in request]
    if missing:
        _bad(f"request lacks identity fields: {', '.join(missing)}")
    result = {k: request[k] for k in fields}
    result["code"] = _files(request["code"], "code")
    result["inputs"] = _files(request["inputs"], "inputs")
    outputs = request["outputs"]
    if not isinstance(outputs, list) or not all(isinstance(o, str) for o in outputs):
        _bad("outputs must be a list of filenames")
    result["outputs"] = sorted(outputs)
    canonical(result)
    return result


def key(request: dict) -> str:
    """Return the content key: the SHA-256 of the canonical identity."""
    return digest(canonical(identity(request)))


def _drift(a: dict, b: dict) -> list[str]:
    return sorted(
        k
        for k in a.keys() | b.keys()
        if k not in a or k not in b or canonical(a[k]) != canonical(b[k])
    )


# --- Verification -------------------------------------------------------------


def _check(condition, message):
    require(condition, message, "corrupt")


def _get(source, record_id, kind):
    _check(isinstance(record_id, str), f"missing {kind} reference")
    try:
        record = source.get(record_id)
    except Error as exc:
        raise Error("corrupt", f"cannot read {kind} {record_id}: {exc}") from None
    _check(record["kind"] == kind, f"expected {kind} at {record_id}, got {record['kind']}")
    return record


def _verify(source, study, request_id, execution_id, artifacts):
    """Check that a producer succeeded completely and every reused byte is intact."""
    request = _get(source, request_id, "request")
    execution = _get(source, execution_id, "execution")
    _check(request["study"] == study and execution["study"] == study, "cross-study producer")
    _check(request.get("trial") is None, "a benchmark trial cannot produce cached results")
    _check(
        execution.get("request") == request_id and request_id in execution["parents"],
        "execution belongs to a different request",
    )
    attempt = _get(source, execution.get("attempt"), "attempt")
    _check(
        attempt.get("request") == request_id and attempt["id"] in execution["parents"],
        "execution attempt belongs to a different request",
    )
    _check(
        execution.get("status") == "succeeded" and execution.get("exit_code") == 0,
        f"producer execution {execution_id} did not succeed",
    )
    outputs = execution.get("outputs")
    _check(isinstance(outputs, dict), "producer execution recorded no outputs")
    try:
        pinned = identity(request)
        # A named hit may point to different inputs than the current request.
        # Check the producer's archive even when its output still exists.
        for sha in dict.fromkeys(entry["blob"] for entry in pinned["code"] + pinned["inputs"]):
            source.blob_size(sha)
    except Error as exc:
        raise Error("corrupt", f"producer request {request_id}: {exc}") from None
    _check(
        sorted(outputs) == pinned["outputs"], "producer outputs differ from its declared outputs"
    )
    expected = {name: execution.get(name + "_blob") for name in STREAMS}
    _check(not set(expected) & set(outputs), "an output uses a reserved stream name")
    expected.update(outputs)
    _check(isinstance(artifacts, dict), "artifacts must be a map")
    _check(set(artifacts) == set(expected), "artifacts do not cover the streams and outputs")
    for name in STREAMS:
        _check(execution.get(name + "_truncated") is False, f"{name} was truncated")
    for name, artifact_id in sorted(artifacts.items()):
        artifact = _get(source, artifact_id, "artifact")
        stream = name if name in STREAMS else "file"
        _check(
            artifact.get("origin") == "captured"
            and artifact.get("execution") == execution_id
            and artifact["parents"] == [execution_id]
            and artifact.get("stream") == stream
            and artifact.get("source") == (None if stream != "file" else name)
            and artifact.get("truncated") is False
            and artifact.get("imported_ns") is None,
            f"artifact {artifact_id} is not the original capture of {name}",
        )
        _check(artifact.get("blob") == expected[name], f"artifact for {name} cites other bytes")
        try:
            source.blob_size(artifact["blob"])
        except Error as exc:
            raise Error("corrupt", f"bytes of {name} are unusable: {exc}") from None
    return request, execution


# --- Bindings -------------------------------------------------------------------


def _check_binding(row):
    fields = ("key", "cache_name", "request", "execution", "artifacts", "supersedes", "reason")
    _check(all(f in row for f in fields), f"malformed binding {row['id']}")
    _check(
        nonempty(row["key"]) and (row["cache_name"] is None or nonempty(row["cache_name"])),
        f"invalid cache slot in binding {row['id']}",
    )
    artifacts = row["artifacts"]
    _check(isinstance(artifacts, dict), f"malformed binding {row['id']}")
    cited = {row["request"], row["execution"], *artifacts.values()}
    if row["supersedes"] is not None:
        cited.add(row["supersedes"])
        _check(nonempty(row["reason"]), f"binding {row['id']} supersedes without a reason")
    if "pool" in row:
        _check(
            nonempty(row["pool"]) and row["supersedes"] is None,
            "Invalid pool-scoped binding",
        )
    _check(row["parents"] == sorted(cited), f"binding {row['id']} has inconsistent parents")


def _slot_of(request):
    name = request.get("cache_name")
    if name is not None and not nonempty(name):
        _bad("cache_name must be a nonempty string or None")
    return name, None if name is not None else key(request)


def _in_slot(row, name, content):
    if name is not None:
        return row["cache_name"] == name
    return row["cache_name"] is None and row["key"] == content


def _slot(view, study, name, content):
    """Return (bindings in the slot, the unique head or None)."""
    view.require_complete()
    bindings = [b for b in view.by_kind["cache_binding"] if b["study"] == study]
    for row in bindings:
        _check_binding(row)
    rows = [b for b in bindings if "pool" not in b and _in_slot(b, name, content)]
    ids = {b["id"] for b in rows}
    superseded = set()
    for row in bindings:
        if row["supersedes"] is None:
            continue
        _check(
            (row["id"] in ids) == (row["supersedes"] in ids),
            f"binding {row['id']} supersedes across slots",
        )
        superseded.add(row["supersedes"])
    heads = [b for b in rows if b["id"] not in superseded]
    if len(heads) > 1:
        raise Error(
            "ambiguous_binding",
            f"cache slot has competing heads: {', '.join(sorted(b['id'] for b in heads))}",
        )
    return rows, (heads[0] if heads else None)


def _study(request):
    study = request.get("study") if isinstance(request, dict) else None
    if not nonempty(study):
        _bad("request must name its study")
    return study


def lookup(view, request: dict):
    """Return the verified head binding for a prospective request, or None on a miss.

    Without ``cache_name`` a hit requires an identical identity, so ``drift``
    is empty. With ``cache_name`` the named binding is used despite drift,
    which lists the identity fields that differ; differing output filenames
    raise ``cache_incompatible``. Unverifiable bindings raise ``corrupt``.
    """
    study = _study(request)
    if request.get("trial") is not None:
        _bad("benchmark trials cannot reuse cached results")
    wanted = identity(request)
    name, content = _slot_of(request)
    _, head = _slot(view, study, name, content)
    if head is None:
        return None
    producer, _ = _verify(view, study, head["request"], head["execution"], head["artifacts"])
    original = identity(producer)
    _check(head["key"] == digest(canonical(original)), f"binding {head['id']} has a stale key")
    _check(head["cache_name"] == producer.get("cache_name"), f"binding {head['id']} renamed")
    if original["outputs"] != wanted["outputs"]:
        raise Error(
            "cache_incompatible",
            f"cache name {name!r} produced {original['outputs']}, not {wanted['outputs']}",
        )
    drift = _drift(original, wanted)
    _check(name is not None or not drift, "content key collision")
    return {"binding": head, "drift": drift, "artifacts": dict(head["artifacts"])}


def _stored(store, record, kind):
    if not isinstance(record, dict):
        _bad(f"{kind} must be a record dict")
    stored = _get(store, record.get("id"), kind)
    if stored != record:
        raise Error("record_mismatch", f"{kind} differs from stored record {stored['id']}")
    return stored


def publish(store, view, request: dict, execution: dict, artifacts: dict) -> dict:
    """Bind a fresh, successful execution of ``request`` and return the binding.

    Replaying the publish of an execution that is already bound in the slot
    returns that binding, even if it was superseded since. Under ``use`` an
    existing head from another execution raises ``binding_exists``; only
    ``refresh`` (with ``refresh_reason``) supersedes, and it refuses with
    ``stale_producer`` when the head's producer finished later.
    """
    request = _stored(store, request, "request")
    execution = _stored(store, execution, "execution")
    study = _study(request)
    mode = request.get("cache")
    if mode not in PUBLISH:
        _bad(f"cache mode {mode!r} does not publish")
    reason = request.get("refresh_reason")
    if mode == "refresh" and not nonempty(reason):
        _bad("refresh requires a nonempty refresh_reason")
    for row in view.related("cache_hit", request["id"]):
        if row.get("request") == request["id"]:
            raise Error("cache_hit_producer", "a request served from cache cannot be bound")
    _verify(store, study, request["id"], execution["id"], artifacts)
    name, content = _slot_of(request)
    rows, head = _slot(view, study, name, content)
    for row in rows:
        if row["execution"] == execution["id"]:
            return row
    if head is not None and mode == "use":
        raise Error("binding_exists", f"cache slot is already bound by {head['id']}")
    if head is not None:
        current = _get(view, head["execution"], "execution")
        if (current.get("finished_ns") or 0) > (execution.get("finished_ns") or 0):
            raise Error(
                "stale_producer", f"binding {head['id']} holds a later result; not superseding"
            )
    fields = {
        "key": key(request),
        "cache_name": name,
        "request": request["id"],
        "execution": execution["id"],
        "artifacts": dict(artifacts),
        "supersedes": head["id"] if head else None,
        "reason": reason if mode == "refresh" else None,
    }
    parents = [request["id"], execution["id"], *artifacts.values()]
    return store.add(
        "cache_binding", study, fields, parents=parents + ([head["id"]] if head else [])
    )


def _pool_scope(source, binding, producer, pool, shared):
    """Only an explicit shared claim can take a private binding outside its pool."""
    origin = producer.get("pool")
    if "pool" in binding:
        _check(
            nonempty(origin)
            and binding["pool"] == origin
            and (pool == origin or shared is not None),
            "A private cache binding cannot leave its pool without a shared claim",
        )
    if shared is None:
        return
    _check(
        isinstance(shared, dict)
        and shared.keys() == {"submission", "task", "token", "native"}
        and nonempty(shared["native"])
        and nonempty(shared["token"])
        and nonempty(pool)
        and pool != origin
        and origin == shared.get("submission")
        and producer.get("node") == shared.get("task")
        and producer.get("cache") == "use"
        and producer.get("cache_name") is None
        and isinstance(producer.get("conditions"), dict)
        and "local_to" not in producer["conditions"],
        "Invalid shared producer",
    )
    owner = _get(source, origin, "submission")
    follower = _get(source, pool, "submission")
    _check(
        owner.get("engine") == follower.get("engine") == "native"
        and owner["study"] == follower["study"] == binding["study"] == producer["study"],
        "Shared producer belongs to another study",
    )

    def sharing_group(plan):
        if hasattr(source, "sharing_group"):
            return source.sharing_group(plan)
        return parse(source.blob(plan)).get("sharing")

    group = sharing_group(owner["plan"])
    _check(
        nonempty(group) and group == sharing_group(follower["plan"]),
        "Shared producer is outside the sharing group",
    )
    execution = _get(source, binding["execution"], "execution")
    attempt = _get(source, execution["attempt"], "attempt")
    _check(
        attempt["request"] == execution["request"] == producer["id"]
        and attempt["nonce"] == shared.get("token"),
        "Shared producer claim does not match the execution",
    )


def hit(store, request: dict, match: dict, *, shared=None) -> dict:
    """Record that ``request`` reuses ``match`` (from ``lookup``). Idempotent for one match."""
    request = _stored(store, request, "request")
    study = _study(request)
    if request.get("cache") not in REUSE:
        _bad(f"cache mode {request.get('cache')!r} does not reuse results")
    if not isinstance(match, dict) or not isinstance(match.get("binding"), dict):
        _bad("match must come from lookup")
    binding = _stored(store, match["binding"], "cache_binding")
    _check_binding(binding)
    name, content = _slot_of(request)
    if binding["study"] != study or not _in_slot(binding, name, content):
        _bad("binding does not serve this request's cache slot")
    producer = _get(store, binding["request"], "request")
    _pool_scope(store, binding, producer, request.get("pool"), shared)
    drift = _drift(identity(producer), identity(request))
    if match.get("drift") != drift or match.get("artifacts") != binding["artifacts"]:
        _bad("match disagrees with its binding")
    fields = {
        "request": request["id"],
        "execution": binding["execution"],
        "binding": binding["id"],
        "cache_name": name,
        "drift": drift,
        "artifacts": dict(binding["artifacts"]),
    }
    return store.add(
        "cache_hit", study, fields, parents=[binding["id"], request["id"], binding["execution"]]
    )


def pool_slot(request, content):
    """Keep explicit names separate from hexadecimal computation digests."""
    name = request.get("cache_name")
    return f"name:{name}" if name is not None else content


def content_heads(view, study):
    """Return only the unnamed study heads."""
    return pool_heads(view, study, names=())


def pool_heads(view, study, *, names):
    """Index the unnamed and requested named heads once for an entire worker pool."""
    view.require_complete()
    rows = {b["id"]: b for b in view.by_kind["cache_binding"] if b["study"] == study}
    superseded = set()
    for row in rows.values():
        _check_binding(row)
        if previous := row["supersedes"]:
            old = rows.get(previous)
            _check(
                old and "pool" not in old and _in_slot(old, row["cache_name"], row["key"]),
                "Missing or inconsistent superseded binding",
            )
            superseded.add(previous)
    heads = {}
    for row in rows.values():
        if "pool" in row or row["id"] in superseded:
            continue
        if row["cache_name"] is not None and row["cache_name"] not in names:
            continue
        slot = pool_slot(row, row["key"])
        if slot in heads:
            raise Error("ambiguous_binding", f"Competing heads for {slot}")
        heads[slot] = row
    return heads


def verify_pool(source, study, binding, slot, *, pool=None, shared=None):
    """Check a pinned binding without consulting later publications."""
    _check_binding(binding)
    request, execution = _verify(
        source, study, binding["request"], binding["execution"], binding["artifacts"]
    )
    _pool_scope(source, binding, request, pool, shared)
    _check(
        binding["study"] == study
        and binding["key"] == key(request)
        and binding["cache_name"] == request.get("cache_name")
        and pool_slot(request, binding["key"]) == slot
        and request.get("cache") in PUBLISH
        and binding["reason"] == request.get("refresh_reason")
        and (request["cache"] != "refresh" or nonempty(binding["reason"])),
        "Unverified pool cache identity",
    )
    return execution


def bind_pool(store, request, execution, artifacts, *, private, supersedes=None):
    """Project one frozen producer. The caller holds the lock and indexes heads once."""
    study = _study(request)
    refresh = request["cache"] == "refresh"
    reason = request.get("refresh_reason")
    name, content = _slot_of(request)
    _check(
        request["cache"] in PUBLISH
        and request.get("pool") in request["parents"]
        and (nonempty(reason) if refresh else reason is None),
        "Invalid pool producer",
    )
    _verify(store, study, request["id"], execution["id"], artifacts)
    parents = [request["id"], execution["id"], *artifacts.values()]
    if supersedes is not None:
        old = _get(store, supersedes, "cache_binding")
        _check(
            refresh
            and not private
            and old["study"] == study
            and "pool" not in old
            and _in_slot(old, name, content),
            "Invalid pool refresh target",
        )
        parents.append(supersedes)
    fields = {
        "key": key(request),
        "cache_name": name,
        "request": request["id"],
        "execution": execution["id"],
        "artifacts": artifacts,
        "supersedes": supersedes,
        "reason": reason,
    }
    if private:
        fields["pool"] = request["pool"]
    return store.add("cache_binding", study, fields, parents=parents)


def verify_hit(view, hit):
    """Check a historical reuse receipt against its binding, independent of today's head."""
    request = _get(view, hit["request"], "request")
    binding = _get(view, hit["binding"], "cache_binding")
    _check_binding(binding)
    producer, execution = _verify(
        view, request["study"], binding["request"], binding["execution"], binding["artifacts"]
    )
    name, content = _slot_of(request)
    _check(
        hit["study"] == binding["study"] == request["study"]
        and request["cache"] in REUSE
        and producer["cache"] in PUBLISH
        and hit["execution"] == execution["id"]
        and hit["parents"] == sorted([request["id"], binding["id"], execution["id"]])
        and hit["artifacts"] == binding["artifacts"]
        and binding["key"] == key(producer)
        and binding["cache_name"] == producer.get("cache_name") == hit["cache_name"] == name
        and _in_slot(binding, name, content)
        and hit["drift"] == _drift(identity(producer), identity(request))
        and (name is not None or not hit["drift"])
        and sorted(request["outputs"]) == sorted(producer["outputs"]),
        "Cache hit differs from its original producer",
    )

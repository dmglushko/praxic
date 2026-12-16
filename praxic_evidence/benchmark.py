"""Write explicit reuse, retry dispositions, coverage witnesses and comparisons."""

import re
import secrets

from . import capture, targets
from .records import SPEEDUP, nonempty, require, typed
from .store import canonical, parse

METHODS = targets.METHODS


def match_slot(store, request, target, info):
    """Reuse across targets is allowed only for the same pinned computation."""
    old = request.get("trial")
    require(isinstance(old, dict), "Source was not a comparison trial")
    for field in ("method", "case"):
        require(old[field] == info[field], f"Different {field} in source trial")
    require(
        info["case"] in target["cases"] and info["method"] in METHODS,
        "Source slot outside the comparison plan",
    )
    expected = target["cases"][info["case"]][info["method"]]
    require(targets.matches(request, expected), "Pinned invocation differs", "invocation_mismatch")
    for file in expected["code"] + expected["inputs"]:
        store.blob(file["blob"])


def reuse(store, study, target, *, artifact, reason, **selection):
    require(nonempty(reason), "Give a reason for reusing a result")
    info = targets.slot(store, study, target, **selection)
    source = typed(store, artifact, "artifact")
    require(
        source["origin"] == "captured" and source["stream"] == "stdout",
        "Reuse requires captured stdout",
    )
    capture.read_artifact(store, source)
    run = typed(store, source["execution"], "execution")
    request = typed(store, run["request"], "request")
    match_slot(store, request, typed(store, target, "target"), info)
    parents = [target, artifact, run["id"]]
    if info["approval"]:
        parents.append(info["approval"])
    return store.add(
        "reuse",
        study,
        {
            "trial": info,
            "artifact": artifact,
            "execution": run["id"],
            "reason": reason,
            "nonce": secrets.token_hex(16),
        },
        parents=parents,
    )


def check_retry(store, initial, replacement):
    first = typed(store, initial, "execution")
    last = typed(store, replacement, "execution")
    require(
        first["status"] in {"failed", "timeout", "launch_failed", "interrupted"},
        "Only a failed execution can be excluded",
    )
    require(last["status"] == "succeeded", "A replacement must have succeeded")
    previous = typed(store, first["request"], "request")
    new = typed(store, last["request"], "request")
    require(
        previous.get("trial") and canonical(previous["trial"]) == canonical(new.get("trial")),
        "Replacement does not match the failed trial",
    )
    require(new["retry_of"] == initial, "Replacement must explicitly retry this execution")
    return previous["trial"]["target"]


def exclude(store, study, execution, *, replacement, reason):
    require(nonempty(reason), "Give a reason for excluding the failed attempt")
    target = check_retry(store, execution, replacement)
    require(typed(store, target, "target")["study"] == study, "Different study")
    return store.add(
        "exclusion",
        study,
        {"target": target, "execution": execution, "replacement": replacement, "reason": reason},
        parents=[execution, replacement, target],
    )


def check_inventory(data, target):
    require(
        isinstance(data, dict) and data.get("target") == target,
        "Expected an inventory for the specified target",
    )
    for key in ("attempts", "reuses"):
        ids = data.get(key)
        require(
            isinstance(ids, list)
            and all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k) for k in ids)
            and len(set(ids)) == len(ids),
            f"Invalid or duplicate IDs in {key}",
        )


def inventory(store, study, target, file, *, source):
    """Pin separately supplied IDs, including ones missing from this store."""
    require(nonempty(source), "Name the source of the inventory")
    require(typed(store, target, "target")["study"] == study, "Different study")
    data = parse(file.read_bytes())
    check_inventory(data, target)
    require(set(data) == {"attempts", "reuses", "target"}, "Unexpected inventory fields")
    return store.add(
        "inventory",
        study,
        {
            "source": source,
            "target": target,
            "attempts": sorted(data["attempts"]),
            "reuses": sorted(data["reuses"]),
        },
        parents=[target],
    )


def compare(store, study, target, *, approval=None, inventory=None, scope="fresh"):
    require(scope in {"fresh", "recorded"}, "Choose recorded or fresh")
    typed(store, target, "target")
    parents = [target]
    for key, kind in ((approval, "approval"), (inventory, "inventory")):
        if key is not None:
            require(
                typed(store, key, kind)["target"] == target,
                f"The {kind} concerns a different target",
            )
            parents.append(key)
    return store.add(
        "claim",
        study,
        {
            "predicate": SPEEDUP,
            "target": target,
            "approval": approval,
            "inventory": inventory,
            "scope": scope,
        },
        parents=parents,
    )

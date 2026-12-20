"""Manual retry admission and unresolved non-repeatable attempts.

A candidate justifies a lookup. Only a full identity check on the assigned
worker can accept a result. The ordinary scheduler can probe more freely.
"""

from .. import flow_cache
from ..records import nonempty, require
from ..store import canonical, digest
from .receipts import check

UNCERTAIN = frozenset(
    {
        "lost",
        "interrupted",
        "worker_error",
        "walltime",
        "killed",
        "oom",
        "invalid_receipt",
        "grant_timeout",
    }
)


def unresolved(row):
    """A retry decision alone cannot resolve the last uncertain execution."""
    return row["status"] == "unknown_outcome" or (
        bool(row["retries"]) and "reuse" not in row and row["attempts"][-1]["status"] in UNCERTAIN
    )


def reported_status(row, status):
    """Preserve v2 projections for decisions recorded before prior tokens existed."""
    if (
        status in ("cancelled", "failed", "blocked")
        and row["retries"]
        and "prior" in row["retries"][-1]
        and unresolved(row)
    ):
        return "unknown_outcome"
    return status


def candidate_key(request, key):
    """Index the parts of a content identity that cannot change on reassignment."""
    conditions = request["conditions"]
    env = request["environment"]
    devices = env["CUDA_VISIBLE_DEVICES"]
    if not conditions["match"] and devices == "-1":
        return key
    identity = flow_cache.identity(request)
    identity["conditions"] = {**conditions, "match": sorted(conditions["match"])}
    stable = dict(env)
    stable.pop("CUDA_DEVICE_ORDER", None)
    stable["CUDA_VISIBLE_DEVICES"] = 0 if devices == "-1" else len(devices.split(","))
    identity["environment"] = stable
    return digest(canonical(identity))


def _lookup(state, name):
    task = state.tasks[name]
    rules = state.policy.reuse
    rule = rules.get(task.step["name"], rules.get("*", {}))
    if rule.get("mode") == "named":
        # Named reuse deliberately allows identity drift. The worker must
        # still match the requested observations before accepting the hit.
        entry = state.bindings.get(flow_cache.pool_slot(rule, None))
        return entry is not None and sorted(entry["outputs"]) == sorted(
            task.step.get("outputs", [])
        )
    if rule.get("mode") != "content":
        return False
    # Foreign tickets may appear after authorization. Never read a live
    # directory to decide whether an archived retry was admissible.
    if state.manifest.get("sharing"):
        return True
    attempt = state.nodes[name]["attempts"][-1]
    key = candidate_key(attempt["request"], attempt["key"])
    return key in state.bindings or key in state.retry_candidates


def check_retry(state, name, reason, *, legacy=False, code="invalid_record"):
    """Fail-fast recovery needs a way forward for every unresolved task."""
    require(
        not state.live and not state.cancellation and name in state.failures and nonempty(reason),
        "Expected an investigated unknown outcome in an idle, uncancelled pool",
        code,
    )
    required = sorted(state.failures) if state.manifest["failure_mode"] == "fail_fast" else (name,)
    for task in required:
        row = state.nodes[task]
        require(
            row["status"] == "unknown_outcome" if legacy else unresolved(row),
            f"Cannot retry after a permanent failure of {task}",
            code,
        )
        require(
            state.tasks[task].resources.local_to is None,
            f"Cannot retry after the local_to allocation for {task} ended",
            code,
        )
        # The lifetime allocation count can be extended, compute and bytes cannot.
        funded = (
            state.affordable(task) if legacy else not state.shortfall(task) or _lookup(state, task)
        )
        require(
            not state.exhausted and funded,
            f"Cannot retry with an exhausted study budget for {task}",
            code,
        )
    return state.nodes[name]["attempts"][-1]["token"]


def check_event(state, event):
    """New decisions always identify the execution the operator investigated."""
    legacy = state.manifest["version"] == 2 and "prior" not in event
    token = check_retry(state, event["task"], event["reason"], legacy=legacy, code="corrupt")
    keys = {"op", "at", "task", "reason"}
    if not legacy:
        keys.add("prior")
        check(event.get("prior") == token, "Retry targets a different attempt")
    check(event.keys() == keys, "Invalid retry decision")

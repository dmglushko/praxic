"""Collected failures and the operations they blocked, independent of delivery notices.

Collection keeps the last failure of an operation in the database, in the same
step as the results. Looking up a result does not scan archives or need a
worker or scheduler. The graph decides if the declaration and inputs still match.
"""

from ..graph import exact


def update(state, pool, batch, manifest, pending, results, report):
    """Only newly collected commands count. Earlier polls can be in this report too."""
    for name in pending:
        task = manifest["tasks"].get(name) or manifest["twins"][name]
        outcome = report["operations"][name]
        if outcome == "finished":
            state.clear_failure(name)
        elif outcome in ("failed", "blocked") and "declaration" in task:
            result = results[task.get("of", name)]
            # Resolve inputs made earlier in this same batch from its publications.
            inputs = {}
            for port, ref in task["inputs"].items():
                key = ref.get("blob")
                if "task" in ref:
                    key = results.get(ref["task"], {}).get("outputs", {}).get(ref["output"])
                inputs[port] = exact(key, ref["name"])
            entry = {
                "pool": pool.name, "batch": batch.name, "directory": str(batch.relative_to(pool)),
                "declaration": task["declaration"], "inputs": inputs, "logs": [],
            }
            if outcome == "blocked":
                entry["blocked_by"] = result.get("blocked_by") or task["of"]
            else:
                log = result.get("facts", {}).get("log_file")
                entry.update(error=result["error"], logs=[log] if log else report["logs"][name])
            state.set_failure(name, entry)


def describe(home, failure):
    """The same publication moves from an active pool to its archive."""
    if "blocked_by" in failure:
        return {"batch": failure["batch"], "blocked_by": failure["blocked_by"]}
    logs = [str(found.relative_to(home.parent)) for path in failure["logs"] if (found := log(home, failure, path))]
    return {"batch": failure["batch"], "error": failure["error"], "logs": logs,
            **({"log_unavailable": True} if len(logs) < len(failure["logs"]) else {})}


def place(batch):
    """Where a batch with this name keeps its files, as a failure records it."""
    pool = batch.partition(".")[0]
    return {"pool": pool, "directory": "." if batch == pool else f"additions/{batch}"}


def log(home, place, path):
    """The log of one command, or None if it is lost. ``copies`` has those that came from another study."""
    options = [home / root / place["pool"] / place["directory"] / path for root in ("history", "batches")]
    if key := place.get("copies", {}).get(path):
        options.append(home / "logs" / key)
    for option in options:
        try:
            if option.is_file():
                return option
        except OSError:
            continue
    return None

"""Collected failures and the operations they blocked, independent of delivery notices.

Collection keeps the last failure of an operation in the database, in the same
step as the results. Looking up a result does not scan archives or need a
worker or scheduler. The graph decides if the declaration and inputs still match.
"""

from ..graph import exact


def inputs(task, results):
    """{port: what the command gets}, None if another command of its batch has not made it."""
    found = {}
    for port, ref in task["inputs"].items():
        key = ref.get("blob")
        if "task" in ref:
            key = results.get(ref["task"], {}).get("outputs", {}).get(ref["output"])
        found[port] = exact(key, ref["name"])
    return found


def asked(task):
    """The limits the step requested before sharing a command."""
    return task.get("asked") or task["resources"]


def requests(manifest):
    """Each command represents every request that shared it, even after a step gets a result elsewhere."""
    found = {name: [asked(task)] for name, task in manifest["tasks"].items()}
    for twin in manifest["twins"].values():
        found[twin["of"]].append(asked(twin))
    return found


def update(state, pool, batch, manifest, pending, results, report):
    """Only newly collected commands count. Earlier polls can be in this report too."""
    limits = requests(manifest) if report["failed"] else {}
    for name in pending:
        task = manifest["tasks"].get(name) or manifest["twins"][name]
        outcome = report["operations"][name]
        if outcome == "finished":
            state.clear_failure(name)
        elif outcome in ("failed", "blocked") and "declaration" in task:
            result = results[task.get("of", name)]
            entry = {
                "pool": pool.name, "batch": batch.name, "directory": str(batch.relative_to(pool)),
                "declaration": task["declaration"], "inputs": inputs(task, results), "logs": [],
            }
            if outcome == "blocked":
                entry["blocked_by"] = result.get("blocked_by") or task["of"]
                if "blocked_by" not in result:
                    # The command that failed was also its own, but it can have got other ignored inputs.
                    entry["ran"] = inputs(manifest["tasks"][task["of"]], results)
            else:
                log = result.get("facts", {}).get("log_file")
                entry.update(requests=limits[name], bindings=task.get("bindings"),
                             error=result["error"], logs=[log] if log else report["logs"][name])
            state.set_failure(name, entry)


def describe(home, failure):
    """The same publication moves from an active pool to its archive."""
    if "blocked_by" in failure:
        return {"batch": failure["batch"], "blocked_by": failure["blocked_by"]}
    pool = failure["pool"]
    logs = []
    for path in failure["logs"]:
        for root in ("history", "batches"):
            log = home / root / pool / failure["directory"] / path
            try:
                if log.is_file():
                    logs.append(str(log.relative_to(home.parent)))
                    break
            except OSError:
                continue
    return {"batch": failure["batch"], "error": failure["error"], "logs": logs,
            **({"log_unavailable": True} if len(logs) < len(failure["logs"]) else {})}

"""Collected failures and the operations they blocked, independent of delivery notices.

Collection keeps the last failure of an operation in the database, in the same
step as the results. Looking up a result does not scan archives or need a
worker or scheduler. The graph decides if the declaration and inputs still match.
"""

from ..graph import exact
from ..store import Error
from . import engine


def inputs(task, results):
    """{port: what the command gets}, None if another command of its batch has not made it."""
    return {port: exact(engine._key(ref, results), ref["name"]) for port, ref in task["inputs"].items()}


def asked(task):
    """The limits the step requested before sharing a command."""
    return task.get("asked") or task["resources"]


def requests(manifest):
    """Each command represents every request that shared it, even after a step gets a result elsewhere."""
    found = {name: [asked(task)] for name, task in manifest["tasks"].items()}
    for twin in manifest["twins"].values():
        if "resources" in twin:  # earlier format 8 batches kept only the command's limits
            found[twin["of"]].append(asked(twin))
    return found


def update(state, pool, batch, manifest, pending, results, report):
    """Only newly collected commands count. Earlier polls can be in this report too."""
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
                # A shared failure belongs to each participant. A missing parent ran no such command.
                command = task.get("of", name)
                if command != name:
                    entry["ran"] = inputs(manifest["tasks"][command], results)
                if "operation" in task:
                    entry.update(operation=task["operation"], recipe=task["recipe"], resources=asked(task))
                log = result.get("facts", {}).get("log_file")
                entry.update(error=result["error"], logs=[log] if log else report["logs"][command])
            state.set_failure(name, entry)


def describe(home, failure, *, command=False):
    """The same publication moves from an active pool to its archive."""
    if "blocked_by" in failure and not command:
        return {"batch": failure["batch"], "blocked_by": failure["blocked_by"]}
    logs = [str(found.relative_to(home.parent)) for path in failure["logs"] if (found := log(home, failure, path))]
    return {"batch": failure["batch"], "error": failure["error"], "logs": logs,
            **({"log_unavailable": True} if len(logs) < len(failure["logs"]) else {})}


def place(home, batch):
    """Follow the accepted slot, including its private attempt folder."""
    pool, _, number = batch.partition(".")
    if number:
        for root in ("history", "batches"):
            folder = home / root / pool
            try:
                slot = engine.read_slot(folder, int(number))
            except (OSError, ValueError, Error):
                continue
            if slot:
                return {"pool": pool, "directory": str(engine.addition(
                    folder, int(number), slot.get("attempt")).relative_to(folder))}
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

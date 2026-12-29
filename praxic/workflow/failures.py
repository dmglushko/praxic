"""The last collected failure of each command, independent of delivery notices.

Collection updates one small file under the batch lock. Looking up a result
does not scan archives or need a worker or scheduler. The graph decides if
the declaration and inputs still match.
"""

import json

from ..graph import exact
from . import engine


def latest(home):
    try:
        return json.loads((home / "last-failures.json").read_bytes())
    except FileNotFoundError:
        return {}


def update(pool, batch, manifest, pending, results, report):
    """Only newly collected commands count. Earlier polls can be in this report too."""
    home = pool.parent.parent
    previous = latest(home)
    failures = previous.copy()
    for name in pending:
        task = manifest["tasks"].get(name)
        if not task:
            continue  # twins have no attempt of their own
        result = results.get(name, {})
        if result.get("status") in ("ran", "reused"):
            failures.pop(name, None)
        elif result.get("status") == "failed" and "declaration" in task:
            # Resolve inputs made earlier in this same batch from its publications.
            inputs = {}
            for port, ref in task["inputs"].items():
                key = ref.get("blob")
                if "task" in ref:
                    key = results.get(ref["task"], {}).get("outputs", {}).get(ref["output"])
                inputs[port] = exact(key, ref["name"])
            log = result.get("facts", {}).get("log_file")
            failures[name] = {
                "pool": pool.name, "batch": batch.name, "directory": str(batch.relative_to(pool)),
                "declaration": task["declaration"], "inputs": inputs, "error": result["error"],
                "logs": [log] if log else report["logs"][name],
            }
    if failures != previous:
        engine.save(home / "last-failures.json", failures)


def describe(home, failure):
    """The same publication moves from an active pool to its archive."""
    pool = failure["pool"]
    root = "history" if (home / "history" / pool).is_dir() else "batches"
    folder = home.relative_to(home.parent) / root / pool / failure["directory"]
    return {"batch": failure["batch"], "error": failure["error"],
            "logs": [str(folder / path) for path in failure["logs"]]}

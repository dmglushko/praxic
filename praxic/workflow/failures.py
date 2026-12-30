"""Collected failures and the operations they blocked, independent of delivery notices.

Collection updates one small file under the batch lock. Looking up a result
does not scan archives or need a worker or scheduler. The graph decides if
the declaration and inputs still match.
"""

import json
import re
import stat

from ..graph import exact
from ..store import Error
from . import engine


def warn(report, reason):
    warning = f"Cannot use last-failures.json ({reason}). Failure information may be incomplete."
    if warning not in report.setdefault("warnings", []):
        report["warnings"].append(warning)


def _valid(entry):
    """Check all fields before using a path or carrying a record into the next batch."""
    if not isinstance(entry, dict):
        return False
    pool, batch = entry["pool"], entry["batch"]
    directory = "." if pool == batch else f"additions/{batch}"
    return (re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", pool)
            and re.fullmatch(re.escape(pool) + r"(?:\.[0-9]+)?", batch)
            and entry["directory"] == directory
            and re.fullmatch("[0-9a-f]{64}", entry["declaration"])
            and isinstance(entry["inputs"], dict)
            and all(key is None or re.fullmatch(r"[0-9a-f]{64}(?:/[^/]+)?", key)
                    for key in entry["inputs"].values())
            and (isinstance(entry["blocked_by"], str) and entry["blocked_by"] if "blocked_by" in entry
                 else isinstance(entry["error"], str) and entry["error"].encode())
            and isinstance(entry["logs"], list)
            and all(isinstance(log, str) and re.fullmatch(rb"logs/[^/\x00]+", log.encode())
                    and log not in ("logs/.", "logs/..")
                    for log in entry["logs"]))


def latest(home, report):
    try:
        path = home / "last-failures.json"
        if not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("expected a regular file")
        index = json.loads(path.read_bytes())
        if not isinstance(index, dict) or not all(_valid(entry) for entry in index.values()):
            raise ValueError("invalid records")
        return index
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        warn(report, exc)
        return {}


def update(pool, batch, manifest, pending, results, report):
    """Only newly collected commands count. Earlier polls can be in this report too."""
    home = pool.parent.parent
    previous = latest(home, report)
    failures = previous.copy()
    for name in pending:
        task = manifest["tasks"].get(name) or manifest["twins"][name]
        state = report["operations"][name]
        if state == "finished":
            failures.pop(name, None)
        elif state in ("failed", "blocked") and "declaration" in task:
            result = results[task.get("of", name)]
            # Resolve inputs made earlier in this same batch from its publications.
            inputs = {}
            for port, ref in task["inputs"].items():
                key = ref.get("blob")
                if "task" in ref:
                    key = results.get(ref["task"], {}).get("outputs", {}).get(ref["output"])
                inputs[port] = exact(key, ref["name"])
            entry = failures[name] = {
                "pool": pool.name, "batch": batch.name, "directory": str(batch.relative_to(pool)),
                "declaration": task["declaration"], "inputs": inputs, "logs": [],
            }
            if state == "blocked":
                entry["blocked_by"] = result.get("blocked_by") or task["of"]
            else:
                log = result.get("facts", {}).get("log_file")
                entry.update(error=result["error"], logs=[log] if log else report["logs"][name])
    if failures != previous:
        try:
            engine.save(home / "last-failures.json", failures)
        except (OSError, Error, ValueError, RecursionError) as exc:
            warn(report, exc)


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

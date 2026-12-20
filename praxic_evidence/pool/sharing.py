"""Opt-in cross-submission coordination on a trusted shared filesystem.

A ticket proposes a token at a specific journal position. It cannot authorize
a command by itself. A different event at that position permanently voids it.
Both elections use immutable files, so recovery never needs a remote lock.
"""

from pathlib import Path

from ..records import require
from ..store import canonical, digest, parse
from . import planning, slurm
from .journal import commit, read


def eligible(plan, task, request):
    return (
        plan.get("sharing")
        and request is not None
        and request["cache"] == "use"
        and "cache_name" not in request
        and not task.resources.local_to
    )


def propose(journal, wid, pending):
    """Keep waiting followers off the CPU while other tasks backfill."""
    state = journal.state
    waiting = set()
    while True:
        event = planning.proposal(state, wid, pending=pending, exclude=waiting)
        if not event or event["op"] != "start" or event["action"] != "execute":
            return event, bool(waiting)
        if not state.manifest.get("sharing"):
            return event, False
        name = event["task"]
        _, request, _ = state.offer(
            name, wid, *state.free(wid)[:2], observation=event.get("observation")
        )
        if not eligible(state.manifest, state.tasks[name], request):
            return event, bool(waiting)
        result = _elect(journal, event)
        if result is not None:
            return result, bool(waiting)
        waiting.add(name)


def _elect(journal, event):
    from . import Pool

    pool = journal.spool
    plan = pool.manifest
    folder = Path(plan["sharing"]) / digest(canonical(plan["study"])) / event["key"]
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    ticket = {
        "directory": str(pool.directory),
        "submission": pool.submission,
        "position": journal.length,
        "token": event["token"],
        "task": event["task"],
    }
    index = 0
    while True:
        path = folder / f"{index:012d}"
        if not path.exists() and commit(path, canonical(ticket)):
            return event
        prior = parse(read(path))
        index += 1
        producer = Pool(prior["directory"])
        require(
            producer.submission == prior["submission"]
            and producer.manifest["study"] == plan["study"]
            and producer.manifest["sharing"] == plan["sharing"],
            "Shared computation belongs to another study or directory",
            "corrupt",
        )
        position = prior["position"]
        require(type(position) is int and position >= 0, "Invalid shared claim position", "corrupt")
        try:
            actual = parse(read(producer.directory / "events" / f"{position:012d}"))["event"]
        except FileNotFoundError:
            return None  # The journal race has not yet been decided.
        if actual.get("token") != prior["token"]:
            continue  # Another transition won. The proposed command never launched.
        name = prior["task"]
        require(
            actual["op"] == "start"
            and actual["action"] == "execute"
            and actual["task"] == name
            and actual["key"] == event["key"],
            "Shared computation key mismatch",
            "corrupt",
        )
        if producer.submission == pool.submission:
            # The local state machine owns aliases. A permitted retry
            # needs a new ticket, just like a launch in another queue.
            if position >= journal.length:
                return event
            continue
        state = producer._read()
        row = state.nodes[name]
        attempt = next(a for a in row["attempts"] if a["token"] == prior["token"])
        require(
            eligible(state.manifest, state.tasks[name], attempt["request"]),
            "Producer did not opt into sharing",
            "corrupt",
        )
        if attempt["status"] == "running" or row["status"] == "deciding" and not state.stopped:
            return None
        if row["status"] == "unknown_outcome":
            # Never duplicate an uncertain non-repeatable effect in a second queue.
            return _decline(event, prior)
        if attempt["status"] != "succeeded" or row["status"] != "succeeded":
            continue
        require(row["key"] == event["key"], "Shared computation changed", "corrupt")
        for key in row["outputs"].values():
            pool.put_blob(producer.blob(key))
        # Pin the complete prefix before the follower can release any children.
        # This also orders dependencies when two pools share work both ways.
        accounting = slurm.accounting(producer, workers=state.workers)
        receipt = {"events": state.history, "slurm": accounting, "partial": True}
        native = producer.put_blob(canonical(receipt))
        shared = {
            "submission": producer.submission,
            "task": name,
            "token": prior["token"],
            "native": native,
        }
        result = dict(event, op="reuse", source={"shared": shared}, outputs=row["outputs"])
        del result["token"]
        return result


def _decline(event, prior):
    result = dict(
        event,
        op="miss",
        error="shared_unknown_outcome",
        uncertain={"submission": prior["submission"], "token": prior["token"]},
    )
    del result["token"]
    return result

"""Opt-in cross-submission coordination on a trusted shared filesystem.

A ticket proposes a token at a specific journal position. It cannot authorize
a command by itself. A different event at that position permanently voids it.
Both elections use immutable files, so recovery never needs a remote lock.

A follower does not depend on the producer's submitter. While it waits it
fences dead producer workers in the producer's own journal, as a producer
peer would, and gives up a stage that no live producer worker can finish.
"""

import time
from pathlib import Path

from ..records import require
from ..store import Error, canonical, digest, parse
from . import observers, planning, slurm
from .journal import commit, read


def eligible(plan, task, request):
    return (
        plan.get("sharing")
        and request is not None
        and request["cache"] == "use"
        and "cache_name" not in request
        and not task.resources.local_to
    )


class Waits:
    """What one follower worker learned about the producers it waits for.

    A waiting task is elected again only after ``interval`` seconds. Each
    producer queue is replayed once and then followed incrementally.
    """

    def __init__(self, interval):
        self.interval = interval
        self.until = {}
        self.producers = {}

    def deferred(self, state):
        now = time.monotonic()
        self.until = {n: t for n, t in self.until.items() if n in state.ready}
        return {n for n, t in self.until.items() if t > now}

    def producer(self, prior):
        """Only extend the cached journal while its immutable plan is unchanged."""
        from . import Pool

        directory = prior["directory"]
        info = (Path(directory) / "plan.json").stat(follow_symlinks=False)
        stamp = (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size)
        previous, producer = self.producers.get(directory, (None, None))
        if stamp != previous:
            self.producers.pop(directory, None)
            pool = Pool(directory)
            if pool.submission != prior["submission"]:
                return None
            producer = _Producer(pool)
            self.producers[directory] = stamp, producer
        return producer if producer.pool.submission == prior["submission"] else None


class _Producer:
    """A follower's incremental view of another queue and its recovery timers."""

    def __init__(self, pool):
        self.pool = pool
        self.journal = self.pool.journal()
        self.journal.refresh(check=True)
        # Heartbeat silence and idleness are timed on this worker's own clock.
        self.seen = {}
        self.swept = 0.0
        self.stalled = {}
        self.queued = {}

    def _waiting_for_job(self, state, task, now):
        resources = state.resources(task)
        for job in slurm.replacements(self.pool, state.workers):
            wc = state.classes[job["class"]]
            if not resources.fits(wc):
                continue
            # Compare changes, never clock values from another machine.
            marker = (job["state"], job.get("queue_check_ns"))
            previous, since = self.queued.get(job["job_id"], (None, now))
            if previous != marker:
                self.queued[job["job_id"]] = (marker, now)
                since = now
            lease = state.manifest["lease_seconds"]
            if now - since < max(2 * lease, wc.queue_delay + lease):
                return True
        return False

    def settle(self, prior, key, repeatable, interval):
        """Fence dead producer workers, then give up only a stage nobody can finish.

        Recovery accepts a durable producer result before declaring a loss.
        A live worker is never fenced before its lease expires.
        """
        from .runtime import recover

        now = time.monotonic()
        if now >= self.swept:
            recover(self.pool, self.journal, seen=self.seen)
            self.swept = now + interval
        state = self.journal.refresh()
        verdict = _judge(state, prior, key)
        if verdict not in ("undecided", "busy"):
            return verdict
        if verdict == "undecided":
            # A join or a lost-worker event at this position would void
            # the ticket. Do not preempt a writer that can still link it.
            return "wait" if state.live else "void"
        name = prior["task"]
        identity = name, prior["token"]
        resources = state.resources(name)
        if name in state.running or any(
            w["state"] == "active"
            and resources.host in (None, w["host"])
            and resources.memory <= w["memory"]
            and resources.fits(state.classes[w["class"]])
            for w in state.live.values()
        ):
            # Even a draining worker can finish its current claim.
            self.stalled.pop(identity, None)
            return "wait"
        # A queued replacement can still run the decision. A stale Slurm
        # ledger alone must never keep another submission alive forever.
        stalled = self.stalled.setdefault(identity, now)
        if self._waiting_for_job(state, name, now):
            return "wait"
        if now - stalled < state.manifest["lease_seconds"]:
            return "wait"
        # The execution succeeded, but its stage is unfinished. Only work
        # that both queues declare repeatable may run a second time.
        repeatable = repeatable and state.tasks[prior["task"]].repeatable
        return "void" if repeatable else "decline"


def propose(journal, wid, pending, waits):
    """Keep waiting followers off the CPU while other tasks backfill."""
    state = journal.state
    waiting = waits.deferred(state)
    while True:
        event = planning.proposal(state, wid, pending=pending, exclude=waiting)
        if not event or event["op"] not in ("start", "budget_skip") or event["action"] != "execute":
            return event, bool(waiting)
        if not state.manifest.get("sharing"):
            return event, False
        name = event["task"]
        _, request, _ = state.offer(
            name, wid, *state.free(wid)[:2], observation=event.get("observation")
        )
        if not eligible(state.manifest, state.tasks[name], request):
            return event, bool(waiting)
        result = _elect(journal, event, waits)
        if observers.changed_while_waiting(state, event, result):
            # A new producer ticket might already name this journal position.
            # Fence it before proposing the task again under its new identity.
            return {"op": "heartbeat", "worker": wid, "at": event["at"]}, True
        if result is not None:
            waits.until.pop(name, None)
            return result, bool(waiting)
        waits.until[name] = time.monotonic() + waits.interval
        waiting.add(name)


def _judge(state, prior, key):
    """Classify a foreign ticket against the producer's authoritative journal."""
    position = prior["position"]
    if position >= len(state.history):
        return "undecided"
    actual = state.history[position]
    if actual.get("token") != prior["token"]:
        return "void"  # Another transition won. The proposed command never launched.
    name = prior["task"]
    require(
        actual["op"] == "start"
        and actual["action"] == "execute"
        and actual["task"] == name
        and actual["key"] == key,
        "Shared computation key mismatch",
        "corrupt",
    )
    row = state.nodes[name]
    attempt = next(a for a in row["attempts"] if a["token"] == prior["token"])
    require(
        eligible(state.manifest, state.tasks[name], attempt["request"]),
        "Producer did not opt into sharing",
        "corrupt",
    )
    if attempt["status"] == "running":
        return "busy"
    # A succeeded execution still needs its decision to finish the stage.
    if attempt["status"] == "succeeded" and (
        row["status"] == "running" or row["status"] == "deciding" and not state.stopped
    ):
        return "busy"
    if row["status"] == "unknown_outcome":
        # Never duplicate an uncertain non-repeatable effect in a second queue.
        return "decline"
    if attempt["status"] == "succeeded" and row["status"] != "succeeded":
        # A failed or cancelled decision does not undo its command's effects.
        return "unfinished"
    if attempt["status"] != "succeeded" or row["status"] != "succeeded":
        return "void"
    require(row["key"] == key, "Shared computation changed", "corrupt")
    return "reuse"


def _elect(journal, event, waits):
    pool = journal.spool
    plan = pool.manifest
    folder = Path(plan["sharing"]) / digest(canonical(plan["study"])) / event["key"]
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    ticket = {
        "directory": str(pool.directory),
        "submission": pool.submission,
        "position": journal.length,
        "token": event.get("token"),
        "task": event["task"],
        "repeatable": journal.state.tasks[event["task"]].repeatable,
    }
    index = 0
    while True:
        path = folder / f"{index:012d}"
        # A zero-cost lookup may follow an existing ticket, but it can
        # never create a new producer when the budget is spent.
        if not path.exists() and (event["op"] == "budget_skip" or commit(path, canonical(ticket))):
            return event
        prior = parse(read(path))
        index += 1
        position = prior["position"]
        require(type(position) is int and position >= 0, "Invalid shared claim position", "corrupt")
        name = prior["task"]
        if prior["submission"] == pool.submission:
            require(
                prior["directory"] == str(pool.directory),
                "Shared computation belongs to another study or directory",
                "corrupt",
            )
            try:
                actual = parse(read(pool.directory / "events" / f"{position:012d}"))["event"]
            except FileNotFoundError:
                return None  # Undecided. This worker's own sweep fences a dead peer.
            if actual.get("token") != prior["token"]:
                continue
            require(
                actual["op"] == "start"
                and actual["action"] == "execute"
                and actual["task"] == name
                and actual["key"] == event["key"],
                "Shared computation key mismatch",
                "corrupt",
            )
            # The local state machine owns aliases. A permitted retry
            # needs a new ticket, just like a launch in another queue.
            if position >= journal.length:
                return event
            continue
        try:
            result = _follow(pool, event, prior, waits, ticket["repeatable"])
        except (FileNotFoundError, Error):
            # The directory may have changed between the plan check and
            # a journal or blob read. Never mask damage to the same queue.
            if not _discarded(prior):
                raise
            waits.producers.pop(prior["directory"], None)
            result = "discarded"
        if result == "discarded":
            if ticket["repeatable"] and prior.get("repeatable") is True:
                continue
            return _decline(event, prior)
        if result != "void":
            return result


def _discarded(prior):
    from . import Pool

    try:
        Path(prior["directory"]).stat()
    except FileNotFoundError:
        return True
    return Pool(prior["directory"]).submission != prior["submission"]


def _follow(pool, event, prior, waits, repeatable):
    producer = waits.producer(prior)
    if producer is None:
        return "discarded"
    source = producer.pool
    require(
        source.manifest["study"] == pool.manifest["study"]
        and source.manifest["sharing"] == pool.manifest["sharing"],
        "Shared computation belongs to another study or directory",
        "corrupt",
    )
    name = prior["task"]
    verdict = _judge(producer.journal.refresh(), prior, event["key"])
    if verdict in ("undecided", "busy"):
        verdict = producer.settle(prior, event["key"], repeatable, waits.interval)
    if verdict == "wait":
        return None
    if verdict == "void":
        return "void"
    if verdict == "unfinished" and repeatable and producer.journal.state.tasks[name].repeatable:
        return "void"
    if verdict in ("decline", "unfinished"):
        return _decline(event, prior)
    state = producer.journal.refresh(check=True)
    row = state.nodes[name]
    for key in row["outputs"].values():
        source.transfer_blob(key, pool)
    # Pin the complete prefix before the follower can release any children.
    # This also orders dependencies when two pools share work both ways.
    accounting = slurm.accounting(source, workers=state.workers)
    receipt = {"events": state.history, "slurm": accounting, "partial": True}
    native = source.put_blob(canonical(receipt))
    shared = {
        "submission": source.submission,
        "task": name,
        "token": prior["token"],
        "native": native,
    }
    result = dict(event, op="reuse", source={"shared": shared}, outputs=row["outputs"])
    result.pop("token", None)
    result.pop("error", None)
    return result


def _decline(event, prior):
    result = dict(
        event,
        op="miss",
        error="shared_unknown_outcome",
        uncertain={"submission": prior["submission"], "token": prior["token"]},
    )
    result.pop("token", None)
    return result

"""Reservation accounting shared by workers and the offline journal reader."""

import time
from functools import partial

from .. import capture
from ..records import require

MS = 10**6
SECOND = 1000 * MS


class Budget:
    """Reserve time before launch and storage before writing a captured blob."""

    def __init__(self, plan):
        seconds = plan.get("max_compute_seconds")
        self.compute = seconds * SECOND if seconds else None
        self.storage = plan.get("max_storage_bytes")
        self.used_ns = self.reserved_ns = 0
        self.used_bytes = self.reserved_bytes = 0
        self._renewing = set()
        self.max_allocations = plan["max_allocations"]
        self.extensions = []

    def extend(self, event):
        self.max_allocations = event["max_allocations"]
        self.extensions.append(event)

    def report(self):
        return {
            "max_allocations": self.max_allocations,
            "extensions": self.extensions,
            "compute_limit_ns": self.compute,
            "compute_used_ns": self.used_ns,
            "compute_reserved_ns": self.reserved_ns,
            "storage_limit_bytes": self.storage,
            "storage_used_bytes": self.used_bytes,
            "storage_reserved_bytes": self.reserved_bytes,
        }

    def shortfall(self, resources, deciding):
        if self.compute is not None:
            weight = 1 if deciding else resources.cores * resources.nodes
            if self.compute - self.used_ns - self.reserved_ns < weight * MS:
                return "compute_budget"
        if not deciding and self.storage is not None and self.free_bytes <= 0:
            return "storage_budget"
        return None

    @property
    def free_bytes(self):
        return self.storage - self.used_bytes - self.reserved_bytes

    def reserve(self, claim, resources, parallelism, *, slots):
        weight = 1 if claim["action"] == "expand" else resources.cores * resources.nodes
        claim["compute_weight"] = weight
        if self.compute is not None:
            # The first wave already divides its time across ready peers.
            # When a peer returns time, new arrivals must also share it
            # with the running claims that still need a renewal.
            shares = parallelism + len(self._renewing)
            left = max(
                1, (self.compute - self.used_ns - self.reserved_ns) // (shares * weight * MS)
            )
            if left < claim["timeout_ms"]:
                claim.update(
                    timeout_ceiling_ms=claim["timeout_ms"], timeout_ms=left, compute_limited=True
                )
        self.reserved_ns += weight * claim["timeout_ms"] * MS
        if self.storage is not None and claim["action"] == "execute":
            maximum = (
                len(claim["request"]["outputs"]) + len(capture.STREAMS)
            ) * capture.MAX_OUTPUT_BYTES
            # With plenty of capacity the normal path needs no extra events.
            # For a tight budget, reserve actual bytes on demand so the first
            # tiny output cannot tie up the whole study's storage.
            claim["storage_limit"] = (
                min(maximum, self.free_bytes)
                if slots == 1 or self.free_bytes >= maximum * slots
                else 0
            )
            self.reserved_bytes += claim["storage_limit"]

    def extra_ms(self, claim):
        if not claim.get("compute_limited"):
            return 0
        left = (self.compute - self.used_ns - self.reserved_ns) // (claim["compute_weight"] * MS)
        shares = len(self._renewing) + (claim["token"] not in self._renewing)
        return min((left + shares - 1) // shares, claim["timeout_ceiling_ms"] - claim["timeout_ms"])

    def grant(self, claim, unit, amount):
        """Validate against the current prefix before a writer races for the grant."""
        require(type(amount) is int and amount > 0, "Invalid budget increment", "corrupt")
        if unit == "bytes":
            require(
                "storage_limit" in claim
                and amount <= self.free_bytes
                and amount <= capture.MAX_OUTPUT_BYTES
                and claim["storage_limit"] + amount
                <= (len(claim["request"]["outputs"]) + len(capture.STREAMS))
                * capture.MAX_OUTPUT_BYTES,
                "Excess capture reservation",
                "corrupt",
            )
        else:
            require(
                unit == "ms" and amount <= self.extra_ms(claim),
                "Excess compute reservation",
                "corrupt",
            )
        return partial(self._grant, claim, unit, amount)

    def _grant(self, claim, unit, amount):
        if unit == "bytes":
            self.reserved_bytes += amount
            claim["storage_limit"] += amount
        else:
            self.reserved_ns += amount * claim["compute_weight"] * MS
            claim["timeout_ms"] += amount
            claim["compute_limited"] = claim["timeout_ms"] < claim["timeout_ceiling_ms"]
            if not claim["compute_limited"]:
                self._renewing.discard(claim["token"])

    def settle(self, claim, result, running):
        reserved = claim["timeout_ms"] * MS
        elapsed = reserved
        if result is not None:
            elapsed = result.get("execution", {}).get("elapsed_ns")
            if elapsed is None:
                elapsed = result["end"] - claim["mono"]
        weight = claim["compute_weight"]
        self.reserved_ns -= weight * reserved
        # The subprocess can take longer to reap than the deadline it was given.
        self.used_ns += weight * min(reserved, elapsed)
        if self.compute is not None:
            self._renewing = {a["token"] for a in running.values() if a.get("compute_limited")}
        size = claim.get("storage_limit", 0)
        self.reserved_bytes -= size
        # A failed capture may already have written some files whose hashes
        # cannot appear in the receipt for an incomplete output set.
        if result is None or result.get("execution", {}).get("status") in (
            "worker_error",
            "output_error",
        ):
            self.used_bytes += size
        else:
            self.used_bytes += result.get("captured_bytes", 0)


def request(journal, claim, *, size=None):
    """An attempt cannot increase its reservation once its token has been fenced."""
    state = journal.refresh()
    name = claim["task"]
    while True:
        active = state.running.get(name)
        if not active or active["token"] != claim["token"]:
            # A fenced decision may race the supervising worker's last poll.
            if claim["action"] == "expand":
                return None
            require(False, "Attempt no longer owns task")
        if size is None:
            amount = state.budget.extra_ms(active)
            if not amount:
                return active["timeout_ms"]
        else:
            amount = size - active["storage_limit"]
            require(
                0 < amount <= state.budget.free_bytes,
                "Captured bytes exceed pool storage budget",
                "storage_budget",
            )
        if journal.append(
            {
                "op": "grant",
                "at": time.time_ns(),
                "worker": active["worker"],
                "task": name,
                "token": claim["token"],
                "unit": "ms" if size is None else "bytes",
                "amount": amount,
            }
        ):
            return active["timeout_ms"] if size is None else active["storage_limit"]


class Allowance:
    """A payload requests extra capacity only when it needs it."""

    def __init__(self, spool, claim):
        self.spool = spool
        self.blob = spool.blob
        self.claim = claim
        self.limit = claim.get("storage_limit")
        self.size = 0
        self._journal = None

    def _request(self, size=None):
        from . import Pool

        if self._journal is None:
            self._journal = Pool(self.spool.directory).journal()
        return request(self._journal, self.claim, size=size)

    def renew_timeout(self):
        return self._request() if self.claim.get("compute_limited") else None

    def put_blob(self, data):
        if self.limit is not None and self.size + len(data) > self.limit:
            self.limit = self._request(self.size + len(data))
        self.size += len(data)
        return self.spool.put_blob(data)

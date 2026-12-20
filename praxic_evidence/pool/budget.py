"""Reservation accounting shared by workers and the offline journal reader."""

from .. import capture
from ..records import require

MS = 10**6
SECOND = 1000 * MS


class Budget:
    """Reserve each deadline and capture allowance before the command can launch.

    Small remaining budgets can serialize work. Lost workers spend their reservation
    because neither the elapsed time nor the amount captured can be established.
    """

    def __init__(self, plan):
        seconds = plan.get("max_compute_seconds")
        self.compute = seconds * SECOND if seconds else None
        self.storage = plan.get("max_storage_bytes")
        self.used_ns = self.reserved_ns = 0
        self.used_bytes = self.reserved_bytes = 0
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

    def available(self, resources, deciding):
        if self.compute is not None:
            weight = 1 if deciding else resources.cores * resources.nodes
            if self.compute - self.used_ns - self.reserved_ns < weight * MS:
                return False
        return (
            deciding or self.storage is None or self.used_bytes + self.reserved_bytes < self.storage
        )

    def reserve(self, claim, resources):
        weight = 1 if claim["action"] == "expand" else resources.cores * resources.nodes
        claim["compute_weight"] = weight
        if self.compute is not None:
            left = (self.compute - self.used_ns - self.reserved_ns) // (weight * MS)
            if left < claim["timeout_ms"]:
                claim.update(timeout_ms=left, compute_limited=True)
        self.reserved_ns += weight * claim["timeout_ms"] * MS
        if self.storage is not None and claim["action"] == "execute":
            maximum = (
                len(claim["request"]["outputs"]) + len(capture.STREAMS)
            ) * capture.MAX_OUTPUT_BYTES
            claim["storage_limit"] = min(
                maximum, self.storage - self.used_bytes - self.reserved_bytes
            )
            self.reserved_bytes += claim["storage_limit"]

    def settle(self, claim, result):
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


class CaptureLimit:
    """Clip writes to the reserved amount, including diagnostic streams."""

    def __init__(self, spool, limit):
        self.spool = spool
        self.blob = spool.blob
        self.limit = limit
        self.size = 0
        self.exceeded = False

    def put_blob(self, data):
        if self.size + len(data) > self.limit:
            self.exceeded = True
        require(not self.exceeded, "Captured bytes exceed pool storage budget", "storage_budget")
        self.size += len(data)
        return self.spool.put_blob(data)

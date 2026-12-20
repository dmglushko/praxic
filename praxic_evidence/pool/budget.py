"""Reservation accounting shared by workers and the offline journal reader."""

import select
import socket
import time
from functools import partial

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

    @staticmethod
    def _weight(claim, resources):
        return 1 if claim["action"] == "expand" else resources.cores * resources.nodes

    @property
    def free_ns(self):
        return self.compute - self.used_ns - self.reserved_ns

    def propose_timeout(self, claim, resources, parallelism):
        """Live policy. Let running peers reclaim a share of newly returned time."""
        ceiling = claim["timeout_ceiling_ms"]
        if self.compute is None:
            return ceiling
        shares = parallelism + len(self._renewing)
        share_ms = self.free_ns // (shares * self._weight(claim, resources) * MS)
        return min(ceiling, max(1, share_ms))

    def check_reservation(self, claim, resources):
        """Check the recorded choice, independently of the policy that proposed it."""
        timeout = claim["timeout_ms"]
        ceiling = claim["timeout_ceiling_ms"]
        require(
            type(timeout) is int
            and type(ceiling) is int
            and 0 < timeout <= ceiling
            and (
                timeout == ceiling
                if self.compute is None
                else timeout * self._weight(claim, resources) * MS <= self.free_ns
            ),
            "Invalid compute reservation",
            "corrupt",
        )

    def reserve(self, claim, resources):
        claim["compute_weight"] = self._weight(claim, resources)
        if claim["timeout_ms"] < claim["timeout_ceiling_ms"]:
            claim["compute_limited"] = True
        self.reserved_ns += claim["compute_weight"] * claim["timeout_ms"] * MS
        if self.storage is not None and claim["action"] == "execute":
            claim["storage_limit"] = 0

    def extra_ms(self, claim):
        if not claim.get("compute_limited"):
            return 0
        left = self.free_ns // (claim["compute_weight"] * MS)
        shares = len(self._renewing) + (claim["token"] not in self._renewing)
        return min((left + shares - 1) // shares, claim["timeout_ceiling_ms"] - claim["timeout_ms"])

    def grant(self, claim, unit, amount):
        """Validate against the current prefix before a writer races for the grant."""
        require(type(amount) is int and amount > 0, "Invalid budget increment", "corrupt")
        if unit == "bytes":
            require(
                "storage_limit" in claim and amount <= self.free_bytes,
                "Excess capture reservation",
                "corrupt",
            )
        else:
            require(
                unit == "ms"
                and self.compute is not None
                and amount * claim["compute_weight"] * MS <= self.free_ns
                and claim["timeout_ms"] + amount <= claim["timeout_ceiling_ms"],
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
            return None
        if size is None:
            amount = state.budget.extra_ms(active)
            if not amount:
                return active["timeout_ms"]
        else:
            amount = size - active["storage_limit"]
            if not 0 < amount <= state.budget.free_bytes:
                return 0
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


class Limits:
    """One local channel per budgeted payload, never inherited by its command.

    Only the allocation worker can commit a grant. The payload receives
    deadline extensions without blocking and waits for a storage grant only
    once the command has ended and the pipes have been drained.
    """

    def __init__(self, fd, claim):
        self.socket = socket.socket(fileno=fd)
        self.update_timeout = self._timeout if claim.get("compute_limited") else None
        self.reserve = self._reserve if "storage_limit" in claim else None
        self.storage_exhausted = False

    def _timeout(self):
        latest = None
        try:
            while message := self.socket.recv(128, socket.MSG_DONTWAIT):
                latest = int(message)
        except BlockingIOError:
            pass
        return latest

    def _reserve(self, size):
        if not size:
            return
        self.socket.sendall(str(size).encode())
        while True:
            reply = self.socket.recv(128)
            # Ignore a final deadline extension racing with command exit.
            if reply == b"ok":
                return
            if reply == b"denied":
                self.storage_exhausted = True
                require(False, "Captured bytes exceed pool storage budget", "storage_budget")
            require(reply.isdigit(), "Allocation worker disconnected")


def service(channel, journal, claim, now=None):
    """Serve the payload from the worker's existing incremental journal."""
    try:
        try:
            msg = channel.recv(128, socket.MSG_DONTWAIT)
        except BlockingIOError:
            msg = None
        if msg == b"":
            return
        if msg is not None:
            granted = request(journal, claim, size=int(msg))
            if granted is not None:
                channel.sendall(b"ok" if granted else b"denied")
        elif now is not None and claim.get("compute_limited"):
            # Start early enough to allow one poll and a journal append. Keep
            # checking if no peer has returned capacity yet.
            duration = claim["timeout_ms"] * MS
            remaining = claim["mono"] + duration - now
            if remaining > min(100 * MS, duration // 5) or not journal.state.budget.extra_ms(claim):
                return
            # A slow payload may still be staging when many peers return
            # short grants. Never wait for it to drain pending extensions.
            writable = select.poll()
            writable.register(channel, select.POLLOUT)
            if writable.poll(0) and (timeout := request(journal, claim)):
                channel.sendall(str(timeout).encode())
    except (BrokenPipeError, ConnectionResetError):
        # The payload exited or was killed between poll and response.
        return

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
        self._deadlines = {}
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

    def parallelism(self, state, claim):
        """Bound competing reservations by the worker capacity of the pool."""
        if self.compute is None or not state.ready:
            return 1
        slots = state.manifest["allocation_limit"] * max(w.cores for w in state.classes.values())
        free = slots - sum(len(a["cpus"]) for a in state.running.values())
        return max(1, min(len(state.ready), free // len(claim["cpus"])))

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
            self._deadlines[claim["token"]] = {claim["timeout_ms"]}
        self.reserved_ns += claim["compute_weight"] * claim["timeout_ms"] * MS
        if self.storage is not None and claim["action"] == "execute":
            claim["storage_limit"] = 0

    def extra_ms(self, state, claim, now):
        """Offer returned time to claims likely to outlast their reservation.

        Halfway through a reservation, renew even underestimated commands
        and reclaim time left idle by tasks that could not start.
        """
        if not claim.get("compute_limited"):
            return 0
        left = self.free_ns // (claim["compute_weight"] * MS)
        if not left:
            return 0
        waiting = 0
        duration = claim["timeout_ms"] * MS
        elapsed = now - claim["mono"]
        # Refreshing the journal may itself have taken the decision past its deadline.
        if claim["action"] == "expand" and elapsed >= duration:
            return 0
        if elapsed < duration // 2:
            if claim["token"] not in self._renewing:
                return 0
            if (
                claim["action"] == "execute"
                and state.tasks[claim["task"]].resources.seconds * SECOND < duration
            ):
                return 0
            if state.ready:
                waiting = self.parallelism(state, claim)
        shares = waiting + len(self._renewing) + (claim["token"] not in self._renewing)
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
            self._deadlines[claim["token"]].add(claim["timeout_ms"])
            self._renewing.discard(claim["token"])

    def check_cutoff(self, claim, result):
        """The payload can expire on an earlier grant while an extension is in flight."""
        cutoff = result.get("cutoff_ms", claim["timeout_ms"])
        run = result["execution"]
        require(
            type(cutoff) is int
            and ("cutoff_ms" not in result or cutoff in self._deadlines.get(claim["token"], ()))
            and run["status"] == "timeout"
            and run["elapsed_ns"] >= cutoff * MS,
            "Invalid compute cutoff",
            "corrupt",
        )

    def timeout_reason(self, claim, result=None):
        """Classify a cutoff from the recorded grants, independently of live scheduling."""
        cutoff = (result or {}).get("cutoff_ms")
        if cutoff is not None and cutoff < claim["timeout_ms"]:
            return "grant_timeout"
        if claim.get("compute_limited"):
            # A shortened deadline with available time is a missed renewal.
            # Older command receipts did not record an applied cutoff.
            if (claim["action"] == "expand" or cutoff is not None) and (
                self.free_ns >= claim["compute_weight"] * MS
            ):
                return "grant_timeout"
            return "compute_budget"
        return "walltime" if claim["walltime_limited"] else "timeout"

    def settle(self, claim, result, running):
        reserved = claim["timeout_ms"] * MS
        elapsed = reserved
        if result is not None:
            elapsed = result.get("execution", {}).get("elapsed_ns")
            if elapsed is None:
                elapsed = result["end"] - claim["mono"]
        self._deadlines.pop(claim.get("token"), None)
        if result is not None and "cutoff_ms" in result:
            # Release an undelivered grant even if cleanup outlasted it.
            elapsed = result["cutoff_ms"] * MS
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
            amount = state.budget.extra_ms(state, active, time.monotonic_ns())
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
        self.timeout_ms = claim.get("timeout_ms")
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
        if latest is not None:
            self.timeout_ms = latest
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
            if not journal.state.budget.extra_ms(journal.state, claim, now):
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

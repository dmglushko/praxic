"""One resident accumulator and one generated window at a time."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass
from typing import Any

from .resident import Handle, ResidentBudgetError, ResidentError, ResidentSession, _device_label

__all__ = ["ResidentStream"]


def _check_size(session: ResidentSession, handle: Handle, expected: int) -> None:
    # Session declarations can overestimate storage. A stream needs exact window sizes.
    size = getattr(session.get(handle), "nbytes", expected)
    if type(size) is not int or size != expected:
        raise ResidentError(f"expected a value of exactly {expected} bytes")


@dataclass(frozen=True, kw_only=True)
class ResidentStream:
    """Reusable serial fold over [0, items). Callbacks must allocate on the named device.

    initialize() makes a private fixed-size accumulator. generate(start, stop) makes
    a fresh block. update(accumulator, block) mutates only the accumulator and
    returns None. Never retain a block or a view of one.
    """

    device: str
    items: int
    block_items: int
    item_bytes: int
    accumulator_bytes: int
    initialize: Callable[[], Any]
    generate: Callable[[int, int], Any]
    update: Callable[[Any, Any], None]

    def __post_init__(self) -> None:
        if not isinstance(self.device, str) or not self.device.strip():
            raise ValueError("device must be an explicit label")
        object.__setattr__(self, "device", _device_label(self.device))
        for name in ("items", "block_items", "item_bytes", "accumulator_bytes"):
            value = getattr(self, name)
            minimum = 0 if name == "items" else 1
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")
        for fn in (self.initialize, self.generate, self.update):
            if not callable(fn):
                raise TypeError("initialize, generate and update must be callable")

    def plan(self, session: ResidentSession) -> dict[str, int | str]:
        """Check the device limit without generating data or reserving space."""
        budget = session.budget(self.device)
        full, tail = divmod(self.items, self.block_items)
        live = session._live_bytes((self.device,))[self.device]
        peak = live + self.accumulator_bytes + min(self.items, self.block_items) * self.item_bytes
        if budget is not None and peak > budget:
            raise ResidentBudgetError(f"stream needs {peak} live bytes on {self.device}, budget is {budget}")
        return {
            "device": self.device,
            "input_bytes": self.items * self.item_bytes,
            "blocks": full + bool(tail),
            "tail_bytes": tail * self.item_bytes,
            "peak_bytes": peak,
        }

    def _allocate(
        self, session: ResidentSession, nbytes: int, fn: Callable[..., Any], *args: int
    ) -> Handle:
        def fresh():
            value = fn(*args)
            # Reject aliases before call() treats the return as an in-place mutation,
            # which could resize or invalidate another caller's entry.
            if id(value) in session._by_object:
                del value
                raise ResidentError("stream callbacks must allocate fresh values")
            return value

        return session.call(fresh, device=self.device, nbytes=nbytes)

    def __call__(
        self, session: ResidentSession, *, cancelled: Callable[[], bool] | None = None
    ) -> tuple[Handle, dict[str, int | str]]:
        """Return a caller-owned accumulator and metrics. Poll before setup and after each block."""
        self.plan(session)
        if cancelled is not None and cancelled():
            raise CancelledError()
        acc = self._allocate(session, self.accumulator_bytes, self.initialize)
        try:
            _check_size(session, acc, self.accumulator_bytes)
            blocks = processed = 0
            peak = acc.nbytes
            for start in range(0, self.items, self.block_items):
                stop = min(start + self.block_items, self.items)
                size = (stop - start) * self.item_bytes
                with self._allocate(session, size, self.generate, start, stop) as block:
                    _check_size(session, block, size)
                    peak = max(peak, acc.nbytes + block.nbytes)
                    if self.update(session.get(acc), session.get(block)) is not None:
                        raise TypeError("update must mutate the accumulator and return None")
                    _check_size(session, acc, self.accumulator_bytes)
                    processed += size
                    blocks += 1
                if cancelled is not None and cancelled():
                    raise CancelledError()
            return acc, {
                "device": acc.device,
                "processed_bytes": processed,
                "blocks": blocks,
                "peak_bytes": peak,
            }
        except BaseException:
            if acc.alive:
                session.release(acc)
            raise

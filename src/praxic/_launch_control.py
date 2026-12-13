"""Private state for script launches and budgeted workflow runs."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


class BudgetExceeded(RuntimeError):
    pass


class Control:
    def __init__(self, directory: Path, limit: int | None, cache: Path | None, planning: bool) -> None:
        self.directory = directory
        self.limit = limit
        self.cache = cache
        self.planning = planning
        self.used = 0
        self.refusal: str | None = None
        self.parent: Control | None = None
        self.lock = threading.Lock()

    def before_start(self, stage: str) -> Callable[[], None]:
        # One closure per request, shared by its warmups and measured repeats.
        charged = False
        reserve_parent = self.parent.before_start(stage) if self.parent else None

        def reserve() -> None:
            nonlocal charged
            with self.lock:
                if self.planning:
                    raise RuntimeError("Cannot start a stage while planning")
                if charged:
                    return
                if self.limit is not None and self.used >= self.limit:
                    message = f"--max-new-stage-executions={self.limit} exhausted before stage {stage!r}"
                    self.refusal = message
                    if self.parent is None:
                        (self.directory / "refused").write_text(message, encoding="utf-8")
                    raise BudgetExceeded(message)
                if reserve_parent:
                    reserve_parent()
                self.used += 1
                charged = True

        return reserve


active: Control | None = None


@contextmanager
def workflow_budget(limit: int | None) -> Iterator[Control | None]:
    """Share reservations across executor threads until the workflow joins them."""
    global active
    if limit is None:
        yield None
        return

    previous = active
    with TemporaryDirectory() as tmp:
        control = Control(Path(tmp), limit, None, False)
        if previous is not None:
            # Keep the enclosing script's process tracking and restrictions.
            control.parent = previous
            control.directory = previous.directory
            control.cache = previous.cache
            control.planning = previous.planning
        active = control
        try:
            yield control
        finally:
            active = previous

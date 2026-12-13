"""Private state installed only in a central launcher's script process."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path


class BudgetExceeded(RuntimeError):
    pass


class Control:
    def __init__(self, directory: Path, limit: int | None, cache: Path | None, planning: bool) -> None:
        self.directory = directory
        self.limit = limit
        self.cache = cache
        self.planning = planning
        self.used = 0
        self.lock = threading.Lock()

    def before_start(self, stage: str) -> Callable[[], None]:
        # One closure per request, shared by its warmups and measured repeats.
        charged = False

        def reserve() -> None:
            nonlocal charged
            with self.lock:
                if self.planning:
                    raise RuntimeError("Cannot start a stage while planning")
                if charged:
                    return
                if self.limit is not None and self.used >= self.limit:
                    message = f"--max-new-stage-executions={self.limit} exhausted before stage {stage!r}"
                    (self.directory / "refused").write_text(message, encoding="utf-8")
                    raise BudgetExceeded(message)
                self.used += 1
                charged = True

        return reserve


active: Control | None = None

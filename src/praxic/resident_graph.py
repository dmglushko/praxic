"""Plan and run trusted callables on resident handles in one process."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import Any, Self

from .resident import (
    Handle,
    ResidentBudgetError,
    ResidentError,
    ResidentSession,
    WrongDeviceError,
    _device_label,
)

__all__ = ["ResidentGraph", "ResidentRun"]


@dataclass(frozen=True)
class _Stage:
    fn: Callable[..., Any]
    inputs: tuple[str, ...]
    device: str
    nbytes: int
    key: str | None
    transfer: bool


class ResidentRun:
    """Owns the requested output handles. The report remains usable after close."""

    def __init__(self, session: ResidentSession, report: dict[str, Any]):
        self._session = session
        self.report = report
        self.outputs: dict[str, Handle] = {}

    def close(self) -> None:
        for handle in self.outputs.values():
            if handle.alive:
                self._session.release(handle)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a source name must be a non-empty string")
    return name


class ResidentGraph:
    """A serial DAG bound to one session. Input handles are borrowed from the caller."""

    def __init__(self, session: ResidentSession):
        self._session = session
        self._inputs: dict[str, Handle] = {}
        self._stages: dict[str, _Stage] = {}

    def _check_new(self, name: str) -> None:
        if _name(name) in self._inputs or name in self._stages:
            raise ValueError(f"duplicate source {name!r}")

    def input(self, name: str, handle: Handle) -> None:
        """Bind an existing handle. Keep it alive for every run."""
        self._check_new(name)
        self._session._entry(handle)
        self._inputs[name] = handle

    def stage(
        self,
        name: str,
        fn: Callable[..., Any],
        *inputs: str,
        device: str,
        nbytes: int,
        key: str | None = None,
    ) -> None:
        """Declare a result of fn(*inputs) on the same device as all its sources."""
        self._add(name, _Stage(fn, inputs, device, nbytes, key, False))

    def transfer(
        self,
        name: str,
        fn: Callable[[Any], Any],
        source: str,
        *,
        device: str,
        nbytes: int,
        key: str | None = None,
    ) -> None:
        """Declare a single explicit move. The callable implements the transfer."""
        self._add(name, _Stage(fn, (source,), device, nbytes, key, True))

    def _add(self, name: str, stage: _Stage) -> None:
        self._check_new(name)
        if not callable(stage.fn):
            raise TypeError(f"{name!r} needs a callable")
        for source in stage.inputs:
            _name(source)
        if isinstance(stage.nbytes, bool) or not isinstance(stage.nbytes, int) or stage.nbytes < 0:
            raise ValueError(f"{name!r}: nbytes must be a non-negative integer")
        if stage.key is not None and (not isinstance(stage.key, str) or not stage.key):
            raise ValueError(f"{name!r}: key must be a non-empty string")
        self._stages[name] = stage

    def plan(self, *outputs: str) -> dict[str, Any]:
        """Validate all stages and simulate a cold run with distinct declared results."""
        session = self._session
        if session.closed:
            raise ResidentError("this resident session is closed")
        if not outputs:
            raise ValueError("request at least one stage output")
        for name in outputs:
            if _name(name) not in self._stages:
                raise ValueError(f"unknown stage output {name!r}")
        if len(set(outputs)) != len(outputs):
            raise ValueError("duplicate output")

        # Aliases have a zero handle charge but keep their root alive.
        roots = {name: session._entry(h).root for name, h in self._inputs.items()}
        devices = {name: root.device for name, root in roots.items()}
        sizes = {name: root.nbytes for name, root in roots.items()}
        for name, stage in self._stages.items():
            devices[name] = _device_label(stage.device)
            sizes[name] = stage.nbytes
        budgets = {d: session.budget(d) for d in sorted(set(devices.values()))}
        order = TopologicalSorter()
        for name, stage in self._stages.items():
            for source in stage.inputs:
                if source not in devices:
                    raise ValueError(f"{name!r}: missing source {source!r}")
                if (devices[source] != devices[name]) != stage.transfer:
                    raise WrongDeviceError(
                        f"{source!r} ({devices[source]}) -> {name!r} ({devices[name]}): "
                        "use transfer only for edges between different devices"
                    )
            order.add(name, *(s for s in stage.inputs if s in self._stages))
        try:
            names = list(order.static_order())
        except CycleError as exc:
            raise ValueError(f"cycle in resident graph: {exc.args[1]}") from exc

        # Even a stage without consumers must release its result immediately.
        last_use = {name: name for name in names}
        for name in names:
            for source in self._stages[name].inputs:
                if source in self._stages:
                    last_use[source] = name
        for output in outputs:
            del last_use[output]
        releases = {name: [] for name in names}
        for source, consumer in last_use.items():
            releases[consumer].append(source)

        # Borrowed inputs are already held in the session, along with unrelated live values.
        live = session._live_bytes(budgets)
        peak = live.copy()
        steps = []
        for name in names:
            stage = self._stages[name]
            device = devices[name]
            live[device] += stage.nbytes
            peak[device] = max(peak[device], live[device])
            limit = budgets[device]
            if limit is not None and live[device] > limit:
                raise ResidentBudgetError(
                    f"{name!r} needs {live[device]} live bytes on {device}, budget is {limit}"
                )
            release = releases[name]
            for source in release:
                live[devices[source]] -= sizes[source]
            step = {
                "name": name,
                "inputs": list(stage.inputs),
                "device": device,
                "nbytes": stage.nbytes,
                "release": release,
                "live_after": live.copy(),
            }
            if stage.transfer:
                (source,) = stage.inputs
                step["transfer"] = {
                    "source": source,
                    "source_device": devices[source],
                    "source_bytes": sizes[source],
                    "target_device": device,
                    "target_bytes": stage.nbytes,
                }
            steps.append(step)
        inputs = {name: {"device": devices[name], "nbytes": sizes[name]} for name in roots}
        return {
            "inputs": inputs,
            "outputs": list(outputs),
            "stages": steps,
            "budgets": budgets,
            "peak_bytes": peak,
        }

    def run(self, *outputs: str) -> ResidentRun:
        """Plan, then execute every stage. Use the result as a context manager."""
        report = self.plan(*outputs)
        session = self._session
        result = ResidentRun(session, report)
        held: dict[str, Handle] = {}
        try:
            for step in report["stages"]:
                name = step["name"]
                stage = self._stages[name]
                args = [held[s] if s in held else self._inputs[s] for s in stage.inputs]
                hits = session.hits
                held[name] = session.call(
                    stage.fn,
                    *args,
                    device=stage.device,
                    nbytes=stage.nbytes,
                    cross_device=stage.transfer,
                    key=stage.key,
                )
                step["cache_hit"] = session.hits > hits
                step["charged_bytes"] = held[name].nbytes
                for source in step["release"]:
                    session.release(held[source])
                    del held[source]
                step["session_used_after"] = {d: session.usage(d) for d in report["budgets"]}
            result.outputs = {name: held[name] for name in outputs}
            held.clear()
            return result
        finally:
            for handle in held.values():
                if handle.alive:
                    session.release(handle)

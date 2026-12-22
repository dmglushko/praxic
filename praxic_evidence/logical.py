"""In-memory logical dependencies. Data names are local to one graph."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, eq=False)
class Application:
    """One use of a definition with positional inputs and outputs."""

    definition: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]


def _names(values: Iterable[str]) -> tuple[str, ...]:
    if isinstance(values, str):
        raise TypeError("expected a collection of names")
    names = tuple(values)
    if any(not isinstance(name, str) or not name for name in names):
        raise ValueError("names must be nonempty strings")
    return names


class LogicalGraph:
    """Adding only fresh outputs to existing inputs rules out cycles."""

    def __init__(self) -> None:
        self._producer: dict[str, Application | None] = {}
        self._uses: dict[str, list[Application]] = defaultdict(list)
        self._consumers: dict[str, list[Application]] = defaultdict(list)

    def root(self, name: str) -> None:
        _names((name,))
        if name in self._producer:
            raise ValueError(f"already defined: {name}")
        self._producer[name] = None

    def apply(self, definition: str, inputs: Iterable[str], outputs: Iterable[str]) -> Application:
        _names((definition,))
        app = Application(definition, _names(inputs), _names(outputs))
        if not app.outputs or len(set(app.outputs)) != len(app.outputs):
            raise ValueError("expected one or more distinct outputs")
        for name in app.inputs:
            if name not in self._producer:
                raise KeyError(name)
        for name in app.outputs:
            if name in self._producer:
                raise ValueError(f"already defined: {name}")

        self._uses[definition].append(app)
        for name in app.outputs:
            self._producer[name] = app
        for name in dict.fromkeys(app.inputs):
            self._consumers[name].append(app)
        return app

    def producer(self, name: str) -> Application | None:
        """Return None for a root. Unknown names raise KeyError."""
        return self._producer[name]

    def dependencies(self, target: str) -> frozenset[str]:
        """All transitive input data, excluding the target."""
        return self._walk([target], downstream=False)

    def affected(self, name: str) -> frozenset[str]:
        """All downstream data to reconsider, excluding the starting datum."""
        return self._walk([name], downstream=True)

    def affected_by_definition(self, definition: str) -> frozenset[str]:
        """Include direct outputs of every use and their downstream data."""
        if definition not in self._uses:
            raise KeyError(definition)
        outputs = [name for app in self._uses[definition] for name in app.outputs]
        return self._walk(outputs, downstream=True) | frozenset(outputs)

    def _walk(self, starts: Iterable[str], *, downstream: bool) -> frozenset[str]:
        pending = list(starts)
        seen = set()
        visited = set()
        while pending:
            name = pending.pop()
            producer = self._producer[name]
            if downstream:
                adjacent = self._consumers.get(name, ())
            else:
                adjacent = (producer,) if producer else ()
            for app in adjacent:
                if app in visited:
                    continue
                visited.add(app)
                neighbors = app.outputs if downstream else app.inputs
                for other in neighbors:
                    if other not in seen:
                        seen.add(other)
                        pending.append(other)
        return frozenset(seen)

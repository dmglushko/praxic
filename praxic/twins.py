"""Recognize commands that would do the same work, whatever their operations are called.

Everything that must not do work twice asks here: commands of one batch, steps
that a pool already computes under another name, and commands that just failed.
"""

from .store import dumps
from .workflow import failures


def key(inputs, ignored):
    return dumps({p: d for p, d in inputs.items() if p not in ignored})


class Twins:
    """Finds a command that differs only in ignored inputs."""

    def __init__(self):
        self.tasks = {}  # recipe -> [(name, inputs)]
        self.index = {}  # recipe -> {ignored: {key: name}}

    def add(self, name, recipe, inputs):
        self.tasks.setdefault(recipe, []).append((name, inputs))
        for ignored, table in self.index.setdefault(recipe, {}).items():
            table.setdefault(key(inputs, ignored), name)

    def find(self, recipe, inputs, ignored):
        tables = self.index.setdefault(recipe, {})
        if ignored not in tables:
            tables[ignored] = table = {}
            for name, other in self.tasks.get(recipe, ()):
                table.setdefault(key(other, ignored), name)
        return tables[ignored].get(key(inputs, ignored))


class Known:
    """Commands that nobody should start again now, under any name.

    ``under_way`` ones will give a result that others can reuse. ``failed`` ones
    would fail again, unless they get other resources.
    """

    def __init__(self):
        self.under_way, self.failed = Twins(), Twins()

    def hold(self, name, task, results=None):
        self.under_way.add(name, task["recipe"], _given(name, task, results))

    def fail(self, name, recipe, resources, inputs):
        self.failed.add(name, (recipe, dumps(resources)), inputs)

    def among(self, commands):
        """({operation: the one under way that does its work}, {operation: the one that failed})"""
        tasks, _, same = commands
        waits, fails, resources = {}, {}, {}
        for task in [*tasks, *({**twin, "name": name} for name, twin in same.items())]:
            name, ignored = task["name"], frozenset(task["ignored"])
            inputs = _given(name, task)
            size = resources[name] = task.get("resources") or resources[task["of"]]
            if twin := self.under_way.find(task["recipe"], inputs, ignored):
                waits[name] = twin
            elif twin := self.failed.find((task["recipe"], dumps(size)), inputs, ignored):
                fails[name] = twin
        return waits, fails


def _given(name, task, results=None):
    """What a command gets. Something that is not made yet only equals itself."""
    return {port: key or f"{name}/{port} to come" for port, key in failures.inputs(task, results or {}).items()}

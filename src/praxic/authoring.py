"""In-memory editing of v1 workflows without running researcher code."""

from __future__ import annotations

import copy
import fcntl
import json
import math
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ._evidence import load_json
from .modules import Module, load_module, port_mismatch
from .workflow import (
    Workflow, WorkflowError, _check_sweep, _connection, _external_inputs, _module_file, _object, _parse, _relative, _source,
)


def _refs(binding):
    return binding if isinstance(binding, list) else [binding]


@contextmanager
def _diagnose(path):
    try:
        yield
    except (OSError, ValueError, TypeError, OverflowError, RuntimeError) as exc:
        raise WorkflowError(f"{path}: {exc}") from exc


def _read(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise WorkflowError(f"expected a regular workflow file at {path}")
    return path.read_bytes()


class WorkflowDraft:
    """Edit a possibly incomplete graph. Treat data and modules as read-only views."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.path = self.root / "workflow.json"
        self.data: dict[str, Any] = {"praxic_workflow": 1, "nodes": {}}
        self.modules: dict[str, Module] = {}
        self._revision: bytes | None = None

    @classmethod
    def open(cls, path: str | Path) -> WorkflowDraft:
        file = Path(path)
        if file.is_dir():
            file /= "workflow.json"
        draft = cls(file.parent)
        draft.path = draft.root / file.name
        with _diagnose(file):
            draft._revision = _read(draft.path)
            draft.data = load_json(draft._revision.decode("utf-8"))
            draft.modules = _parse(draft.path, draft.data).modules
        return draft

    def _local(self, path):
        file = Path(path)
        if file.is_absolute():
            file = file.relative_to(self.root)
        return _relative(self.root, file.as_posix(), str(path))

    def add_input(self, name: str, path: str | Path, kind: str, *,
                  contract: dict[str, Any] | None = None) -> None:
        if name in self.data.get("inputs", {}):
            raise WorkflowError(f"input {name!r} already exists")
        self._write_input(name, path, kind, contract)

    def update_input(self, name: str, path: str | Path, kind: str, *,
                     contract: dict[str, Any] | None = None) -> None:
        """Replace an existing declaration if all connected ports still accept it."""
        if name not in self.data.get("inputs", {}):
            raise WorkflowError(f"unknown input {name!r}")
        self._write_input(name, path, kind, contract)

    def _write_input(self, name, path, kind, contract):
        with _diagnose(name):
            spec: dict[str, Any] = {"path": self._local(path).relative_to(self.root).as_posix(), "type": kind}
            if contract is not None:
                spec["contract"] = copy.deepcopy(contract)
            _external_inputs(self.root, {"inputs": {name: spec}})
            for ref, node, key in self._edges():
                if ref == f"inputs.{name}":
                    reason = port_mismatch(spec, self.modules[node].inputs[key])
                    if reason is not None:
                        raise WorkflowError(f"{node}.{key}: {reason}")
        self.data.setdefault("inputs", {})[name] = spec

    def add_node(self, name: str, path: str | Path) -> None:
        _object({name: None}, "nodes")
        if name == "inputs" or name in self.modules:
            raise WorkflowError(f"node {name!r} reserved or already exists")
        with _diagnose(name):
            file = self._local(path)
            module = load_module(_module_file(self.root, file))
        self.data["nodes"][name] = {"module": file.relative_to(self.root).as_posix()}
        self.modules[name] = module

    def _edges(self):
        for node, spec in self.data["nodes"].items():
            for port, binding in spec.get("inputs", {}).items():
                for ref in _refs(binding):
                    yield ref, node, port

    def remove_input(self, name: str) -> None:
        if name not in self.data.get("inputs", {}):
            raise WorkflowError(f"unknown input {name!r}")
        for ref, node, port in self._edges():
            if ref == f"inputs.{name}":
                raise WorkflowError(f"{ref} feeds {node}.{port}")
        del self.data["inputs"][name]

    def remove_node(self, name: str) -> None:
        if name not in self.modules:
            raise WorkflowError(f"unknown node {name!r}")
        for ref, node, port in self._edges():
            if ref.startswith(name + "."):
                raise WorkflowError(f"{ref} feeds {node}.{port}")
        for section in ("artifacts", "metrics"):
            for alias, ref in self.data.get(section, {}).items():
                if ref.startswith(name + "."):
                    raise WorkflowError(f"{ref} selected as {section}.{alias}")
        spec = self.data["nodes"].pop(name)
        del self.modules[name]
        for value in spec.get("settings", {}).values():
            self._drop_unused(value)

    def _field(self, node, section, key):
        if node not in self.modules:
            raise WorkflowError(f"unknown node {node!r}")
        fields = getattr(self.modules[node], section)
        if key not in fields:
            raise WorkflowError(f"{node}: unknown {section[:-1]} {key!r}")
        return fields[key]

    def sources(self, node: str, port: str) -> list[str]:
        """Compatible external files and outputs, excluding this node and its descendants."""
        target = self._field(node, "inputs", port)
        children = {}
        for ref, dest, _ in self._edges():
            children.setdefault(ref.split(".")[0], set()).add(dest)
        blocked = {node}
        pending = [node]
        while pending:
            for child in children.get(pending.pop(), ()):
                if child not in blocked:
                    blocked.add(child)
                    pending.append(child)
        refs = [f"inputs.{key}" for key, spec in self.data.get("inputs", {}).items()
                if port_mismatch(spec, target) is None]
        return refs + [f"{name}.{key}" for name, module in self.modules.items() if name not in blocked
                       for key, output in module.outputs.items() if port_mismatch(output, target) is None]

    def bind(self, node: str, port: str, binding: str | list[str]) -> None:
        """Replace an entire binding after checking every source."""
        target = self._field(node, "inputs", port)
        if isinstance(binding, list) and (not target.multiple or not binding):
            raise WorkflowError(f"{node}.{port}: expected {'a nonempty list' if target.multiple else 'one file'}")
        allowed = self.sources(node, port)
        for ref in _refs(binding):
            if ref not in allowed:
                _connection(ref, f"{node}.{port}", target, self.modules, self.data.get("inputs", {}))
                raise WorkflowError(f"{ref!r} cannot feed {node}.{port} (cyclic)")
        self.data["nodes"][node].setdefault("inputs", {})[port] = binding[:]

    def connect(self, node: str, port: str, source: str) -> None:
        target = self._field(node, "inputs", port)
        current = self.data["nodes"][node].get("inputs", {}).get(port, [])
        self.bind(node, port, [*_refs(current), source] if target.multiple else source)

    def splice(self, consumer: str, port: str, via: str, inlet: str, outlet: str,
               *, index: int | None = None) -> None:
        """Insert an existing draft node on exactly one edge or list entry."""
        self._field(consumer, "inputs", port)
        self._field(via, "inputs", inlet)
        self._field(via, "outputs", outlet)
        if inlet in self.data["nodes"][via].get("inputs", {}):
            raise WorkflowError(f"{via}.{inlet} is already connected")
        trial = copy.copy(self)
        trial.data = copy.deepcopy(self.data)
        old = trial.data["nodes"][consumer].get("inputs", {}).get(port)
        replacement = f"{via}.{outlet}"
        if isinstance(old, list):
            if type(index) is not int or not 0 <= index < len(old):
                raise WorkflowError("select one valid input list index")
            source = old[index]
            replacement = [*old[:index], replacement, *old[index + 1:]]
        elif old is None or index is not None:
            raise WorkflowError("select a connected scalar edge without an index")
        else:
            source = old
        trial.bind(via, inlet, source)
        trial.bind(consumer, port, replacement)
        trial.validate()
        self.data = trial.data

    def disconnect(self, node: str, port: str, source: str | None = None) -> None:
        self._field(node, "inputs", port)
        bindings = self.data["nodes"][node].get("inputs", {})
        if source is not None:
            refs = _refs(bindings.get(port, []))[:]
            if source not in refs:
                raise WorkflowError(f"{source} is not connected to {node}.{port}")
            refs.remove(source)
            if refs:
                bindings[port] = refs
                return
        bindings.pop(port, None)

    def _users(self, axis):
        for node, spec in self.data["nodes"].items():
            for key, value in spec.get("settings", {}).items():
                if value == {"sweep": axis}:
                    yield node, key

    def _drop_unused(self, old):
        if isinstance(old, dict) and not any(self._users(old["sweep"])):
            self.data["sweeps"].pop(old["sweep"], None)

    def _assign(self, node, key, value):
        settings = self.data["nodes"][node].setdefault("settings", {})
        old = settings.get(key)
        settings[key] = value
        self._drop_unused(old)

    def set_setting(self, node: str, key: str, value: Any) -> None:
        with _diagnose(f"{node}.{key}"):
            checked = self._field(node, "settings", key).check(value)
        self._assign(node, key, checked)

    def clear_setting(self, node: str, key: str) -> None:
        self._field(node, "settings", key)
        self._drop_unused(self.data["nodes"][node].get("settings", {}).pop(key, None))

    def _available(self, section, alias):
        _object({alias: None}, section)
        for other in ("sweeps", "labels", "artifacts", "metrics"):
            if section != other and alias in self.data.get(other, {}):
                raise WorkflowError(f"duplicate result name {alias!r} in {other}")

    def set_sweep(self, node: str, key: str, axis: str, values: list | None = None) -> None:
        """Use an existing axis or supply choices for a new or unshared axis."""
        self._available("sweeps", axis)
        setting = self._field(node, "settings", key)
        existing = self.data.get("sweeps", {}).get(axis)
        if values is None:
            if existing is None:
                raise WorkflowError(f"unknown sweep {axis!r}")
            values = existing
        elif any(user != (node, key) for user in self._users(axis)):
            raise WorkflowError(f"sweep {axis!r} already in use; omit values to share it")
        with _diagnose(axis):
            _check_sweep(axis, values)
            for value in values:
                setting.check(value)
        self.data.setdefault("sweeps", {})[axis] = values[:]
        self._assign(node, key, {"sweep": axis})

    def set_label(self, name: str, value: str | bool | int | float | None) -> None:
        """Assign a scalar result label or remove it with None."""
        self._available("labels", name)
        if value is None:
            self.data.get("labels", {}).pop(name, None)
        elif type(value) not in (str, bool, int, float) or (type(value) is float and not math.isfinite(value)):
            raise WorkflowError(f"labels.{name}: expected a finite scalar")
        else:
            self.data.setdefault("labels", {})[name] = value

    def select(self, section: str, alias: str, ref: str | None) -> None:
        """Set an artifact or metric alias. Pass None to deselect."""
        if section not in ("artifacts", "metrics"):
            raise WorkflowError("expected artifacts or metrics")
        if ref is None:
            self.data.get(section, {}).pop(alias, None)
            return
        self._available(section, alias)
        _source(ref, self.modules, metric=section == "metrics")
        self.data.setdefault(section, {})[alias] = ref

    def _checked(self):
        with _diagnose(self.path):
            raw = (json.dumps(self.data, indent=2, allow_nan=False) + "\n").encode()
            return raw, _parse(self.path, load_json(raw))

    def validate(self) -> Workflow:
        """Return a checked snapshot or raise WorkflowError, without writing files."""
        return self._checked()[1]

    def save(self) -> Path:
        """Publish a complete graph, serializing cooperating writers in this directory."""
        raw, workflow = self._checked()
        with _diagnose(self.path):
            if self.root.resolve() != self.root:
                raise WorkflowError("workspace path changed")
            directory = os.open(self.root, os.O_DIRECTORY)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX)
                self._publish(raw, workflow)
            finally:
                os.close(directory)
        return self.path

    def _publish(self, raw, workflow):
        if self._revision is not None:
            if _read(self.path) != self._revision:
                raise WorkflowError("workflow changed on disk; reopen it before saving")
            if json.dumps(load_json(self._revision)) == json.dumps(self.data):
                return
            files = [self.root / spec["path"] for spec in workflow.inputs.values()]
            files.extend(m.root / file for m in workflow.modules.values() for file in m.files)
            if any(file.resolve() == self.path for file in files):
                raise WorkflowError("workflow is also a declared input or module file")
        stream = NamedTemporaryFile(dir=self.root, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(raw)
            if self._revision is None:
                os.link(temp, self.path)
            else:
                temp.chmod(self.path.stat().st_mode & 0o777)
                if _read(self.path) != self._revision:
                    raise WorkflowError("workflow changed on disk; reopen it before saving")
                os.replace(temp, self.path)
            self._revision = raw
        finally:
            temp.unlink(missing_ok=True)

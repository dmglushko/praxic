"""Researcher modules: a script or program described by a versioned `module.json` manifest.

A module declares typed file inputs and outputs, typed settings, optional metric metadata,
the code files it depends on and the resources it needs. It runs as an ordinary cached Praxic
`Stage` (built with `Stage.from_cli`), so a module call is cached, invalidated when its code or
version changes, and composes with `run.run_stage` like any other stage.

Loading, inspecting and validating a module only read files: user code is parsed for syntax,
never imported or executed. Packing writes a deterministic zip of the declared files with a
SHA-256 index; installing verifies that index and unpacks into a new folder. Nothing is ever
executed or installed as a side effect.
"""

from __future__ import annotations

import ast
import copy
import ctypes
import difflib
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from .cache import Artifact, Cache, _validate_ext
from .hashing import blake3_json
from .resources import merge_resources, normalize_resources
from .stages import Stage, StageCall

if TYPE_CHECKING:
    from .driver import RunContext

__all__ = [
    "ANY_FILE",
    "MANIFEST",
    "Metric",
    "Module",
    "ModuleError",
    "Port",
    "Setting",
    "check_connection",
    "check_module_env",
    "compatible",
    "init_module",
    "inspect_module",
    "install_module",
    "load_module",
    "pack_module",
    "port_mismatch",
    "run_module",
    "validate_module",
]

MANIFEST = "module.json"
"""File name of the manifest at the module root."""
FORMAT = 1
"""Manifest format this version reads and writes (the `praxic_module` key)."""
PACK_INDEX = "praxic-pack.json"
PACK_FORMAT = 1
ANY_FILE = "file"
"""Input type that accepts an output of any type."""
MAX_PACK_BYTES = 512 * 1024 * 1024
"""Largest total uncompressed size `install_module` accepts by default."""

SETTING_TYPES = ("int", "float", "bool", "str")
DIRECTIONS = ("minimize", "maximize")
RUNTIMES = ("python", "executable")

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$")
_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9_.+-]*(/[a-z0-9][a-z0-9_.+-]*)*$")
_PART_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.+-]*$")
_RESERVED = frozenset({"info"})
_TOP_KEYS = frozenset({
    "praxic_module", "name", "version", "category", "description", "runtime", "entry", "code",
    "requires", "python_lock", "qualified_flags", "inputs", "outputs", "settings", "metrics", "resources",
})
_INPUT_KEYS = frozenset({"type", "description", "optional", "multiple", "contract"})
_OUTPUT_KEYS = frozenset({"type", "ext", "description", "contract"})
_SETTING_KEYS = frozenset({"type", "default", "choices", "min", "max", "description"})
_METRIC_KEYS = frozenset({"label", "unit", "direction", "description"})
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


class ModuleError(ValueError):
    """A module, its manifest, a call or a pack is invalid. `problems` lists every reason."""

    def __init__(self, problems: str | Sequence[str], *, where: str | None = None) -> None:
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        self.where = where
        head = f"{where}: " if where else ""
        if len(self.problems) == 1:
            message = head + self.problems[0]
        else:
            message = head + f"{len(self.problems)} problems\n" + "\n".join(f"  - {p}" for p in self.problems)
        super().__init__(message)


# ---------------------------------------------------------------------------- declarations


@dataclass(frozen=True)
class Port:
    """A named file input or output. `ext` is set for outputs only."""

    name: str
    type: str
    description: str = ""
    optional: bool = False
    multiple: bool = False
    ext: str | None = None
    contract: dict[str, Any] | None = field(default=None, hash=False)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "type": self.type, "description": self.description}
        if self.contract is not None:
            data["contract"] = copy.deepcopy(self.contract)
        if self.ext is None:
            data.update(optional=self.optional, multiple=self.multiple)
        else:
            data["ext"] = self.ext
        return data


@dataclass(frozen=True)
class Setting:
    """A typed setting. A setting without a `default` is required."""

    name: str
    type: str
    default: Any = None
    required: bool = False
    choices: tuple[Any, ...] | None = None
    min: float | None = None
    max: float | None = None
    description: str = ""

    def check(self, value: Any) -> Any:
        """Return `value` in its canonical type, or raise `ModuleError` saying what is allowed."""
        where = f"setting '{self.name}'"
        if value is None:
            if self.required or self.default is not None:
                raise ModuleError(f"{where} needs a value ({self._expected()})")
            return None
        if self.type == "bool":
            if not isinstance(value, bool):
                raise ModuleError(f"{where} must be true or false, got {value!r}")
        elif self.type == "int":
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ModuleError(f"{where} must be an integer ({self._expected()}), got {value!r}")
        elif self.type == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ModuleError(f"{where} must be a finite number ({self._expected()}), got {value!r}")
            value = float(value)
        elif not isinstance(value, str):
            raise ModuleError(f"{where} must be text, got {value!r}")
        if self.choices is not None and value not in self.choices:
            raise ModuleError(f"{where} must be one of {', '.join(map(_show, self.choices))}, got {_show(value)}")
        if self.min is not None and value < self.min or self.max is not None and value > self.max:
            raise ModuleError(f"{where} must be {self._bounds()}, got {value!r}")
        return value

    def parse(self, text: str) -> Any:
        """Convert command-line text to this setting's type, then `check` it."""
        if self.type == "str":
            return self.check(text)
        lowered = text.strip().lower()
        if self.type == "bool":
            flags = {"true": True, "1": True, "yes": True, "false": False, "0": False, "no": False}
            if lowered not in flags:
                raise ModuleError(f"setting '{self.name}' must be true or false, got {text!r}")
            return self.check(flags[lowered])
        try:
            value: Any = int(lowered) if self.type == "int" else float(lowered)
        except ValueError:
            kind = "an integer" if self.type == "int" else "a number"
            raise ModuleError(f"setting '{self.name}' must be {kind} ({self._expected()}), got {text!r}") from None
        return self.check(value)

    def _bounds(self) -> str:
        if self.min is not None and self.max is not None:
            return f"between {_show(self.min)} and {_show(self.max)}"
        if self.min is not None:
            return f"at least {_show(self.min)}"
        return f"at most {_show(self.max)}"

    def _expected(self) -> str:
        if self.choices is not None:
            return "one of " + ", ".join(map(_show, self.choices))
        if self.min is not None or self.max is not None:
            return f"{self.type} {self._bounds()}"
        return self.type

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "type": self.type, "default": self.default, "required": self.required,
            "choices": list(self.choices) if self.choices is not None else None,
            "min": self.min, "max": self.max, "description": self.description,
        }


@dataclass(frozen=True)
class Metric:
    """Display metadata for a value the program writes to its `--info` JSON file."""

    name: str
    label: str
    unit: str = ""
    direction: str | None = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "label": self.label, "unit": self.unit,
                "direction": self.direction, "description": self.description}


def compatible(output_type: str, input_type: str) -> bool:
    """True when an output of `output_type` may feed an input of `input_type`.

    Types match exactly, an input typed `file` accepts anything, and a subtype satisfies its
    parent (`table/csv` feeds an input typed `table`). Categories play no part."""
    return output_type == input_type or input_type == ANY_FILE or output_type.startswith(input_type + "/")


def _validate_contract(value: Any, where: str) -> None:
    if not isinstance(value, dict) or not value:
        raise ModuleError(f"{where}.contract must be a nonempty object")
    for key, item in value.items():
        field_name = f"{where}.contract.{key}"
        if key == "properties":
            if not isinstance(item, dict) or not item:
                raise ModuleError(f"{field_name} must be a nonempty object")
            for prop, val in item.items():
                if not isinstance(prop, str) or not re.fullmatch(r"[a-z][a-z0-9_]*(?:[.][a-z][a-z0-9_]*)*", prop):
                    raise ModuleError(f"invalid property name {prop!r}")
                if type(val) not in (str, int, bool):
                    raise ModuleError(f"{field_name}.{prop} requires text, integer or boolean")
        elif key == "shape":
            if not isinstance(item, list):
                raise ModuleError(f"{field_name} must be an array of dimensions")
            for axis, size in enumerate(item):
                if size is not None and (type(size) is not int or size < 1):
                    raise ModuleError(f"{field_name}[{axis}] must be a positive integer or null")
        elif key in ("unit", "dtype", "frame"):
            if not isinstance(item, str) or not item or not item.isprintable() or item.strip() != item:
                raise ModuleError(f"{field_name} must be nonempty printable text without surrounding whitespace")
        else:
            raise ModuleError(_unknown(f"{where}.contract field", key, ("unit", "dtype", "shape", "frame", "properties")))


def port_mismatch(source: Port | Mapping[str, Any], target: Port) -> str | None:
    """First incompatibility between a declared output or external input and a target port."""
    kind = source.type if isinstance(source, Port) else source["type"]
    if not compatible(kind, target.type):
        return f"expected type {target.type}, got {kind}"
    offered = source.contract if isinstance(source, Port) else source.get("contract")
    for key, expected in (target.contract or {}).items():
        if not offered or key not in offered:
            return f"expected contract.{key} {expected!r}, source does not declare it"
        actual = offered[key]
        if key == "properties":
            for prop, value in expected.items():
                given = actual.get(prop)
                if type(given) is not type(value) or given != value:
                    return f"expected contract.properties.{prop} {value!r}, got {given!r}"
        elif key == "shape":
            if len(expected) != len(actual):
                return f"expected contract.shape {expected}, got {actual}"
            for axis, (size, given) in enumerate(zip(expected, actual)):
                if size is not None and size != given:
                    return f"expected contract.shape[{axis}] {size}, got {given if given is not None else 'unknown'}"
        elif expected != actual:
            return f"expected contract.{key} {expected!r}, got {actual!r}"
    return None


def _declared_artifact(artifact: Artifact, port: Port) -> Artifact:
    # Preserve pending handles without resolving them. Keep declarations local to this
    # call, even when the runner shares a cached result across different manifests.
    result = copy.copy(artifact)
    object.__setattr__(result, "_praxic_port", copy.deepcopy(port) if port.contract else port)
    return result


# Output types of every module stage built in this process, keyed by (stage name, output name),
# so a module call can reject an artifact of the wrong type. `None` marks a name two modules share.
_OUTPUT_TYPES: dict[tuple[str, str], str | None] = {}
_OUTPUT_TYPES_LOCK = threading.Lock()


# A deliberately small subset of normalized distribution versions. Compare literally.
_PIN_RE = re.compile(
    r"[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
    r"(?:\+[a-z0-9]+(?:\.[a-z0-9]+)*)?"
)


def _parse_lock(data: dict[str, Any], runtime: str, problems: list[str]) -> dict[str, str]:
    if "python_lock" in data and runtime != "python":
        problems.append("python_lock requires the python runtime")
    pins: dict[str, str] = {}
    for name, version in _section(data, "python_lock", problems).items():
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", name):
            problems.append(f"python_lock: invalid distribution name {name!r}")
            continue
        key = re.sub(r"[-_.]+", "-", name.lower())
        if key in pins:
            problems.append(f"python_lock: duplicate distribution {key!r}")
        elif not isinstance(version, str) or not _PIN_RE.fullmatch(version):
            problems.append(f"python_lock: {name!r} needs an exact version string such as '1.2.3'")
        else:
            pins[key] = version
    return dict(sorted(pins.items()))


# Start the same interpreter as the entry, preserving its venv and inherited PYTHONPATH.
# -P keeps the probe from adding the caller's directory to the import path for -c.
_VERSION_PROBE = """
import importlib.metadata as metadata
import json
import sys

versions = {}
for name in json.load(sys.stdin):
    try:
        versions[name] = metadata.version(name)
    except metadata.PackageNotFoundError:
        versions[name] = None
print(json.dumps(versions))
"""


def _check_pins(python: Path, pins: Mapping[str, str]) -> dict[str, Any]:
    installed = {}
    if pins:
        try:
            result = subprocess.run(
                [str(python), "-B", "-P", "-c", _VERSION_PROBE], input=json.dumps(list(pins)),
                capture_output=True, text=True, check=True,
            )
            installed = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            raise ModuleError(f"cannot read distribution metadata with {python}: {exc}") from None
    problems = []
    for name, expected in pins.items():
        actual = installed.get(name)
        if actual != expected:
            found = f"installed {actual}" if actual else "missing"
            problems.append(f"{name} requires {expected}, {found}")
    return {"status": "mismatch" if problems else "ok", "python": str(python),
            "python_lock": dict(pins), "installed": installed, "problems": problems}


def _require_pins(python: Path, pins: Mapping[str, str], name: str) -> None:
    report = _check_pins(python, pins)
    if report["problems"]:
        raise ModuleError(report["problems"], where=f"{name} ({python})")


@dataclass
class _LockedStage(Stage):
    python_lock: Mapping[str, str] = field(default_factory=dict)

    def code_identity(self, cache: Cache) -> dict[str, Any]:
        # Runs for every request, even with a memoized stage or a cache-only plan.
        assert self.executable is not None
        _require_pins(self.executable, self.python_lock, self.name)
        return {**super().code_identity(cache), "python_lock": dict(self.python_lock)}


@dataclass(frozen=True)
class Module:
    """A loaded, validated module. Build with `load_module`; never imports the module's code."""

    root: Path
    name: str
    version: str
    runtime: str
    entry: str
    description: str = ""
    category: str | None = None
    inputs: Mapping[str, Port] = field(default_factory=dict)
    outputs: Mapping[str, Port] = field(default_factory=dict)
    settings: Mapping[str, Setting] = field(default_factory=dict)
    metrics: Mapping[str, Metric] = field(default_factory=dict)
    code: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    resources: Mapping[str, Any] = field(default_factory=dict)
    manifest_sha256: str = ""
    python_lock: Mapping[str, str] = field(default_factory=dict)
    qualified_flags: bool = False
    _inventory: list[dict] | None = field(default=None, repr=False, compare=False)
    _snapshot: tempfile.TemporaryDirectory | None = field(default=None, repr=False, compare=False)

    @property
    def files(self) -> tuple[str, ...]:
        """Every file that belongs to the module, relative to `root`: the manifest, entry and code."""
        return (MANIFEST, self.entry, *self.code)

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}"

    # ------------------------------------------------------------------ validation

    def resolve_settings(self, settings: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Validate `settings` and fill in defaults. Returns the full settings dict for the stage."""
        given = dict(settings or {})
        problems = [_unknown("setting", key, self.settings) for key in given if key not in self.settings]
        resolved: dict[str, Any] = {}
        for name, spec in self.settings.items():
            if name not in given:
                if spec.required:
                    problems.append(f"setting '{name}' is required ({spec._expected()})")
                    continue
                resolved[name] = spec.default
                continue
            try:
                resolved[name] = spec.check(given[name])
            except ModuleError as exc:
                problems.extend(exc.problems)
        if problems:
            raise ModuleError(problems, where=self.label)
        return resolved

    def check_inputs(self, inputs: Mapping[str, Any]) -> None:
        """Check names, arity, file presence and declared artifact types and contracts."""
        problems = [_unknown("input", key, self.inputs) for key in inputs if key not in self.inputs]
        for name, port in self.inputs.items():
            value = inputs.get(name)
            if value is None or (isinstance(value, (list, tuple)) and not value):
                if not port.optional:
                    problems.append(f"input '{name}' ({port.type}) is required")
                continue
            if isinstance(value, (list, tuple)):
                if not port.multiple:
                    problems.append(f"input '{name}' takes one file, got a list of {len(value)}")
                    continue
                items = list(value)
            else:
                items = [value]
            for item in items:
                problems.extend(_check_input_item(name, port, item))
        if problems:
            raise ModuleError(problems, where=self.label)

    # ------------------------------------------------------------------ execution

    def stage(self, name: str | None = None) -> Stage:
        """Build the cached `Stage` for this module (named after the module unless `name` is given).

        By default input, setting and output `x` use `--x VALUE`. Qualified flags include the
        group, e.g. `--input.x` or `--output.x`. A module with metrics also
        gets `--info PATH`. The code hash covers the entry and code files by content (not path),
        so the same module installed in another folder shares cache entries."""
        stage_name = name or self.name
        entry = self.root / self.entry
        spec = {
            "format": FORMAT,
            "runtime": self.runtime,
            "entry": self.entry,
            "code": list(self.code),
            "inputs": {n: p.multiple for n, p in self.inputs.items()},
        }
        if self.runtime == "python":
            spec["python"] = f"{sys.implementation.name}-{sys.version_info[0]}.{sys.version_info[1]}"
        version = f"module:{self.name}@{self.version}:{blake3_json(spec)[:16]}"
        options: dict[str, Any] = {
            "input_flags": {n: f"--input.{n}" if self.qualified_flags else f"--{n}" for n in self.inputs},
            "setting_flags": {n: f"--setting.{n}" if self.qualified_flags else f"--{n}" for n in self.settings},
            "output_flags": {n: f"--output.{n}" if self.qualified_flags else f"--{n}" for n in self.outputs},
            "output_specs": {n: p.ext for n, p in self.outputs.items()},
            "info_flag": "--info" if self.metrics else None,
            "version": version,
        }
        if self.runtime == "python":
            stage_type = _LockedStage if self.python_lock else Stage
            stage = stage_type.from_cli(
                stage_name, binary=sys.executable, code_files=[entry, *(self.root / c for c in self.code)],
                track_shared_libs=False, **options,
            )
            pins = dict(self.python_lock)
            inner = stage.build_command

            # Keep a linked snapshot alive even if the caller only retains the stage.
            snapshot = self._snapshot

            def build_command(call: StageCall, _keep=snapshot) -> list[str]:
                if pins:
                    assert call.executable is not None
                    _require_pins(call.executable, pins, stage_name)
                command = inner(call)
                # -B keeps __pycache__ out of the module folder; the script path stays out of the
                # cache key (its content is hashed through code_files).
                return [command[0], "-B", str(entry), *command[1:]]

            # Run the interpreter by its own path: resolving a virtual environment's symlink would
            # leave the environment and its packages behind.
            python = Path(os.path.abspath(sys.executable))
            stage = replace(stage, executable=python, build_command=build_command, hash_executable=False)
            if isinstance(stage, _LockedStage):
                stage.python_lock = pins
        else:
            stage = Stage.from_cli(
                stage_name, binary=entry, code_files=[self.root / c for c in self.code], **options,
            )
        with _OUTPUT_TYPES_LOCK:
            for out, port in self.outputs.items():
                key = (stage_name, out)
                if key in _OUTPUT_TYPES and _OUTPUT_TYPES[key] != port.type:
                    _OUTPUT_TYPES[key] = None
                else:
                    _OUTPUT_TYPES[key] = port.type
        return stage

    def run(
        self,
        run: RunContext,
        *,
        inputs: Mapping[str, Any],
        settings: Mapping[str, Any] | None = None,
        name: str | None = None,
        **options: Any,
    ) -> dict[str, Artifact]:
        """Validate, then run this module through `run.run_stage` inside a pipeline.

        Returns `{output name: Artifact}`. `options` go to `run.run_stage` (`cache=`, `repeats=`,
        `resources=`, ...); the manifest's resources are the weakest layer under `resources=`."""
        self.check_inputs(inputs)
        resolved = self.resolve_settings(settings)
        if self.python_lock and any(k.upper() in {"PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "PYTHONNOUSERSITE"}
                                    for k in options.get("env") or {}):
            raise ModuleError("set Python search paths before starting Praxic for a locked module")
        key = ("praxic.module", str(self.root), self.manifest_sha256, name)
        stage = run.get_stage(key, lambda _build_dir: self.stage(name))
        if self.resources:
            options["resources"] = merge_resources(self.resources, options.get("resources") or {})
        result = run.run_stage(stage, inputs=dict(inputs), settings=resolved, **options)
        return self._outputs(result)

    def _outputs(self, result: Artifact | dict[str, Artifact]) -> dict[str, Artifact]:
        outputs = result if isinstance(result, dict) else {"out": result}
        return {key: _declared_artifact(item, self.outputs[key]) for key, item in outputs.items()}

    def metrics_of(self, outputs: Mapping[str, Artifact] | Artifact) -> dict[str, dict[str, Any]]:
        """Declared metrics with the values the program wrote to `--info`, for display."""
        art = outputs if isinstance(outputs, Artifact) else next(iter(outputs.values()))
        info = art.info or {}
        return {name: {**m.to_dict(), "value": info.get(name)} for name, m in self.metrics.items()}

    def to_dict(self) -> dict[str, Any]:
        """A JSON-ready description for a GUI or workflow builder (lists keep manifest order)."""
        return {
            "name": self.name, "version": self.version, "category": self.category,
            "description": self.description, "runtime": self.runtime, "entry": self.entry,
            "root": str(self.root), "manifest_sha256": self.manifest_sha256,
            "inputs": [p.to_dict() for p in self.inputs.values()],
            "outputs": [p.to_dict() for p in self.outputs.values()],
            "settings": [s.to_dict() for s in self.settings.values()],
            "metrics": [m.to_dict() for m in self.metrics.values()],
            "code": list(self.code), "requires": list(self.requires), "resources": dict(self.resources),
            **({"python_lock": dict(self.python_lock)} if self.python_lock else {}),
            "files": [_file_record(self.root, rel) for rel in self.files],
        }


def check_connection(source: Module, output: str, target: Module, input: str) -> None:
    """Raise `ModuleError` unless `source`'s `output` may feed `target`'s `input`."""
    if output not in source.outputs:
        raise ModuleError(_unknown("output", output, source.outputs), where=source.label)
    if input not in target.inputs:
        raise ModuleError(_unknown("input", input, target.inputs), where=target.label)
    out_type, in_type = source.outputs[output].type, target.inputs[input].type
    reason = port_mismatch(source.outputs[output], target.inputs[input])
    if reason is None:
        return
    if not compatible(out_type, in_type):
        raise ModuleError(
            f"output '{output}' of {source.name} has type {out_type}, but input '{input}' of "
            f"{target.name} expects {in_type}"
        )
    raise ModuleError(f"{source.name}.{output} cannot feed {target.name}.{input}: {reason}")


def run_module(
    module: Module | str | os.PathLike[str],
    inputs: Mapping[str, Any],
    settings: Mapping[str, Any] | None = None,
    *,
    cache: Cache | None = None,
    mode: str | None = None,
    require_cached: bool = False,
    cpu_limit: int | None = None,
) -> dict[str, Artifact]:
    """Run one module as a cached stage outside an experiment (`Cache.run`)."""
    mod = module if isinstance(module, Module) else load_module(module)
    mod.check_inputs(inputs)
    resolved = mod.resolve_settings(settings)
    cache = cache if cache is not None else Cache()
    if cpu_limit is not None and mod.resources.get("cpus", 1) > cpu_limit:
        raise ModuleError(f"{mod.name} asks for more CPUs than the limit of {cpu_limit}")
    result = cache.run(mod.stage(), inputs=dict(inputs), settings=resolved, mode=mode,
                       require_cached=require_cached, cpu_limit=cpu_limit)
    return mod._outputs(result)


# ---------------------------------------------------------------------------- loading


def load_module(path: str | os.PathLike[str]) -> Module:
    """Read and validate a module folder (or its `module.json`). Raises `ModuleError`."""
    if Path(path).name.endswith(".module.json") and not Path(path).is_dir():
        if __package__ == "praxic_cache":
            raise ModuleError("Use full Praxic to load a linked definition or export a standalone pack")
        from .linked import load_linked
        return load_linked(Path(path))
    root, manifest_path = _locate(Path(path))
    raw = _read_regular(manifest_path, what="manifest")
    return _validate_manifest(root, manifest_path, raw)[1]


def _validate_manifest(root: Path, manifest_path: Path, raw: bytes) -> tuple[dict[str, Any], Module]:
    """Check one byte snapshot against the module directory without running it."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ModuleError(f"{manifest_path} is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ModuleError(f"{manifest_path} must hold a JSON object")
    problems: list[str] = []
    module = _parse(root, data, problems)
    if module is not None:
        problems.extend(_check_files(module))
    if problems or module is None:
        name = data.get("name") if isinstance(data.get("name"), str) else root.name
        raise ModuleError(problems, where=f"module {name} ({manifest_path})")
    return data, replace(module, manifest_sha256=hashlib.sha256(raw).hexdigest())


def validate_module(path: str | os.PathLike[str]) -> list[str]:
    """Problems with a module folder or pack archive; an empty list means it is valid."""
    try:
        if _is_archive(Path(path)):
            with tempfile.TemporaryDirectory(prefix="praxic-module-") as tmp:
                install_module(path, Path(tmp) / "module")
        else:
            load_module(path)
    except ModuleError as exc:
        return exc.problems
    except OSError as exc:
        return [str(exc)]
    return []


def inspect_module(path: str | os.PathLike[str]) -> dict[str, Any]:
    """`Module.to_dict()` of a module folder, or of a pack archive (verified, never executed)."""
    p = Path(path)
    if not _is_archive(p):
        return load_module(p).to_dict()
    with tempfile.TemporaryDirectory(prefix="praxic-module-") as tmp:
        snapshot = Path(tmp) / "archive.zip"
        digest = _snapshot_pack(p, snapshot)
        description = _install_snapshot(snapshot, Path(tmp) / "module", MAX_PACK_BYTES).to_dict()
    description["root"] = None
    description["archive"] = str(p.resolve())
    description["archive_sha256"] = digest
    return description


def check_module_env(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Compare a folder or archive's pins with this interpreter without importing the module."""
    info = inspect_module(path)
    return _check_pins(Path(os.path.abspath(sys.executable)), info.get("python_lock", {}))


def _locate(path: Path) -> tuple[Path, Path]:
    if path.name == MANIFEST and not path.is_dir():
        manifest = path
    elif path.is_dir():
        manifest = path / MANIFEST
    elif not path.exists():
        raise ModuleError(f"{path} does not exist; pass a module folder or its {MANIFEST}")
    elif _is_archive(path):
        raise ModuleError(f"{path} is a module pack; install it into a new folder with `praxic module install` first")
    else:
        raise ModuleError(f"{path} is not a module folder; pass the folder that holds {MANIFEST}")
    if not os.path.lexists(manifest):
        raise ModuleError(f"no {MANIFEST} in {manifest.parent}; create one with `praxic module init`")
    return manifest.parent.resolve(), manifest


def _read_regular(path: Path, *, what: str) -> bytes:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise ModuleError(f"{what} {path} is a symbolic link; modules hold regular files only")
    if not stat.S_ISREG(st.st_mode):
        raise ModuleError(f"{what} {path} is not a regular file")
    return path.read_bytes()


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")


def _parse(root: Path, data: dict[str, Any], problems: list[str]) -> Module | None:
    fmt = data.get("praxic_module")
    if fmt != FORMAT:
        if fmt is None:
            problems.append(f'missing "praxic_module": {FORMAT} (the manifest format version)')
        else:
            problems.append(f"manifest format {fmt!r} is not supported; this Praxic reads format {FORMAT}")
        return None
    for key in data:
        if key not in _TOP_KEYS and not key.startswith("x-"):
            problems.append(_unknown("manifest key", key, _TOP_KEYS) + ' (prefix custom keys with "x-")')

    name = _text(data, "name", problems, required=True)
    if name and not _NAME_RE.match(name):
        problems.append(f"name {name!r} must be 1-64 lowercase letters, digits, '.', '_' or '-', starting with a letter or digit")
    version = _text(data, "version", problems, required=True)
    if version and not _VERSION_RE.match(version):
        problems.append(f"version {version!r} must be letters, digits, '.', '+', '_' or '-' (for example 1.0.0)")
    category = _text(data, "category", problems) or None
    description = _text(data, "description", problems)
    runtime = data.get("runtime", "python")
    if runtime not in RUNTIMES:
        problems.append(f"runtime must be one of {', '.join(RUNTIMES)}, got {runtime!r}")
    entry = _rel_path(data.get("entry"), "entry", problems)
    if entry and runtime == "python" and not entry.endswith(".py"):
        problems.append(f"entry {entry!r} of a python module must be a .py file")
    code = tuple(_list_of(data, "code", problems, lambda v, w: _rel_path(v, w, problems)))
    requires = tuple(_list_of(data, "requires", problems, lambda v, w: v if _is_text(v, w, problems) else None))

    python_lock = _parse_lock(data, runtime, problems)
    qualified = data.get("qualified_flags", False)
    if type(qualified) is not bool:
        problems.append("qualified_flags must be boolean")
    names: dict[str, str] = {}

    def claim(kind: str, key: str) -> bool:
        if not isinstance(key, str) or not _FIELD_RE.match(key):
            problems.append(f"{kind} name {key!r} must be lowercase letters, digits and '_', starting with a letter")
            return False
        if key in _RESERVED:
            problems.append(f"{kind} name {key!r} is reserved")
            return False
        if key in names and not qualified:
            problems.append(f"{kind} name {key!r} is already used by {names[key]} '{key}'; names share one --flag namespace")
            return False
        names[key] = kind
        return True

    inputs: dict[str, Port] = {}
    for key, spec in _section(data, "inputs", problems).items():
        if claim("input", key) and (port := _port(key, spec, problems, output=False)) is not None:
            inputs[key] = port
    outputs: dict[str, Port] = {}
    for key, spec in _section(data, "outputs", problems).items():
        if claim("output", key) and (port := _port(key, spec, problems, output=True)) is not None:
            outputs[key] = port
    if not outputs and not any(p.startswith(("output", "outputs")) for p in problems):
        problems.append('declare at least one output under "outputs", such as {"result": {"type": "table/csv", "ext": ".csv"}}')
    settings: dict[str, Setting] = {}
    for key, spec in _section(data, "settings", problems).items():
        if claim("setting", key) and (setting := _setting(key, spec, problems)) is not None:
            settings[key] = setting
    metrics: dict[str, Metric] = {}
    for key, spec in _section(data, "metrics", problems).items():
        if (metric := _metric(key, spec, problems)) is not None:
            metrics[key] = metric

    resources: dict[str, Any] = {}
    raw_resources = data.get("resources", {})
    if not isinstance(raw_resources, dict):
        problems.append("resources must be an object such as {\"cpus\": 1, \"mem\": \"2G\", \"time\": \"00:10:00\"}")
    else:
        try:
            resources = normalize_resources(raw_resources, where="resources")
        except ValueError as exc:
            problems.append(str(exc))

    if problems or not (name and version and entry) or runtime not in RUNTIMES:
        if not problems:
            problems.append("manifest is incomplete")
        return None
    return Module(
        root=root, name=name, version=version, runtime=runtime, entry=entry, description=description,
        category=category, inputs=inputs, outputs=outputs, settings=settings, metrics=metrics, qualified_flags=qualified,
        code=code, requires=requires, resources=resources, python_lock=python_lock,
    )


def _port(key: str, spec: Any, problems: list[str], *, output: bool) -> Port | None:
    kind = "output" if output else "input"
    if isinstance(spec, str):
        spec = {"type": spec}
    if not isinstance(spec, dict):
        problems.append(f"{kind} '{key}' must be an object with a \"type\"")
        return None
    allowed = _OUTPUT_KEYS if output else _INPUT_KEYS
    for extra in spec:
        if extra not in allowed:
            problems.append(_unknown(f"{kind} '{key}' field", extra, allowed))
    port_type = spec.get("type")
    if not isinstance(port_type, str) or not _TYPE_RE.match(port_type):
        problems.append(f"{kind} '{key}' needs a \"type\" such as \"table/csv\" or \"file\", got {port_type!r}")
        return None
    if "contract" in spec:
        try:
            _validate_contract(spec["contract"], f"{kind} '{key}'")
        except ModuleError as exc:
            problems.extend(exc.problems)
            return None
    description = spec.get("description", "")
    if not isinstance(description, str):
        problems.append(f"{kind} '{key}' description must be text")
        description = ""
    if output:
        ext = spec.get("ext")
        try:
            _validate_ext(ext)  # type: ignore[arg-type]
        except ValueError:
            problems.append(f"output '{key}' needs an \"ext\" file extension such as \".csv\", got {ext!r}")
            return None
        return Port(key, port_type, description, ext=ext, contract=spec.get("contract"))
    flags = {}
    for flag in ("optional", "multiple"):
        value = spec.get(flag, False)
        if not isinstance(value, bool):
            problems.append(f"input '{key}' {flag} must be true or false")
            value = False
        flags[flag] = value
    return Port(key, port_type, description, contract=spec.get("contract"), **flags)


def _setting(key: str, spec: Any, problems: list[str]) -> Setting | None:
    where = f"setting '{key}'"
    if not isinstance(spec, dict):
        problems.append(f"{where} must be an object with a \"type\"")
        return None
    for extra in spec:
        if extra not in _SETTING_KEYS:
            problems.append(_unknown(f"{where} field", extra, _SETTING_KEYS))
    kind = spec.get("type")
    if kind not in SETTING_TYPES:
        problems.append(f"{where} type must be one of {', '.join(SETTING_TYPES)}, got {kind!r}")
        return None
    numeric = kind in ("int", "float")
    bounds: dict[str, float | None] = {}
    for bound in ("min", "max"):
        value = spec.get(bound)
        if value is not None and (not numeric or isinstance(value, bool) or not isinstance(value, (int, float))):
            problems.append(f"{where} {bound} must be a number" + ("" if numeric else " and only applies to int or float settings"))
            value = None
        bounds[bound] = value
    if bounds["min"] is not None and bounds["max"] is not None and bounds["min"] > bounds["max"]:
        problems.append(f"{where} min {bounds['min']} is greater than max {bounds['max']}")
        return None
    description = spec.get("description", "")
    if not isinstance(description, str):
        problems.append(f"{where} description must be text")
        description = ""
    setting = Setting(key, kind, required="default" not in spec, description=description, **bounds)
    choices = spec.get("choices")
    if choices is not None:
        if not isinstance(choices, list) or not choices:
            problems.append(f"{where} choices must be a non-empty list")
            return None
        try:
            checked = tuple(setting.check(c) for c in choices)
        except ModuleError as exc:
            problems.append(f"{where} choices: {exc.problems[0]}")
            return None
        if len(set(checked)) != len(checked):
            problems.append(f"{where} choices contain duplicates")
            return None
        setting = replace(setting, choices=checked)
    if "default" in spec:
        try:
            default = replace(setting, required=True).check(spec["default"]) if spec["default"] is not None else None
        except ModuleError as exc:
            problems.append(f"{where} default: {exc.problems[0]}")
            return None
        setting = replace(setting, default=default)
    return setting


def _metric(key: str, spec: Any, problems: list[str]) -> Metric | None:
    where = f"metric '{key}'"
    if not isinstance(key, str) or not key:
        problems.append(f"metric name {key!r} must be non-empty text")
        return None
    if not isinstance(spec, dict):
        problems.append(f"{where} must be an object with a \"label\"")
        return None
    for extra in spec:
        if extra not in _METRIC_KEYS:
            problems.append(_unknown(f"{where} field", extra, _METRIC_KEYS))
    label = spec.get("label", key)
    unit = spec.get("unit", "")
    description = spec.get("description", "")
    direction = spec.get("direction")
    if not all(isinstance(v, str) for v in (label, unit, description)):
        problems.append(f"{where} label, unit and description must be text")
        return None
    if direction is not None and direction not in DIRECTIONS:
        problems.append(f"{where} direction must be minimize, maximize or omitted, got {direction!r}")
        return None
    return Metric(key, label, unit, direction, description)


def _check_files(module: Module) -> list[str]:
    problems: list[str] = []
    seen: dict[str, str] = {}
    for rel in module.files[1:]:
        folded = rel.casefold()
        if folded in seen:
            problems.append(f"file {rel!r} is declared twice" + ("" if seen[folded] == rel else f" (as {seen[folded]!r})"))
            continue
        seen[folded] = rel
        problem = _check_member(module.root, rel)
        if problem:
            problems.append(problem)
            continue
        path = module.root / rel
        if rel.endswith(".py") and module.runtime == "python":
            try:
                ast.parse(path.read_bytes(), filename=rel)  # syntax check only, nothing is executed
            except (SyntaxError, ValueError) as exc:
                line = getattr(exc, "lineno", None)
                problems.append(f"{rel}{f' line {line}' if line else ''}: Python syntax error: {getattr(exc, 'msg', exc)}")
        if (rel == module.entry and module.runtime == "executable" and os.name == "posix"
                and not os.access(path, os.X_OK)):
            problems.append(f"entry {rel!r} is not executable; run `chmod +x {rel}`")
    return problems


def _check_member(root: Path, rel: str) -> str | None:
    """Problem with the declared file `rel` under `root`: missing, a symlink on the way, or not regular."""
    current = root
    for part in PurePosixPath(rel).parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return f"declared file {rel!r} does not exist in {root}"
        if stat.S_ISLNK(st.st_mode):
            return f"declared file {rel!r} goes through the symbolic link {current}; modules hold regular files only"
    if not stat.S_ISREG(os.lstat(current).st_mode):
        return f"declared file {rel!r} is not a regular file"
    return None


def _rel_path(value: Any, where: str, problems: list[str]) -> str | None:
    """A safe, portable relative POSIX path, or None after recording why not."""
    if not isinstance(value, str) or not value:
        problems.append(f"{where} must be a relative file path such as \"main.py\", got {value!r}")
        return None
    problem = _path_problem(value)
    if problem:
        problems.append(f"{where} {value!r} {problem}")
        return None
    if value in (MANIFEST, PACK_INDEX):
        problems.append(f"{where} {value!r} is reserved")
        return None
    return value


def _path_problem(value: str) -> str | None:
    if "\\" in value or ":" in value or value.startswith("/"):
        return "must be a relative path with '/' separators"
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "must not contain empty, '.' or '..' parts"
    if not all(_PART_RE.match(p) for p in parts):
        return "may only use letters, digits, '_', '.', '+' and '-' in each part"
    return None


def _section(data: dict[str, Any], key: str, problems: list[str]) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        problems.append(f"{key} must be an object keyed by name")
        return {}
    return value


def _list_of(data: dict[str, Any], key: str, problems: list[str], item: Any) -> list[Any]:
    value = data.get(key, [])
    if not isinstance(value, list):
        problems.append(f"{key} must be a list")
        return []
    return [v for i, raw in enumerate(value) if (v := item(raw, f"{key}[{i}]")) is not None]


def _text(data: dict[str, Any], key: str, problems: list[str], *, required: bool = False) -> str:
    value = data.get(key)
    if value is None:
        if required:
            problems.append(f'missing "{key}"')
        return ""
    if not isinstance(value, str) or (required and not value):
        problems.append(f"{key} must be {'non-empty ' if required else ''}text, got {value!r}")
        return ""
    return value


def _is_text(value: Any, where: str, problems: list[str]) -> bool:
    if isinstance(value, str) and value:
        return True
    problems.append(f"{where} must be non-empty text, got {value!r}")
    return False


def _unknown(kind: str, key: Any, known: Any) -> str:
    names = sorted(str(k) for k in known)
    close = difflib.get_close_matches(str(key), names, n=1)
    hint = f"; did you mean '{close[0]}'?" if close else (f"; known: {', '.join(names)}" if names else "")
    return f"unknown {kind} '{key}'{hint}"


def _show(value: Any) -> str:
    return json.dumps(value) if isinstance(value, (str, bool)) else repr(value)


def _check_input_item(name: str, port: Port, item: Any) -> list[str]:
    if isinstance(item, Artifact):
        stage_name = object.__getattribute__(item, "stage")  # safe on a PendingArtifact
        out_name = object.__getattribute__(item, "name")
        source = getattr(item, "_praxic_port", None)
        out_type = source.type if source else _OUTPUT_TYPES.get((stage_name, out_name))
        if out_type is not None and not compatible(out_type, port.type):
            return [f"input '{name}' expects {port.type}, got output '{out_name}' of {stage_name} ({out_type})"]
        if source:
            reason = port_mismatch(source, port)
            return [f"input '{name}' from {stage_name}.{out_name}: {reason}"] if reason else []
        if port.contract:
            return [f"input '{name}' requires a declared contract, got an artifact without provenance"]
        return []
    if isinstance(item, (str, os.PathLike)):
        if not Path(item).is_file():
            return [f"input '{name}': file {os.fspath(item)!r} does not exist"]
        if port.contract:
            return [f"input '{name}' requires a declared contract, got a bare path"]
        return []
    return [f"input '{name}' must be a file path or an Artifact, got {type(item).__name__}"]


def _file_record(root: Path, rel: str) -> dict[str, Any]:
    path = root / rel
    return {"path": rel, "sha256": _sha256_file(path), "size": path.stat().st_size,
            "executable": bool(path.stat().st_mode & stat.S_IXUSR)}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------- template


def init_module(directory: str | os.PathLike[str], *, name: str | None = None) -> Module:
    """Write a runnable starter module (with an example input) into a new or empty folder."""
    target = Path(directory)
    if os.path.lexists(target) and (not target.is_dir() or target.is_symlink() or any(target.iterdir())):
        raise ModuleError(f"{target} already exists and is not an empty folder; choose a new folder")
    module_name = name or re.sub(r"[^a-z0-9._-]+", "-", target.resolve().name.lower()).strip("-._") or "my-module"
    if not _NAME_RE.match(module_name):
        raise ModuleError(f"module name {module_name!r} must be lowercase letters, digits, '.', '_' or '-'")
    target.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(_TEMPLATE_MANIFEST)
    manifest["name"] = module_name
    files = {
        MANIFEST: json.dumps(manifest, indent=2) + "\n",
        "main.py": _TEMPLATE_MAIN,
        "csvio.py": _TEMPLATE_HELPERS,
        "example.csv": "value\n1.5\n2\n4.25\n-3\n",
    }
    for rel, text in files.items():
        with open(target / rel, "x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    return load_module(target)


_TEMPLATE_MANIFEST = """{
  "praxic_module": 1,
  "name": "starter",
  "version": "0.1.0",
  "category": "transform",
  "description": "Multiply every value in a one-column CSV file by a factor and report their sum.",
  "runtime": "python",
  "entry": "main.py",
  "code": ["csvio.py"],
  "inputs": {
    "values": {"type": "table/csv", "description": "CSV file with a header row and one numeric column."}
  },
  "outputs": {
    "scaled": {"type": "table/csv", "ext": ".csv", "description": "The scaled values, same header."}
  },
  "settings": {
    "factor": {"type": "float", "default": 2.0, "min": -1000, "max": 1000, "description": "Multiplier."},
    "rounding": {"type": "str", "default": "none", "choices": ["none", "integer"], "description": "Round results."}
  },
  "metrics": {
    "total": {"label": "Sum of scaled values", "unit": "", "direction": "maximize"}
  },
  "resources": {"cpus": 1, "mem": "1G", "time": "00:05:00"}
}"""

_TEMPLATE_MAIN = '''"""Starter module: an ordinary script. Praxic passes every input, setting and output as --name VALUE
and, because the manifest declares metrics, --info PATH for a JSON object of metric values."""

import argparse
import json

from csvio import read_column, write_column


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--values", required=True)
    parser.add_argument("--factor", type=float, required=True)
    parser.add_argument("--rounding", choices=["none", "integer"], required=True)
    parser.add_argument("--scaled", required=True)
    parser.add_argument("--info")
    args = parser.parse_args()

    header, values = read_column(args.values)
    scaled = [v * args.factor for v in values]
    if args.rounding == "integer":
        scaled = [float(round(v)) for v in scaled]
    write_column(args.scaled, header, scaled)
    if args.info:
        with open(args.info, "w", encoding="utf-8") as fh:
            json.dump({"total": sum(scaled)}, fh)


if __name__ == "__main__":
    main()
'''

_TEMPLATE_HELPERS = '''"""CSV helpers. Declared under "code" in module.json, so editing this file invalidates cached results."""

import csv


def read_column(path):
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        raise SystemExit(f"{path} is empty; expected a header row and numbers")
    return rows[0][0], [float(row[0]) for row in rows[1:] if row]


def write_column(path, header, values):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\\n")
        writer.writerow([header])
        writer.writerows([[repr(v)] for v in values])
'''


# ---------------------------------------------------------------------------- packs


def pack_module(path: str | os.PathLike[str], archive: str | os.PathLike[str] | None = None, *,
                expected_files: list[dict] | None = None) -> dict[str, Any]:
    """Write the module's declared files to a new zip archive with a SHA-256 index.

    The archive is byte-for-byte reproducible (sorted entries, fixed timestamps) and holds only
    `module.json`, the entry and the code files. Refuses to overwrite `archive`, which defaults
    to `<name>-<version>.praxic.zip` in the current folder. Returns the archive path, its SHA-256
    and the file index."""
    module = load_module(path)
    target = Path(archive) if archive is not None else Path.cwd() / f"{module.name}-{module.version}.praxic.zip"
    if os.path.lexists(target):
        raise ModuleError(f"{target} already exists; choose another archive name or remove it first")
    records = sorted((_file_record(module.root, rel) for rel in module.files), key=lambda r: r["path"])
    if expected_files is not None and records != sorted(expected_files, key=lambda item: item["path"]):
        raise ModuleError("Module files changed since the preview. Review the inventory again.")
    index = {"praxic_module_pack": PACK_FORMAT, "name": module.name, "version": module.version, "files": records}
    fh = open(target, "xb")  # noqa: SIM115  refuses to overwrite, even a file created since the check
    try:
        with fh, zipfile.ZipFile(fh, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            _zip_write(zf, PACK_INDEX, (json.dumps(index, indent=2, sort_keys=True) + "\n").encode(), False)
            for record in records:
                data = (module.root / record["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != record["sha256"]:
                    raise ModuleError(f"{record['path']} changed while packing; try again")
                _zip_write(zf, record["path"], data, record["executable"])
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return {"archive": str(target.resolve()), "sha256": _sha256_file(target), "name": module.name,
            "version": module.version, "files": records}


def _zip_write(zf: zipfile.ZipFile, name: str, data: bytes, executable: bool) -> None:
    info = zipfile.ZipInfo(name, date_time=_ZIP_EPOCH)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
    zf.writestr(info, data)


def _publish(source: Path, target: Path) -> None:
    # Linux RENAME_NOREPLACE also protects an empty directory created during restore.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise ModuleError("atomic restore requires Linux renameat2")
    at_fdcwd, rename_noreplace = -100, 1
    if libc.renameat2(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(target), rename_noreplace):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target)


def _snapshot_pack(source: Path, snapshot: Path, *, limit: int = MAX_PACK_BYTES + (16 << 20)) -> str:
    """Pin one private copy, even if a sync client replaces the original during verification."""
    digest = hashlib.sha256()
    if source.is_symlink():
        raise ModuleError(f"{source} must be a regular archive without symlinks")
    fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as src, snapshot.open("xb") as dst:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ModuleError(f"{source} must be a regular archive")
        while chunk := src.read(1 << 20):
            if dst.tell() + len(chunk) > limit:
                raise ModuleError(f"oversized archive {source}")
            digest.update(chunk)
            dst.write(chunk)
    return digest.hexdigest()


def install_module(
    archive: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    sha256: str | None = None,
    max_bytes: int = MAX_PACK_BYTES,
) -> Module:
    """Verify a pack and unpack it into the new folder `destination`; return the loaded module.

    Checks the archive's SHA-256 against `sha256` when given, then refuses symbolic links,
    absolute or `..` paths, duplicate or undeclared entries, size or digest mismatches and an
    existing destination. Nothing from the pack is executed and no dependency is installed."""
    source = Path(archive)
    dest = Path(destination)
    if os.path.lexists(dest):
        raise ModuleError(f"{dest} already exists; installing never overwrites, choose a new folder")
    if not dest.parent.is_dir():
        raise ModuleError(f"{dest.parent} does not exist; create the parent folder first")
    if not source.is_file():
        raise ModuleError(f"{source} is not a file")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        snapshot = Path(tmp) / "archive.zip"
        actual = _snapshot_pack(source, snapshot, limit=max_bytes + (16 << 20))
        if sha256 is not None and actual != sha256.strip().lower():
            raise ModuleError(f"{source} has SHA-256 {actual}, expected {sha256}")
        return _install_snapshot(snapshot, dest, max_bytes)


def _install_snapshot(source: Path, dest: Path, max_bytes: int) -> Module:
    index, blobs = _read_pack(source, max_bytes)
    staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.installing-", dir=dest.parent))
    try:
        for rel, data in blobs.items():
            target = staging.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as fh:
                fh.write(data)
            target.chmod(0o755 if index[rel]["executable"] else 0o644)
        staging.chmod(0o755)
        module = load_module(staging)
        if set(module.files) != set(blobs):
            extra = sorted(set(blobs) - set(module.files))
            missing = sorted(set(module.files) - set(blobs))
            raise ModuleError(f"pack files do not match the manifest (extra: {extra or 'none'}, missing: {missing or 'none'})")
        if os.path.lexists(dest):
            raise ModuleError(f"{dest} appeared while installing; nothing was overwritten")
        _publish(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return load_module(dest)


def _read_pack(archive: Path, max_bytes: int) -> tuple[dict[str, dict[str, Any]], dict[str, bytes]]:
    where = f"pack {archive}"
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise ModuleError(f"not a zip archive ({exc})", where=where) from None
    with zf:
        infos = zf.infolist()
        problems: list[str] = []
        seen: set[str] = set()
        for info in infos:
            name = info.filename
            folded = name.casefold()
            if folded in seen:
                problems.append(f"entry {name!r} appears more than once")
            seen.add(folded)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                problems.append(f"entry {name!r} is a symbolic link")
            elif info.is_dir() or (mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                problems.append(f"entry {name!r} is not a regular file")
            elif name != PACK_INDEX and (problem := _path_problem(name)):
                problems.append(f"entry {name!r} {problem}")
            if info.flag_bits & 0x1:
                problems.append(f"entry {name!r} is encrypted")
        total = sum(info.file_size for info in infos)
        if total > max_bytes:
            problems.append(f"unpacks to {total} bytes, over the {max_bytes} byte limit")
        if problems:
            raise ModuleError(problems, where=where)
        if PACK_INDEX not in seen:
            raise ModuleError(f"no {PACK_INDEX}; make packs with `praxic module pack`", where=where)
        try:
            index = json.loads(zf.read(PACK_INDEX).decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ModuleError(f"{PACK_INDEX} is not valid JSON: {exc}", where=where) from None
        if not isinstance(index, dict) or index.get("praxic_module_pack") != PACK_FORMAT:
            raise ModuleError(f"{PACK_INDEX} is not a format {PACK_FORMAT} pack index", where=where)
        files = index.get("files")
        records: dict[str, dict[str, Any]] = {}
        for record in files if isinstance(files, list) else [None]:
            if not (isinstance(record, dict) and isinstance(record.get("path"), str)
                    and isinstance(record.get("sha256"), str) and isinstance(record.get("size"), int)
                    and isinstance(record.get("executable", False), bool)):
                raise ModuleError(f"{PACK_INDEX} lists a malformed file record: {record!r}", where=where)
            if record["path"] in records:
                problems.append(f"{PACK_INDEX} lists {record['path']!r} twice")
            records[record["path"]] = {**record, "executable": record.get("executable", False)}
        entries = {info.filename for info in infos} - {PACK_INDEX}
        for name in sorted(entries - set(records)):
            problems.append(f"entry {name!r} is not listed in {PACK_INDEX}")
        for name in sorted(set(records) - entries):
            problems.append(f"{PACK_INDEX} lists {name!r}, which the archive does not hold")
        if MANIFEST not in records:
            problems.append(f"the pack holds no {MANIFEST}")
        if problems:
            raise ModuleError(problems, where=where)
        blobs: dict[str, bytes] = {}
        for rel, record in records.items():
            try:
                data = zf.read(rel)
            except (zipfile.BadZipFile, OSError, ValueError) as exc:
                raise ModuleError(f"entry {rel!r} is corrupt: {exc}", where=where) from None
            if len(data) != record["size"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
                problems.append(f"entry {rel!r} does not match its size or SHA-256 in {PACK_INDEX}")
            blobs[rel] = data
        if problems:
            raise ModuleError(problems, where=where)
        return records, blobs


def _is_archive(path: Path) -> bool:
    return path.is_file() and path.name != MANIFEST and zipfile.is_zipfile(path)

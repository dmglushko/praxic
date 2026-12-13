"""Portable project settings, machine defaults and explicit runtime limits."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ._evidence import load_json

__all__ = ["Settings", "config_path", "load_config", "new_config", "read_config",
           "resolve_config", "save_config", "validate_config"]

PROFILES = {
    "quick": ("Quick start", "Use the defaults supplied by each experiment.", {}),
    "development": ("Development", "Run independent steps together and link final outputs.",
                    {"execution.lazy": True, "cache.bundle": "link"}),
    "research": ("Research", "Verify cached bytes and keep final outputs with each run.",
                 {"cache.verify_hashes": True, "cache.bundle": "outputs"}),
    "hpc": ("HPC", "Prepare a small Slurm pool and verify cached inputs.",
            {"cache.verify_hashes": True, "slurm.workers": 4, "slurm.cpus": 2,
             "slurm.mem": "8G", "slurm.time": "02:00:00"}),
    "publication": ("Publication", "Run fresh measurements and retain intermediate outputs.",
                    {"execution.repeats": 3, "execution.warmup": 1, "cache.mode": "off",
                     "cache.bundle": "stages", "cache.verify_hashes": True}),
}
FORMAT = "praxic-config"
VERSION = 1
SCOPES = ("project", "machine")
_METADATA = ("format", "version", "scope")
_PRESETS = ("generic", "numerical-simulation", "optimization", "machine-learning",
            "stochastic-simulation", "signal-processing", "time-series")


@dataclass(frozen=True)
class Field:
    title: str
    kind: str = "int"
    default: Any = None
    choices: tuple[str, ...] = ()
    minimum: int = 1
    unit: str = ""


# The CLI and Studio use this same field list and parser. An omitted setting
# inherits the previous layer. A None default leaves control with the caller.
FIELDS = {
    "profile": Field("Profile", "choice", "quick", tuple(PROFILES)),
    "preset": Field("Scientific preset", "choice", "generic", _PRESETS),
    "execution.cores": Field("CPU cores"),
    "execution.lazy": Field("Run independent steps in parallel", "bool"),
    "execution.repeats": Field("Measured repetitions"),
    "execution.warmup": Field("Warmup runs", minimum=0),
    "execution.continue_on_error": Field("Continue after a failed branch", "bool"),
    "execution.max_branches": Field("Branch limit"),
    "launch.max_new_stage_executions": Field("New stage requests", minimum=0),
    "launch.timeout_s": Field("Wall time", unit="s"),
    "cache.mode": Field("Cache policy", "choice", choices=("use", "read_only", "refresh", "off")),
    "cache.verify_hashes": Field("Verify cached bytes", "bool", False),
    "cache.bundle": Field("Keep with saved runs", "choice", choices=("link", "outputs", "stages")),
    "resident.cpu_mb": Field("Host memory", unit="MiB"),
    "resident.gpu_mb": Field("Memory per GPU", unit="MiB"),
    "resident.max_cached": Field("Released values to keep", minimum=0),
    "replay.cores": Field("CPU cores", default=1),
    "replay.timeout_s": Field("Wall time", default=120, unit="s"),
    "replay.memory_mb": Field("Address space per process", default=1024, unit="MiB"),
    "replay.scratch_mb": Field("Scratch space", default=512, unit="MiB"),
    "slurm.workers": Field("Workers"),
    "slurm.cpus": Field("CPUs per worker"),
    "slurm.gpus": Field("GPUs per worker", default=0, minimum=0),
    "slurm.mem": Field("Memory per worker", "memory"),
    "slurm.time": Field("Time limit", "time"),
    "machine.max_cores": Field("Local CPU ceiling"),
    "machine.memory_mb": Field("Host memory ceiling", unit="MiB"),
    "machine.gpu_ids": Field("Queue GPU IDs", "devices"),
    "machine.resource_pool": Field("Shared queue pool", "path"),
    "machine.gpu_memory_mb": Field("Device memory ceiling", unit="MiB"),
    "machine.cache_dir": Field("Cache directory", "path"),
    "machine.cache_max_gb": Field("Cache capacity", "number", minimum=0, unit="GiB"),
    "machine.lock_mode": Field("Cache locking", "choice", choices=("flock", "lockfile", "none")),
    "machine.slurm_cache_dir": Field("Shared cache directory", "path"),
    "machine.partition": Field("Slurm partition", "name"),
    "machine.account": Field("Slurm account", "name"),
}
_ENV = {
    "PRAXIC_PROFILE": "profile",
    "PRAXIC_CORES": "execution.cores",
    "PRAXIC_CACHE_DIR": "machine.cache_dir",
    "PRAXIC_CACHE_MAX_GB": "machine.cache_max_gb",
    "PRAXIC_CACHE_LOCK_MODE": "machine.lock_mode",
}
_GROUPS = {name.split(".")[0] for name in FIELDS if "." in name}
_CAPS = {
    "execution.cores": "machine.max_cores", "replay.cores": "machine.max_cores",
    "resident.cpu_mb": "machine.memory_mb", "resident.gpu_mb": "machine.gpu_memory_mb",
}


def _scope(value: str) -> str:
    if value not in SCOPES:
        raise ValueError(f"Expected project or machine scope, got {value!r}")
    return value


def config_path(scope: str = "project", *, env: Mapping[str, str] | None = None) -> Path:
    """Return a path without creating anything. Only the current directory is searched."""
    env = os.environ if env is None else env
    if _scope(scope) == "machine":
        base = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        path = env.get("PRAXIC_MACHINE_CONFIG") or base / "praxic" / "config.json"
    else:
        path = env.get("PRAXIC_CONFIG") or "praxic.json"
    return Path(path).expanduser().absolute()


def new_config(scope: str = "project", *, profile: str | None = None) -> dict:
    data = {"format": FORMAT, "version": VERSION, "scope": _scope(scope)}
    if profile is not None:
        data["profile"] = _check("profile", profile)
    return data


def _check(key: str, value: Any) -> Any:
    field = FIELDS.get(key)
    if field is None:
        raise ValueError(f"Unknown setting {key!r}")
    kind = field.kind
    if kind == "choice":
        if value not in field.choices:
            raise ValueError(f"{key} must be one of {', '.join(field.choices)}")
    elif kind == "bool":
        if type(value) is not bool:
            raise ValueError(f"{key} must be true or false")
    elif kind in ("int", "number"):
        valid = type(value) is int or (kind == "number" and type(value) is float and math.isfinite(value))
        if not valid or not field.minimum <= value <= 2**31 - 1:
            raise ValueError(f"{key} must be a finite {kind} between {field.minimum} and {2**31 - 1}")
    elif kind == "devices":
        if (not isinstance(value, list) or any(type(v) not in (str, int) or
                not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./-]*", str(v)) or v == "NoDevFiles" for v in value)
                or len(set(map(str, value))) != len(value)):
            raise ValueError(f"{key} must be a list of distinct GPU IDs")
        value = list(map(str, value))
    else:
        if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError(f"{key} must be nonempty text without control characters")
        value.encode("utf-8")
        if kind == "name" and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", value):
            raise ValueError(f"{key} must be a Slurm identifier")
        if kind == "memory" and not re.fullmatch(r"[1-9][0-9]*[KMGT]?", value):
            raise ValueError(f"{key} must use a size such as 8G or 512M")
        if kind == "time":
            from .resources import time_seconds

            if not re.fullmatch(r"[0-9:-]+", value) or time_seconds(value) <= 0:
                raise ValueError(f"{key} must use a positive Slurm time such as 01:00:00")
        if kind == "path" and not (Path(value).is_absolute() or value.startswith("~/")):
            raise ValueError(f"{key} needs an absolute path or a path starting with ~/")
    return value


def parse_setting(key: str, text: str) -> Any:
    """Parse a single CLI or editor field using the same rules as a file."""
    if key not in FIELDS:
        raise ValueError(f"Unknown setting {key!r}")
    kind = FIELDS[key].kind
    if kind in ("int", "number", "bool", "devices"):
        try:
            value = load_json(text)
        except ValueError as exc:
            raise ValueError(f"Invalid {key}. Expected a JSON {kind}") from exc
    else:
        value = text
    return _check(key, value)


def _entries(data: Mapping[str, Any]) -> dict[str, Any]:
    flat = {}
    for key, value in data.items():
        if key in _METADATA:
            continue
        if key in _GROUPS:
            if not isinstance(value, dict):
                raise ValueError(f"{key} must be an object")
            for name, item in value.items():
                flat[f"{key}.{name}"] = _check(f"{key}.{name}", item)
        elif key in ("profile", "preset"):
            flat[key] = _check(key, value)
        else:
            raise ValueError(f"Unknown configuration field {key!r}")
    return flat


def _nest(flat: Mapping[str, Any]) -> dict:
    data: dict = {}
    for key, value in flat.items():
        group, _, field = key.partition(".")
        if field:
            data.setdefault(group, {})[field] = value
        else:
            data[group] = value
    return data


def validate_config(data: Any, *, scope: str | None = None) -> dict:
    """Validate a document and return a normalized copy without expanding inherited values."""
    if (not isinstance(data, dict) or data.get("format") != FORMAT
            or type(data.get("version")) is not int or data["version"] != VERSION):
        raise ValueError("Expected a version 1 praxic-config document")
    actual = _scope(data.get("scope"))
    if scope is not None and actual != _scope(scope):
        raise ValueError(f"Cannot use a {actual} configuration as a {scope} configuration")
    if actual == "project" and "machine" in data:
        raise ValueError("Machine settings cannot be stored in a project file")
    return {**new_config(actual), **_nest(_entries(data))}


def with_setting(data: dict, key: str, value: Any) -> dict:
    """Return a document with one field changed. None removes the override."""
    if key not in FIELDS:
        raise ValueError(f"Unknown setting {key!r}")
    flat = _entries(validate_config(data))
    if key.startswith("machine.") and data["scope"] != "machine":
        raise ValueError(f"{key} belongs in the machine configuration")
    if value is None:
        flat.pop(key, None)
    else:
        flat[key] = _check(key, value)
    return {**new_config(data["scope"]), **_nest(flat)}


def read_config(path: str | Path, *, scope: str | None = None) -> tuple[dict, str]:
    """Read one regular file and return its exact SHA-256 for optimistic updates."""
    source = Path(path)
    fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Expected a regular configuration file at {source}")
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError(f"Configuration exceeds one MiB at {source}")
    try:
        return validate_config(load_json(raw), scope=scope), hashlib.sha256(raw).hexdigest()
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{source}: {exc}") from exc


def save_config(path: str | Path, data: dict, *, expected_sha256: str | None = None) -> str:
    """Create a file or update a known revision. Refuse stale edits and unrelated files."""
    import fcntl

    path = Path(path)
    normalized = validate_config(data)
    raw = (json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if len(raw) > 1024 * 1024:
        raise ValueError("Configuration exceeds one MiB")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if expected_sha256 is not None:
            _, current = read_config(path, scope=data["scope"])
            if current != expected_sha256:
                raise ValueError(f"Configuration changed since it was opened. Reload {path} before saving")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".praxic-", delete=False) as tmp:
            temporary = Path(tmp.name)
            try:
                tmp.write(raw)
                tmp.flush()
                os.fsync(tmp.fileno())
                if expected_sha256 is None:
                    os.link(temporary, path)
                else:
                    os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        os.fsync(directory)
    finally:
        os.close(directory)
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Settings:
    """A read-only interface to defaults, overrides and their source labels."""

    values: dict[str, Any]
    sources: dict[str, str]
    limits: dict[str, dict[str, Any]]
    machine: dict
    project: dict

    def get(self, key: str, fallback: Any = None) -> Any:
        value = self.values[key]
        return fallback if value is None else value

    def fingerprint(self) -> str:
        """Hash effective values for confirming a plan without recording machine paths."""
        # Queue confirmations bind this runtime path separately. It has no bearing
        # on scientific requests, resume, or other kinds of launch.
        values = {k: v for k, v in self.values.items() if k != "machine.resource_pool"}
        raw = json.dumps(values, sort_keys=True, allow_nan=False, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    def describe(self) -> dict:
        return {"format": "praxic-effective-config", "version": VERSION,
                "settings": _nest(self.values), "sources": self.sources, "limits": self.limits}

    def portable(self) -> dict:
        """Combine portable choices without environment variables or machine ceilings."""
        flat = {**_entries(self.machine), **_entries(self.project)}
        portable = {k: v for k, v in flat.items() if not k.startswith("machine.")}
        return validate_config({**new_config(profile="quick"), **_nest(portable)})

    def cores(self, explicit: int | None = None, *, fallback: int = 1, replay: bool = False) -> int:
        maximum = self.get("machine.max_cores")
        if explicit is not None:
            _check("execution.cores", explicit)
            if maximum and explicit > maximum:
                raise ValueError(f"--cores {explicit} exceeds machine.max_cores ({maximum})")
            return explicit
        value = self.get("replay.cores" if replay else "execution.cores", fallback)
        return min(value, maximum) if maximum else value

    def queue_limits(self) -> dict:
        return {"cores": self.get("machine.max_cores"), "memory_mb": self.get("machine.memory_mb"),
                "gpu_ids": self.get("machine.gpu_ids")}

    def experiment_options(self) -> dict:
        """Portable run_experiment defaults. Per-stage arguments retain precedence."""
        keys = ("lazy", "repeats", "warmup", "continue_on_error", "max_branches")
        options = {k: self.get(f"execution.{k}") for k in keys}
        options["cache_mode"] = self.get("cache.mode")
        return {k: v for k, v in options.items() if v is not None}

    def experiment_record(self, options: Mapping[str, Any], *, cores: int, bundle: str,
                          verify_hashes: bool) -> dict:
        """Store only the effective experiment defaults, never local paths or account data."""
        execution = {
            "cores": cores, "lazy": options.get("lazy", False), "repeats": options.get("repeats", 1),
            "warmup": options.get("warmup", 0), "continue_on_error": options.get("continue_on_error", False),
        }
        if options.get("max_branches") is not None:
            execution["max_branches"] = options["max_branches"]
        cache = {"bundle": bundle, "verify_hashes": verify_hashes}
        if options.get("cache_mode") is not None:
            from .cache import normalize_cache_mode

            cache["mode"] = normalize_cache_mode(options["cache_mode"]).value
        return {**new_config(profile=self.get("profile")), "preset": self.get("preset"),
                "execution": execution, "cache": cache}

    def cache_path(self, root: str | Path | None = None) -> Path | None:
        if root is not None:
            return Path(root)
        value = self.get("machine.cache_dir")
        return Path(value).expanduser() if value is not None else None

    def open_cache(self, root: str | Path | None = None, *, existing: bool = False,
                   lock_mode: str | None = None):
        from .cache import Cache

        path = self.cache_path(root)
        mode = lock_mode if lock_mode is not None else self.get("machine.lock_mode")
        size = self.get("machine.cache_max_gb")
        verify = self.get("cache.verify_hashes")
        if existing:
            cache = Cache.open_existing(path, lock_mode=mode)
            cache.verify_hashes = verify
            if size is not None:
                cache.max_bytes = int(size * 1024**3)
            return cache
        return Cache(path, lock_mode=mode, verify_hashes=verify,
                     max_bytes=int(size * 1024**3) if size is not None else None)

    def resident_session(self, *, devices: tuple[str, ...] = ("cpu",), default_device: str | None = None,
                         device_of=None):
        """Allocate no buffers. Limit each declared device, using logical IDs visible in this process."""
        from .resident import ResidentSession

        if not devices or isinstance(devices, str):
            raise ValueError("Provide a nonempty sequence of device labels")
        budgets = {}
        for device in devices:
            if not isinstance(device, str):
                raise ValueError("Expected a device label")
            field = "resident.cpu_mb" if device.lower() == "cpu" else "resident.gpu_mb"
            mb = self.get(field)
            budgets[device] = mb * 1024**2 if mb is not None else None
        return ResidentSession(budgets, default_device=default_device or devices[0],
                               max_cached=self.get("resident.max_cached"), device_of=device_of)


def resolve_config(*, project: dict | None = None, machine: dict | None = None,
                   env: Mapping[str, str] | None = None) -> Settings:
    """Resolve validated documents without opening either file or changing the environment."""
    env = os.environ if env is None else env
    project = new_config() if project is None else validate_config(project, scope="project")
    machine = new_config("machine") if machine is None else validate_config(machine, scope="machine")
    overrides = {}
    for variable, key in _ENV.items():
        text = env.get(variable)
        if not text:
            continue
        try:
            if key == "machine.cache_dir":
                overrides[key] = str(Path(text).expanduser().absolute())
            elif key == "machine.cache_max_gb":
                overrides[key] = _check(key, float(text))
            else:
                overrides[key] = parse_setting(key, text)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid {variable}: {exc}") from exc
    profile = overrides.get("profile", project.get("profile", machine.get("profile", "quick")))
    values = {k: spec.default for k, spec in FIELDS.items()}
    sources = dict.fromkeys(values, "default")
    for source, layer in ((f"profile:{profile}", PROFILES[profile][2]), ("machine", _entries(machine)),
                          ("project", _entries(project)), ("environment", overrides)):
        values.update(layer)
        sources.update(dict.fromkeys(layer, source))
    limits = {}
    if (env.get("SLURM_JOB_ID") and sources["machine.lock_mode"] == "machine"
            and values["machine.lock_mode"] != "lockfile"):
        # A workstation preference must not act as an explicit lock override
        # on a multi-node filesystem.
        limits["machine.lock_mode"] = {"requested": values["machine.lock_mode"], "source": "machine",
                                       "limit": "Slurm"}
        values["machine.lock_mode"] = "lockfile"
        sources["machine.lock_mode"] = "Slurm"
    for key, cap in _CAPS.items():
        requested, maximum = values[key], values[cap]
        if maximum is not None and (requested is None and key.startswith("resident.")
                                    or requested is not None and requested > maximum):
            limits[key] = {"requested": requested, "source": sources[key], "limit": cap}
            values[key] = maximum
            sources[key] = cap
    return Settings(values, sources, limits, machine, project)


def _directory_env(directory: str | Path, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Resolve relative overrides for a command started in this directory."""
    values = dict(os.environ if env is None else env)
    root = Path(directory).absolute()
    for key in ("PRAXIC_CONFIG", "PRAXIC_MACHINE_CONFIG", "PRAXIC_CACHE_DIR", "XDG_CONFIG_HOME"):
        if values.get(key):
            values[key] = str(root / Path(values[key]).expanduser())
    return values


def load_config(*, project: str | Path | None = None, machine: str | Path | None = None,
                env: Mapping[str, str] | None = None, directory: str | Path | None = None) -> Settings:
    """Load optional defaults from this directory and the user's configuration directory.

    Explicit paths must exist. PRAXIC_NO_CONFIG=1 disables automatic file reads.
    Supply a directory to preview another project's defaults without changing cwd.
    """
    env = os.environ if env is None else env
    if directory is not None:
        env = _directory_env(directory, env)
        if project is not None:
            project = Path(directory) / project
        if machine is not None:
            machine = Path(directory) / machine
    documents = {}
    for scope, supplied, variable in (("project", project, "PRAXIC_CONFIG"),
                                      ("machine", machine, "PRAXIC_MACHINE_CONFIG")):
        if supplied is None and env.get("PRAXIC_NO_CONFIG") == "1":
            continue
        if directory is not None and scope == "project" and supplied is None and not env.get(variable):
            source = Path(directory) / "praxic.json"
        else:
            source = config_path(scope, env=env) if supplied is None else Path(supplied)
        try:
            documents[scope], _ = read_config(source, scope=scope)
        except FileNotFoundError:
            if supplied is not None or env.get(variable):
                raise
    return resolve_config(**documents, env=env)

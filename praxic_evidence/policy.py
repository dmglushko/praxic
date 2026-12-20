"""Scientific policy independent of which workflow manager schedules the commands."""

from __future__ import annotations

import hashlib
import os
import platform
import tempfile
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import capture
from .instruments import slurm
from .records import nonempty, require
from .store import canonical, digest, parse

_DEFAULT_RECORD = ("cpu_model", "affinity", "architecture", "libraries")
_SECTIONS = {"placement", "record", "reuse", "comparison"}


def fingerprint(path: str | Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _names(names):
    require(
        isinstance(names, list)
        and all(nonempty(n) for n in names)
        and len(set(names)) == len(names),
        "Expected distinct field names",
    )
    return names


def _get(row, path):
    while True:
        if not isinstance(row, dict):
            return None
        # A soname such as libblas.so.3 is one key in the library inventory.
        if path in row:
            return row[path]
        name, sep, path = path.partition(".")
        if not sep:
            return None
        row = row.get(name)


def _known(value):
    if isinstance(value, dict):
        return bool(value) and all(_known(v) for v in value.values())
    if isinstance(value, list):
        return bool(value) and all(_known(v) for v in value)
    return value is not None and value != ""


def matches(observed, expected):
    """Check selected fields against a producer recorded under another policy."""
    return all(canonical(_get(observed, path)) == canonical(v) for path, v in expected.items())


def _cpus(cpus):
    require(
        isinstance(cpus, list)
        and cpus
        and all(type(c) is int and c >= 0 for c in cpus)
        and len(set(cpus)) == len(cpus),
        "Expected distinct nonnegative CPU IDs",
    )
    return set(cpus)


def _cpu_model():
    """Never infer a homogeneous allocation from the first CPU on the host."""
    try:
        sections = Path("/proc/cpuinfo").read_text().split("\n\n")
        models = {}
        for section in sections:
            info = {
                k.strip(): v.strip()
                for k, _, v in (line.partition(":") for line in section.splitlines())
            }
            if info.get("processor", "").isdigit():
                models[int(info["processor"])] = info.get("model name")
        allocated = {models.get(cpu) for cpu in os.sched_getaffinity(0)}
        return allocated.pop() if len(allocated) == 1 else None
    except OSError:
        return None


def _observe(names, probes):
    """Observe the allocated process immediately before the cache decision."""
    facts = {}
    if "affinity" in names:
        facts["affinity"] = sorted(os.sched_getaffinity(0))
    if "cpu_model" in names:
        facts["cpu_model"] = _cpu_model()
    if "architecture" in names:
        facts["architecture"] = platform.machine()
    if "cuda" in names:
        from .instruments.cuda import collect

        facts["cuda"] = collect()
    if "hostname" in names:
        facts["hostname"] = platform.node()
    if "libraries" in names and probes.get("libraries"):
        facts["libraries"] = {name: fingerprint(p) for name, p in probes["libraries"].items()}
    if "hwloc" in names:
        from .instruments.hwloc import collect

        facts["hwloc"] = collect()
        require(
            facts["hwloc"]["affinity"] == sorted(os.sched_getaffinity(0)),
            "hwloc and kernel disagree on the CPU binding",
        )
    if "spack" in names and "spack" in probes:
        from .instruments.spack import collect

        lock, executable = probes["spack"]
        facts["spack"] = collect(Path(lock), Path(executable))
        require(facts["spack"]["applicable"] is True, "Spack identity does not apply")
    return facts


@dataclass(frozen=True)
class Policy:
    """Versioned, JSON-compatible policy. Unspecified stages always execute fresh."""

    placement: dict = field(default_factory=dict)
    record: list[str] = field(default_factory=lambda: list(_DEFAULT_RECORD))
    reuse: dict = field(default_factory=dict)
    comparison: dict = field(default_factory=dict)
    version: int = 1

    def __post_init__(self):
        self._validated_bytes()

    def _validated_bytes(self) -> bytes:
        """Check again on export because frozen dataclass fields still contain lists and dicts."""
        require(type(self.version) is int and self.version == 1, "Unsupported policy version")
        require(
            isinstance(self.placement, dict)
            and self.placement.keys() <= {"cpus", "nodes", "cuda_device", "slurm"},
            "Unknown placement field",
        )
        if "slurm" in self.placement:
            slurm.validate(self.placement["slurm"])
        if "cuda_device" in self.placement:
            capture.worker_environment([self.placement["cuda_device"]])
        mask = _cpus(self.placement["cpus"]) if "cpus" in self.placement else None
        nodes = self.placement.get("nodes", {})
        require(isinstance(nodes, dict), "Expected CPU masks indexed by graph node")
        for name, cpus in nodes.items():
            require(
                nonempty(name) and mask is not None and _cpus(cpus) <= mask,
                "Node CPU binding requires a subset of the graph CPU mask",
            )
        require(
            set(_names(self.record))
            <= {*_DEFAULT_RECORD, "hostname", "hwloc", "spack", "cuda", "slurm"},
            "Unknown observer",
        )
        require(isinstance(self.reuse, dict), "Expected a stage to reuse rule mapping")
        for stage, rule in self.reuse.items():
            require(
                nonempty(stage)
                and isinstance(rule, dict)
                and rule.keys() <= {"mode", "match", "upstream", "cache_name", "refresh_reason"}
                and rule.get("mode") in ("content", "fresh", "read_only", "named", "refresh")
                and rule.get("upstream", "identity") in ("identity", "bytes"),
                f"Invalid reuse rule for {stage}",
            )
            mode = rule["mode"]
            if "cache_name" in rule or mode == "named":
                require(
                    mode in ("named", "read_only", "refresh") and nonempty(rule.get("cache_name")),
                    f"Supply a nonempty cache_name for a named, read_only or refresh rule at {stage}",
                )
            if mode == "refresh":
                require(
                    nonempty(rule.get("refresh_reason")), f"Explain the cache refresh at {stage}"
                )
            else:
                require("refresh_reason" not in rule, "refresh_reason requires refresh mode")
            _names(rule.get("match", []))
        c = self.comparison
        require(
            isinstance(c, dict) and c.keys() <= {"match", "vary", "repetitions", "fresh"},
            "Invalid comparison policy",
        )
        match, vary = (_names(c.get(k, [])) for k in ("match", "vary"))
        require(not set(match).intersection(vary), "A field cannot both match and vary")
        require(
            type(c.get("repetitions", 1)) is int
            and c.get("repetitions", 1) > 0
            and type(c.get("fresh", True)) is bool,
            "Invalid repetition or freshness rule",
        )
        return canonical(asdict(self))

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        """Read a strict JSON policy with an explicit version and optional sections."""
        data = parse(Path(path).read_bytes())
        require(isinstance(data, dict), "Expected a policy object")
        require("version" in data, "Missing policy version")
        unknown = data.keys() - _SECTIONS - {"version"}
        require(not unknown, f"Unknown policy fields: {sorted(unknown)}")
        return cls(**data)

    def save(self, path: str | Path) -> None:
        """Atomically replace a file with the complete canonical policy used by digest."""
        data = self._validated_bytes()
        target = Path(path)
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            pending = Path(directory) / "policy.json"
            pending.write_bytes(data)
            pending.replace(target)

    def override(self, **sections) -> Policy:
        """Replace whole sections and validate a copy independent of both inputs."""
        unknown = sections.keys() - _SECTIONS
        require(not unknown, f"Unknown policy sections: {sorted(unknown)}")
        return type(self)(**(asdict(self) | deepcopy(sections)))

    @property
    def digest(self) -> str:
        """SHA-256 hex of the current policy, including the version and defaults."""
        return digest(self._validated_bytes())

    def cpus(self, node=None):
        """Return the requested mask for one graph node, or the graph default."""
        return self.placement.get("nodes", {}).get(node, self.placement.get("cpus"))

    def observe(self, probes=None, *, node=None):
        """Apply placement in a dedicated worker. Never expand its inherited allocation."""
        if "cpus" in self.placement:
            cpus = set(self.cpus(node))
            require(cpus <= os.sched_getaffinity(0), "Placement is outside the allocation")
            os.sched_setaffinity(0, cpus)
            require(os.sched_getaffinity(0) == cpus, "Worker did not receive requested binding")
        facts = _observe(self.record, probes or {})
        if "slurm" in self.record or "slurm" in self.placement:
            allocation = slurm.collect()
            if "slurm" in self.placement:
                slurm.check(allocation, self.placement["slurm"])
            if "slurm" in self.record and allocation:
                facts["slurm"] = allocation
        if "cuda_device" in self.placement and "cuda" not in self.record:
            from .instruments.cuda import select

            select(self.placement["cuda_device"])
        self.cuda_devices(facts)
        return facts

    def cuda_devices(self, observed):
        """Recover the command's visibility from the policy and the worker's observation."""
        selected = self.placement.get("cuda_device")
        visible = None
        if "cuda" in self.record:
            info = observed.get("cuda")
            require(
                isinstance(info, dict) and isinstance(info.get("visible_uuids"), list),
                "Missing worker CUDA inventory",
                "cuda_placement",
            )
            visible = info["visible_uuids"]
            capture.worker_environment(visible)
            require(
                isinstance(info.get("devices"), list)
                and all(isinstance(d, dict) for d in info["devices"])
                and [d.get("uuid") for d in info["devices"]] == visible,
                "Inconsistent worker CUDA inventory",
                "cuda_placement",
            )
            require(
                selected is None or selected in visible,
                "CUDA placement is outside the allocation",
                "cuda_placement",
            )
        return [selected] if selected is not None else visible

    def decision(self, stage, observed, *, record_miss=False):
        """Resolve identity, optionally preserving a read-only miss for a workflow receipt."""
        rule = self.reuse.get(stage, self.reuse.get("*", {"mode": "fresh"}))
        mode = {
            "content": "use",
            "named": "use",
            "read_only": "read_only",
            "refresh": "refresh",
            "fresh": "off",
        }[rule["mode"]]
        identity = {k: _get(observed, k) for k in rule.get("match", [])}
        missing = [k for k, v in identity.items() if not _known(v)]
        if missing and mode == "read_only":
            require(record_miss, f"Missing required observations: {missing}")
        elif missing:
            mode = "off"
        return {
            "cache": mode,
            **{k: rule[k] for k in ("cache_name", "refresh_reason") if k in rule},
            "match": identity,
            "missing": missing,
            "upstream": rule.get("upstream", "identity"),
        }

    def compare(self, samples):
        """Check evidence eligibility. Scientific interpretation stays with the caller.

        A sample has a producer execution ID, a fresh flag and a facts mapping.
        Repetitions count distinct executions per combination of varying factors.
        """
        c = self.comparison
        match, vary = c.get("match", []), c.get("vary", [])
        reasons, seen, first = [], set(), {}
        groups = defaultdict(int)
        varied = defaultdict(set)
        for i, sample in enumerate(samples):
            execution = sample.get("execution")
            if not nonempty(execution) or execution in seen:
                reasons.append(f"sample {i} has no unique producer")
                continue
            seen.add(execution)
            if c.get("fresh", True) and sample.get("fresh") is not True:
                reasons.append(f"sample {i} is not a fresh execution")
            row = sample.get("facts", {})
            values = {k: _get(row, k) for k in (*match, *vary)}
            unknown = [k for k, v in values.items() if not _known(v)]
            if unknown:
                reasons.append(f"sample {i} lacks {', '.join(unknown)}")
                continue
            for key in match:
                value = canonical(values[key])
                if first.setdefault(key, value) != value:
                    reasons.append(f"sample {i} differs on {key}")
            for key in vary:
                varied[key].add(canonical(values[key]))
            groups[canonical([values[k] for k in vary])] += 1
        for key in vary:
            if len(varied[key]) < 2:
                reasons.append(f"{key} did not vary")
        if not groups or min(groups.values()) < c.get("repetitions", 1):
            reasons.append("insufficient independent repetitions")
        return {
            "eligible": not reasons,
            "reasons": reasons,
            "executions": len(seen),
            "groups": {key.decode(): n for key, n in groups.items()},
        }

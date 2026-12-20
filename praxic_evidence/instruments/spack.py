"""Bind a Spack external lock to a trusted ELF executable and its startup libraries.

Spack runs only when preparing the lock. The worker uses Python's standard library
and the system glibc loader. A check cannot establish what a later solve loads.
"""

import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from ..store import Error, canonical, digest, parse

_SCHEMA = "praxic-spack-externals/v1"
_LOADER = Path("/usr/bin/ld.so")


def _require(condition, message):
    if not condition:
        raise Error("spack_evidence", message)


def _read(path):
    try:
        _require(path.is_file(), f"Expected a Spack evidence file at {path}")
        return parse(path.read_bytes())
    except OSError as exc:
        raise Error("spack_evidence", f"Cannot read {path}: {exc}") from exc


def _sha256(path):
    _require(path.is_file(), f"Expected a regular file at {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _libraries(executable):
    # Match the worker's default loader environment. Never follow a command from a lock.
    for key, value in os.environ.items():
        if value and (key.startswith("LD_") or key == "GLIBC_TUNABLES"):
            raise Error("spack_evidence", f"Unsupported loader override: {key}")
    result = subprocess.run(
        [_LOADER, "--list", executable],
        check=False,
        capture_output=True,
        env={"LC_ALL": "C"},
        text=True,
        timeout=15,
    )
    _require(
        result.returncode == 0 and not result.stderr,
        f"Cannot resolve {executable} with glibc: {result.stderr.strip()}",
    )
    libraries = {}
    interpreter = False
    lines = result.stdout.splitlines()
    # Some glibc traces list the program address first. observe() hashes the executable.
    if lines and re.fullmatch(r"\t \(0x[0-9a-f]+\)", lines[0]):
        lines = lines[1:]
    for index, line in enumerate(lines):
        # The kernel's virtual mapping has no file to hash.
        if index == 0 and re.fullmatch(r"\s*linux-(?:vdso|gate)\.so\.\d+ \(0x[0-9a-f]+\)", line):
            continue
        match = re.fullmatch(r"\s*(\S+) => (/.+) \(0x[0-9a-f]+\)", line)
        _require(match, f"Unrecognized glibc library resolution: {line!r}")
        name, filename = match.groups()
        _require(name not in libraries, f"Ambiguous library resolution for {name}")
        path = Path(filename).resolve(strict=True)
        if path.samefile(_LOADER):
            _require(Path(name).is_absolute() and path.samefile(name), "Different ELF interpreter")
            interpreter = True
        libraries[name] = {"path": str(path), "sha256": _sha256(path)}
    _require(interpreter and len(libraries) > 1, "Missing interpreter or shared libraries")
    return libraries


def observe(executable: Path, *, expected_digest: str | None = None) -> dict:
    """Hash the binary and the files glibc would resolve, without invoking solver main."""
    try:
        target = executable.resolve(strict=True)
        binary = _sha256(target)
        if expected_digest is not None:
            _require(binary == expected_digest, f"Executable digest mismatch for {target}")
        return {"executable_digest": binary, "libraries": _libraries(target)}
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Error("spack_evidence", f"Cannot inspect {executable}: {exc}") from exc


def _packages(lock, libraries):
    """Require one explicit, disjoint library mapping per external root."""
    _require(isinstance(lock, dict), "Expected a Spack lock object")
    _require(
        lock.get("_meta")
        == {"file-type": "spack-lockfile", "lockfile-version": 6, "specfile-version": 5},
        "Expected a Spack v6 lock with v5 specs",
    )
    spack, roots, nodes = (lock.get(key) for key in ("spack", "roots", "concrete_specs"))
    _require(
        isinstance(spack, dict)
        and isinstance(spack.get("version"), str)
        and spack["version"].strip(),
        "Missing Spack version",
    )
    _require(
        isinstance(roots, list) and roots and isinstance(nodes, dict),
        "Missing Spack roots or concrete specs",
    )
    packages, claimed, hashes = [], set(), set()
    for root in roots:
        _require(isinstance(root, dict), "Malformed Spack root")
        key, spec = root.get("hash"), root.get("spec")
        _require(
            isinstance(key, str) and re.fullmatch("[a-z2-7]{32}", key) and key not in hashes,
            "Missing, invalid or duplicate Spack root hash",
        )
        hashes.add(key)
        node = nodes.get(key)
        _require(isinstance(node, dict) and node.get("hash") == key, f"Missing spec {key}")
        _require(
            isinstance(node.get("arch"), dict)
            and all(node["arch"].get(k) for k in ("platform", "platform_os", "target"))
            and isinstance(node.get("parameters"), dict)
            and isinstance(node.get("package_hash"), str)
            and node["package_hash"]
            and not node.get("dependencies")
            and node.get("concrete", True) is True,
            f"Expected a concrete external leaf at {key}",
        )
        name, version, external = (node.get(k) for k in ("name", "version", "external"))
        _require(
            all(isinstance(s, str) and s.strip() for s in (name, version, spec))
            and re.match(re.escape(f"{name}@={version}") + r"(?=$|[+~\s])", spec)
            and isinstance(external, dict),
            f"Expected a pinned external spec at {key}",
        )
        prefix, attrs = external.get("path"), external.get("extra_attributes")
        _require(isinstance(prefix, str) and Path(prefix).is_absolute(), f"Bad prefix for {spec}")
        _require(
            isinstance(attrs, dict) and isinstance(attrs.get("praxic_sonames"), str),
            f"Missing external library binding for {spec}",
        )
        names = attrs["praxic_sonames"].split()
        _require(names, f"Empty external library binding for {spec}")
        for soname in names:
            _require(soname in libraries, f"{spec} requires missing library {soname}")
            _require(soname not in claimed, f"Multiple bindings for {soname}")
            _require(
                Path(libraries[soname]["path"]).is_relative_to(prefix),
                f"{soname} outside declared prefix {prefix}",
            )
            claimed.add(soname)
        packages.append(
            {
                "name": name,
                "version": version,
                "spec": spec,
                "dag_hash": key,
                "arch": node["arch"],
                "parameters": node["parameters"],
                "prefix": prefix,
                "libraries": names,
                "attributes": {k: v for k, v in attrs.items() if k != "praxic_sonames"},
            }
        )
    _require(hashes == nodes.keys(), "Expected a lock containing only mapped external roots")
    return packages


def _help_probe(paths, libraries):
    """Recheck the file names from a setup-time LD_DEBUG trace without rerunning main."""
    _require(
        isinstance(paths, list) and all(isinstance(p, str) and p.startswith("/") for p in paths),
        "Expected absolute library names from the --help trace",
    )
    startup = {item["path"] for item in libraries.values()}
    extra, seen = {}, set()
    try:
        for name in sorted(set(paths)):
            path = Path(name).resolve(strict=True)
            seen.add(str(path))
            if str(path) not in startup:
                _require(path.is_relative_to("/usr/lib"), f"Unexpected plugin location: {name}")
                extra[name] = {"path": str(path), "sha256": _sha256(path)}
    except OSError as exc:
        raise Error("spack_evidence", f"Missing library from --help trace: {exc}") from exc
    _require(startup <= seen, "The --help trace does not cover every startup library")
    return {
        "method": "glibc LD_DEBUG=libs",
        "argv": ["--help"],
        "initialized": sorted(set(paths)),
        "additional_libraries": extra,
    }


def make_manifest(lock: Path, executable: Path, *, help_libraries: list[str] | None = None) -> dict:
    """Prepare a portable record from a real spack.lock with praxic_sonames mappings."""
    document = _read(lock)
    observed = observe(executable)
    _packages(document, observed["libraries"])
    # Spack 1.2 hashes the ordered, compact node without its own hash. Check this
    # on the original lock, before canonical storage can reorder its JSON keys.
    for key, node in document["concrete_specs"].items():
        fields = {k: v for k, v in node.items() if k != "hash"}
        raw = json.dumps(fields, separators=(",", ":"), ensure_ascii=True).encode()
        checksum = hashlib.sha1(raw, usedforsecurity=False).digest()
        _require(base64.b32encode(checksum).decode().lower() == key, f"Stale Spack DAG hash {key}")
    probe = None if help_libraries is None else _help_probe(help_libraries, observed["libraries"])
    data = {"schema": _SCHEMA, "spack_lock": document, "observed": observed, "help_probe": probe}
    return {**data, "spec_digest": digest(canonical(data))}


def describe(data: dict) -> dict:
    """Reconstruct the expected observation from a bound manifest without reading live files."""
    _require(
        isinstance(data, dict)
        and data.get("schema") == _SCHEMA
        and data.keys() == {"schema", "spec_digest", "spack_lock", "observed", "help_probe"},
        "Expected a bound manifest",
    )
    data = data.copy()
    key = data.pop("spec_digest")
    _require(key == digest(canonical(data)), "Spack manifest digest mismatch")
    expected, document = data.get("observed"), data.get("spack_lock")
    _require(
        isinstance(expected, dict)
        and expected.keys() == {"executable_digest", "libraries"}
        and isinstance(expected.get("executable_digest"), str)
        and re.fullmatch("[0-9a-f]{64}", expected["executable_digest"])
        and isinstance(expected.get("libraries"), dict)
        and all(
            isinstance(pin, dict)
            and pin.keys() == {"path", "sha256"}
            and isinstance(pin["path"], str)
            and Path(pin["path"]).is_absolute()
            and isinstance(pin["sha256"], str)
            and re.fullmatch("[0-9a-f]{64}", pin["sha256"])
            for pin in expected["libraries"].values()
        ),
        "Missing executable or library evidence",
    )
    pinned = expected["libraries"]
    packages = _packages(document, pinned)
    probe = data["help_probe"]
    if probe is not None:
        _require(
            isinstance(probe, dict) and isinstance(probe.get("additional_libraries"), dict),
            "Invalid --help trace",
        )
    return {
        "schema": _SCHEMA,
        "version": document["spack"]["version"],
        "spec_digest": key,
        "lock_digest": digest(canonical(document)),
        "applicable": True,
        "applicability": {
            "startup_files": len(pinned),
            "additional_probe_files": len(probe["additional_libraries"]) if probe else 0,
        },
        "packages": packages,
        "observed": expected,
        "help_probe": probe,
    }


def collect(lock: Path, executable: Path, *, include_lock=False) -> dict:
    """Recheck a bound manifest on this worker. Raise ValueError on absent or stale evidence."""
    data = _read(lock)
    record = describe(data)
    expected = record["observed"]
    actual = observe(executable, expected_digest=expected["executable_digest"])
    pinned, current = expected["libraries"], actual["libraries"]
    for name in sorted(pinned.keys() | current.keys()):
        _require(
            name in pinned and name in current and pinned[name] == current[name],
            f"Library resolution changed for {name}",
        )
    probe = record["help_probe"]
    if probe is not None:
        _require(
            _help_probe(probe.get("initialized"), current) == probe,
            "Library evidence changed for the --help probe",
        )
    if include_lock:
        record["spack_lock"] = data["spack_lock"]
    return record

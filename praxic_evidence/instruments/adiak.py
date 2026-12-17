"""Opt in to one native process's Adiak snapshot on glibc Linux."""

import os
import re
import stat
from pathlib import Path

from ..store import parse

__all__ = ["AdiakError", "collect", "environment"]

_LIMIT = 4 << 20
_SHA256 = re.compile(r"[a-f0-9]{64}")
_FIELDS = {
    "schema",
    "pid",
    "version",
    "hostname",
    "executable",
    "executable_digest",
    "probe",
    "vdso",
    "library_digests",
}


class AdiakError(ValueError):
    """The probe could not be configured or did not produce usable evidence."""


def environment(output: Path, probe: Path) -> dict[str, str]:
    """Return overrides for the final executable only. Use a fresh private output path."""
    if not output.is_absolute() or not probe.is_absolute():
        raise AdiakError("Adiak requires absolute output and probe paths")
    if re.search(r"[\s:$\0]", str(probe)) or "\0" in str(output):
        raise AdiakError("Invalid path. LD_PRELOAD paths cannot contain whitespace, ':' or '$'")
    if not output.parent.is_dir() or os.path.lexists(output):
        raise AdiakError(f"Adiak output must be a new file in an existing directory: {output}")
    try:
        if not probe.is_file():
            raise AdiakError(f"Missing Adiak probe or not a regular file: {probe}")
        with probe.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                raise AdiakError(f"Expected an ELF Adiak probe: {probe}")
    except OSError as exc:
        raise AdiakError(f"Cannot read Adiak probe: {exc}") from exc
    return {"LD_PRELOAD": str(probe), "PRAXIC_ADIAK_OUTPUT": str(output)}


def _read(output: Path) -> dict:
    def open_observation(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    try:
        with open(output, "rb", opener=open_observation) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise AdiakError(f"Expected a regular Adiak observation file: {output}")
            data = stream.read(_LIMIT + 1)
    except FileNotFoundError as exc:
        raise AdiakError(
            f"No Adiak observation at {output}. Check LD_PRELOAD and normal process exit"
        ) from exc
    except OSError as exc:
        raise AdiakError(f"Cannot read Adiak observation: {exc}") from exc
    if len(data) > _LIMIT:
        raise AdiakError("Adiak observation exceeds 4 MiB")
    try:
        record = parse(data)
    except ValueError as exc:
        raise AdiakError(f"Invalid Adiak observation: {exc}") from exc
    if not isinstance(record, dict):
        raise AdiakError("Expected an Adiak observation object")
    if "error" in record:
        raise AdiakError(f"Adiak probe failed: {record['error']} {record.get('path', '')}".rstrip())
    return record


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value) and not re.search(r"[\0\ud800-\udfff]", value)


def _digest(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def collect(output: Path) -> dict:
    """Validate an exit snapshot. No observed executable or library is opened here."""
    record = _read(output)
    if record.keys() != _FIELDS or record["schema"] != "praxic.adiak.v1":
        raise AdiakError("Unknown or incomplete Adiak observation schema")
    if type(record["pid"]) is not int or record["pid"] <= 0:
        raise AdiakError("Invalid Adiak process ID")
    if not all(_text(record[k]) for k in ("hostname", "executable", "version", "probe")):
        raise AdiakError("Missing or invalid Adiak metadata")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", record["version"]):
        raise AdiakError("Invalid Adiak version")
    if not os.path.isabs(record["executable"]) or not _digest(record["executable_digest"]):
        raise AdiakError("Invalid executable path or SHA-256 digest")
    hashes = record["library_digests"]
    if not isinstance(hashes, dict) or not all(_text(k) and _digest(v) for k, v in hashes.items()):
        raise AdiakError("Invalid Adiak library paths or SHA-256 digests")
    if not os.path.isabs(record["probe"]) or record["probe"] not in hashes:
        raise AdiakError("Adiak probe missing from the observed libraries")
    vdso = record["vdso"]
    if vdso is not None and (not _text(vdso) or "/" in vdso or vdso in hashes):
        raise AdiakError("Invalid kernel vDSO observation")
    return {
        **record,
        "libraries": sorted([*hashes, vdso] if vdso else hashes),
        "digest_algorithm": "sha256",
        "sample_phase": "atexit",
    }

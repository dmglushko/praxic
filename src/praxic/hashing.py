"""BLAKE3 content digests and canonical JSON for stage requests."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

import blake3


def blake3_version() -> str:
    """Return the version of the installed Python BLAKE3 binding."""
    return blake3.__version__


def blake3_bytes(data: bytes | bytearray | memoryview) -> str:
    """Return a lowercase, 64-character BLAKE3 digest."""
    return blake3.blake3(bytes(data)).hexdigest()


def blake3_file(path: str | os.PathLike[str]) -> str:
    """Hash a file in bounded memory, including on shared filesystems."""
    digest = blake3.blake3()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _canonicalize(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Cannot deterministically hash non-finite float: {value!r}")
        return 0.0 if value == 0.0 else value   # normalize -0.0 to 0.0
    if isinstance(value, Path):
        return {"$path": str(value)}
    if isinstance(value, (list, tuple)):
        return [_canonicalize(v) for v in value]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in sorted(value.items(), key=lambda kv: str(kv[0])):
            if not isinstance(k, str):
                raise TypeError(
                    f"Canonical JSON requires string dict keys to avoid key collisions, got {type(k).__name__}: {k!r}"
                )
            result[k] = _canonicalize(v)
        return result
    raise TypeError(f"Value of type {type(value).__name__} is not canonical JSON-serializable: {value!r}")


def normalize_integral_floats(value: Any) -> Any:
    """Recursively replace integral finite floats (`1.0`) with ints (`1`).

    Used only when computing cache keys, so `{"cycles": 1}` and `{"cycles": 1.0}` share an entry;
    the settings passed to the stage binary are left untouched.
    """
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, (list, tuple)):
        return [normalize_integral_floats(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize_integral_floats(v) for k, v in value.items()}
    return value


def canonical_json(value: Any) -> str:
    """Serialize `value` to canonical deterministic JSON."""
    return json.dumps(_canonicalize(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def blake3_json(value: Any) -> str:
    """Return the BLAKE3 hex digest of the canonical JSON representation of `value`."""
    return blake3_bytes(canonical_json(value).encode("utf-8"))

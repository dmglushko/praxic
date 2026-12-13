"""Stable typed digests of `compare()` option labels and values, used to detect replay drift and
to record which decision each branch took.

A value digest covers only plain data of exact built-in types: `None`, `bool`, `int`, `float`,
`str`, `bytes`, and `tuple`/`list`/`dict` (string keys only) built from them. Anything else,
including subclasses, `Path`, artifacts and pending lazy outputs, is opaque: its digest is
`None` and its value is not checked. Values are never pickled, executed, `repr`-ed or
resolved: type checks use `type(value)`, which does not touch a pending object.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import blake3

__all__ = ["duplicate_labels", "labels_digest", "options_digest", "value_digest"]

# Past these, a value is treated as opaque (bounded work per compare() call, no deep recursion).
_MAX_DEPTH = 32
_MAX_NODES = 100_000

_LABELS_DOMAIN = b"praxic.compare.labels.v1\0"
_VALUE_DOMAIN = b"praxic.compare.value.v1\0"
_OPTIONS_DOMAIN = b"praxic.compare.options.v1\0"


class _Opaque(Exception):
    """The value holds something without a stable typed encoding."""


def _chunk(update: Callable[[bytes], Any], tag: bytes, data: bytes) -> None:
    update(tag + str(len(data)).encode("ascii") + b":")
    update(data)


def _feed(update: Callable[[bytes], Any], value: Any, depth: int, budget: list[int]) -> None:
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_DEPTH:
        raise _Opaque
    kind = type(value)  # never isinstance(): a pending lazy output must not be touched
    if value is None:
        update(b"N")
    elif kind is bool:
        update(b"T" if value else b"F")
    elif kind is int:
        _chunk(update, b"i", format(value, "x").encode("ascii"))
    elif kind is float:
        _chunk(update, b"f", value.hex().encode("ascii"))
    elif kind is str:
        _chunk(update, b"s", value.encode("utf-8", "surrogatepass"))
    elif kind is bytes:
        _chunk(update, b"b", value)
    elif kind is tuple or kind is list:
        items = tuple(value)
        update((b"t" if kind is tuple else b"l") + str(len(items)).encode("ascii") + b":")
        for item in items:
            _feed(update, item, depth + 1, budget)
    elif kind is dict:
        items = list(value.items())
        if any(type(k) is not str for k, _ in items):
            raise _Opaque
        items.sort(key=lambda kv: kv[0])
        update(b"d" + str(len(items)).encode("ascii") + b":")
        for k, v in items:
            _chunk(update, b"k", k.encode("utf-8", "surrogatepass"))
            _feed(update, v, depth + 1, budget)
    else:
        raise _Opaque


def value_digest(value: Any) -> str | None:
    """64-hex BLAKE3 digest of a plain-data option value, or None when it is opaque."""
    hasher = blake3.blake3(_VALUE_DOMAIN)
    try:
        _feed(hasher.update, value, 0, [_MAX_NODES])
    except (_Opaque, RecursionError):
        return None
    return hasher.hexdigest()


def labels_digest(labels: Sequence[str]) -> str:
    """64-hex BLAKE3 digest of the ordered option labels."""
    hasher = blake3.blake3(_LABELS_DOMAIN)
    hasher.update(str(len(labels)).encode("ascii") + b":")
    for label in labels:
        _chunk(hasher.update, b"s", str(label).encode("utf-8", "surrogatepass"))
    return hasher.hexdigest()


def options_digest(digests: Sequence[str | None]) -> str:
    """Digest of every option's value digest in order; an opaque option counts as `-`, so a
    change among the representable values is caught while opaque ones stay unchecked."""
    hasher = blake3.blake3(_OPTIONS_DOMAIN)
    hasher.update(str(len(digests)).encode("ascii") + b":")
    for d in digests:
        hasher.update((d if d is not None else "-").encode("ascii") + b";")
    return hasher.hexdigest()


def duplicate_labels(labels: Sequence[str]) -> list[str]:
    """Labels that occur more than once, in first-seen order."""
    seen: set[str] = set()
    dups: list[str] = []
    for label in labels:
        if label in seen and label not in dups:
            dups.append(label)
        seen.add(label)
    return dups

"""Read exact decimals from JSON documents and convert them to scaled integers."""

import re
from decimal import Decimal, InvalidOperation

from . import json_codec
from .store import Error, _no_duplicates, _reject_constant


def _at(document, pointer: str):
    if not isinstance(pointer, str) or (pointer and not pointer.startswith("/")):
        raise Error("invalid_pointer", "JSON Pointer must be empty or begin with '/'")
    if re.search(r"~(?![01])", pointer):
        raise Error("invalid_pointer", f"Invalid JSON Pointer escape in {pointer!r}")

    node = document
    for raw in pointer.split("/")[1:]:
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif (
            isinstance(node, list)
            and re.fullmatch(r"0|[1-9][0-9]*", token)
            and len(token) <= len(str(len(node)))
            and int(token) < len(node)
        ):
            node = node[int(token)]
        else:
            raise Error("invalid_pointer", f"Cannot resolve {token!r} in {pointer!r}")
    return node


DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


def check_conversion(scale: int, rounding: str) -> None:
    if type(scale) is not int or not 1 <= scale <= 10**1024:
        raise Error("invalid_measurement", "Use a positive integer scale up to 10^1024")
    if rounding not in ("exact", "floor", "ceil"):
        raise Error("invalid_measurement", "Choose exact, floor or ceil rounding")


def convert(value: Decimal, scale: int, rounding: str) -> int:
    """Multiply an exact decimal by an integer scale, refusing silent rounding."""
    check_conversion(scale, rounding)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise Error("invalid_measurement", "Expected a finite decimal")
    parts = value.as_tuple()
    if len(parts.digits) > 1024 or abs(parts.exponent) > 2048:
        raise Error("invalid_measurement", "Decimal exceeds the supported magnitude or precision")
    n, d = value.as_integer_ratio()
    quotient, remainder = divmod(n * scale, d)
    if remainder and rounding == "exact":
        raise Error("inexact_measurement", "Increase scale or explicitly choose floor or ceil")
    return quotient + int(rounding == "ceil" and remainder != 0)


def decimal_text(text: str) -> Decimal:
    """Parse plain decimal or exponent notation exactly. No spaces, signs or constants."""
    if not isinstance(text, str) or not DECIMAL.fullmatch(text):
        raise Error("invalid_measurement", f"Expected a decimal number, found {text!r}")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise Error("invalid_measurement", "Decimal exponent out of range") from exc
    if not value.is_finite():
        raise Error("invalid_measurement", "Decimal exponent out of range")
    return value


def numeric_document(data: bytes):
    """Preserve decimal tokens when parsing a measurement source."""
    try:
        return json_codec.loads(
            data.decode("utf-8"),
            parse_int=Decimal,
            parse_float=Decimal,
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
        )
    except Error:
        raise
    except (ValueError, InvalidOperation, RecursionError) as exc:
        raise Error("invalid_measurement", f"Cannot decode numeric JSON: {exc}") from exc


def scaled_value(doc, pointer: str, scale: int, rounding: str) -> int:
    check_conversion(scale, rounding)
    try:
        value = _at(doc, pointer)
        if isinstance(value, str) and DECIMAL.fullmatch(value):
            value = Decimal(value)
    except Error:
        raise
    except (ValueError, InvalidOperation, RecursionError) as exc:
        raise Error("invalid_measurement", f"Cannot decode numeric JSON: {exc}") from exc
    if not isinstance(value, Decimal) or not value.is_finite():
        raise Error("invalid_measurement", f"Expected a decimal at JSON Pointer {pointer!r}")
    return convert(value, scale, rounding)


def scaled(data: bytes, pointer: str, scale: int, rounding: str) -> int:
    """Read an exact decimal from a JSON file without changing the project's integer format."""
    return scaled_value(numeric_document(data), pointer, scale, rounding)

"""Record integer measurements and recheck their cited evidence on every read."""

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from .capture import read_artifact
from .store import Error, Store, _no_duplicates, _reject_constant, parse

_EXTRACTOR = "json-pointer/v1"
_FIELDS = {"subject", "case", "unit", "date", "artifact", "extractor", "pointer", "value"}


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


def _select(document, pointer: str) -> int:
    node = _at(document, pointer)
    if type(node) is not int:
        raise Error("invalid_measurement", f"Expected an integer at JSON Pointer {pointer!r}")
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
    return Decimal(text)


def numeric_document(data: bytes):
    """Preserve decimal tokens when parsing a measurement source."""
    try:
        return json.loads(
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


def _checked_value(store: Store, fields: dict) -> int:
    for key in ("subject", "case", "unit"):
        if not isinstance(fields[key], str) or not fields[key].strip():
            raise Error("invalid_measurement", f"{key} must be a nonempty string")
    try:
        if date.fromisoformat(fields["date"]).isoformat() != fields["date"]:
            raise ValueError
    except (TypeError, ValueError):
        raise Error("invalid_measurement", "Expected a calendar date in YYYY-MM-DD form") from None

    value, artifact = fields["value"], fields["artifact"]
    pointer, extractor = fields["pointer"], fields["extractor"]
    if value is not None and type(value) is not int:
        raise Error("invalid_measurement", "Measurement value must be an integer")
    if extractor not in (None, _EXTRACTOR):
        raise Error("unknown_extractor", f"Unsupported measurement extractor {extractor!r}")

    data = None
    if artifact is not None:
        source = store.get(artifact)
        if source["kind"] != "artifact":
            raise Error("invalid_measurement", f"{artifact} is not an artifact")
        data = read_artifact(store, source)
    if extractor is None:
        if pointer is not None or value is None:
            raise Error("invalid_measurement", "A declaration requires a value and no pointer")
        return value

    if data is None or pointer is None:
        raise Error("invalid_measurement", f"{_EXTRACTOR} requires an artifact and pointer")
    result = _select(parse(data), pointer)
    if value is not None and value != result:
        raise Error("measurement_mismatch", f"Recorded {value}, found {result} at {pointer!r}")
    return result


def measure(
    store: Store,
    study: str,
    *,
    subject: str,
    case: str,
    unit: str,
    date: str,
    artifact: str | None = None,
    pointer: str | None = None,
    value: int | None = None,
) -> dict:
    """Supply a pointer to extract an integer, or omit it to declare a value."""
    fields = {
        "subject": subject,
        "case": case,
        "unit": unit,
        "date": date,
        "artifact": artifact,
        "extractor": _EXTRACTOR if pointer is not None else None,
        "pointer": pointer,
        "value": value,
    }
    fields["value"] = _checked_value(store, fields)
    parents = [] if artifact is None else [artifact]
    return store.add("measurement", study, fields, parents=parents)


def read_measurement(store: Store, record: dict) -> int:
    """Verify a stored measurement, including any artifact cited by a declaration."""
    if (
        not isinstance(record, dict)
        or record.get("kind") != "measurement"
        or not _FIELDS <= record.keys()
        or record["value"] is None
    ):
        raise Error("invalid_measurement", "Expected a complete measurement record")
    artifact = record["artifact"]
    if record.get("parents") != ([] if artifact is None else [artifact]):
        raise Error("invalid_measurement", "Measurement parents must match its cited artifact")
    return _checked_value(store, record)

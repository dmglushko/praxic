"""Select individually addressable readings from one file or workflow manifest.

A selection publishes each reading as an ordinary ``result`` record in the same
transaction as its group. Display names exist only in the group. Renaming a field
selects the same result records again. Every load and every review rereads
the stored bytes and recomputes each member.

Three readers are supported:

* ``pointer``: an exact decimal at a JSON Pointer in a file Result. The record
  is identical to :meth:`Science.measure`.
* ``metric``: an integer manifest metric of one case. The record is identical
  to :meth:`Science.result`.
* ``column``: an exact decimal from a keyed CSV file Result, one reading per
  row. Keys are typed, filters and requirements are explicit, and coverage is
  checked against a separately supplied roster or reported as unknown.

See ``docs/selections.md`` for the JSON shapes.
"""

import io
import itertools
import re
import tempfile
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from math import prod

from . import csv_rows, json_codec, measurements
from .graph import View
from .records import nonempty, require, typed
from .store import METADATA, Error, _no_duplicates, _reject_constant, canonical

__all__ = [
    "CSV",
    "KIND",
    "POINTER",
    "SelectionError",
    "column",
    "decimal",
    "legend",
    "load",
    "metric",
    "preview",
    "recheck",
    "select",
]

KIND = "science_selection"
POINTER = "decimal-json-pointer/v1"
CSV = "keyed-csv/v1"
_FILE = "file_result"
_EXPERIMENT = "experiment"

MAX_MEMBERS = 10_000
MAX_KEYS = 16
MAX_VALUES = 4096
_SHOWN = 5
_DETAILS = 1000

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_INTEGER = re.compile(r"0|-?[1-9][0-9]*")
_ID = re.compile(r"[0-9a-f]{64}")
_DELIMITERS = (",", ";", "\t", "|")
_TYPES = ("string", "integer")
_TABLE = ("delimiter", "keys", "filters", "require", "roster")


class SelectionError(Error):
    """A selection failure with diagnostic samples in ``details``."""

    def __init__(self, code: str, message: str, details=None):
        super().__init__(code, message)
        self.details = details or {}


def _fail(code, message, details=None):
    raise SelectionError(code, message, details)


def _check(condition, message, code="invalid_selection"):
    require(condition, message, code)


# --- Field helpers -------------------------------------------------------------


def decimal(pointer, *, unit, scale=1, rounding="exact", metric=None, case=None):
    """Read an exact decimal at a JSON Pointer in a file Result.

    The integer value is ``decimal * scale``. Rounding is ``exact``, ``floor``
    or ``ceil``. ``metric`` defaults to the pointer. ``case`` defaults to the
    selection's case and then to the file Result ID, as in Science.measure.
    """
    return {
        "read": "pointer",
        "pointer": pointer,
        "unit": unit,
        "scale": scale,
        "rounding": rounding,
        "metric": metric,
        "case": case,
    }


def column(name, *, unit, scale=1, rounding="exact", metric=None):
    """Read an exact decimal from one CSV column, once for every selected row."""
    return {
        "read": "column",
        "column": name,
        "unit": unit,
        "scale": scale,
        "rounding": rounding,
        "metric": metric,
    }


def metric(name, *, case=None):
    """Read an integer workflow manifest metric of one case."""
    return {"read": "metric", "metric": name, "case": case}


# --- Specification -------------------------------------------------------------


def _exact(value, required, optional=(), what="specification"):
    _check(isinstance(value, dict), f"Expected an object for the {what}")
    unknown = sorted(set(value) - set(required) - set(optional))
    missing = sorted(set(required) - set(value))
    _check(not unknown, f"Unknown {what} entries: {', '.join(unknown)}")
    _check(not missing, f"Missing {what} entries: {', '.join(missing)}")


def _scalar(value):
    return value is None or isinstance(value, (str, int, bool))


def _same(a, b):
    """Compare JSON scalars without letting 1 match True or '1' match 1."""
    return type(a) is type(b) and a == b


def _pointer(value):
    _check(
        isinstance(value, str)
        and (not value or value.startswith("/"))
        and not re.search(r"~(?![01])", value),
        f"Invalid JSON Pointer {value!r}",
    )
    return value


def _column_name(value, what="column"):
    _check(isinstance(value, str) and value != "", f"Name the {what}")
    return value


def _json_key(value, kind):
    """Type a JSON roster value. Integers must already be JSON integers."""
    if kind == "integer":
        if type(value) is int:
            return value
    elif isinstance(value, str) and value and value == value.strip():
        return value
    raise ValueError(value)


def _cell_key(text, kind):
    """Type CSV text. Integers have no plus sign, spaces or leading zeros beyond '0'."""
    if kind == "integer":
        if _INTEGER.fullmatch(text):
            return json_codec.parse_integer(text)
    elif text and text == text.strip():
        return text
    raise ValueError(text)


def _values(value, kind, what):
    _check(
        isinstance(value, list) and 0 < len(value) <= MAX_VALUES,
        f"List 1 to {MAX_VALUES} values for {what}",
    )
    seen = set()
    for item in value:
        if kind is None:
            _check(_scalar(item), f"Use JSON scalars for {what}")
        else:
            try:
                _json_key(item, kind)
            except ValueError:
                _fail("invalid_selection", f"{item!r} is not a valid {kind} for {what}")
        mark = canonical(item)
        _check(mark not in seen, f"Repeated value {mark.decode()} for {what}")
        seen.add(mark)
    return list(value)


def _condition(value, types, *, keys_only, text_only, what):
    _exact(value, {"column", "in"}, what=what)
    name = _column_name(value["column"])
    if keys_only:
        _check(name in types, f"{what} may use only key columns, not {name!r}")
    values = _values(value["in"], types.get(name), f"{what} on {name!r}")
    if text_only and name not in types:
        _check(all(isinstance(v, str) for v in values), f"Compare {name!r} with text")
    return {"column": name, "in": values}


def _conditions(value, types, *, keys_only, text_only, what):
    value = [] if value is None else value
    _check(isinstance(value, list), f"Expected a list of {what}s")
    items = [
        _condition(v, types, keys_only=keys_only, text_only=text_only, what=what) for v in value
    ]
    names = [c["column"] for c in items]
    _check(len(names) == len(set(names)), f"Repeated {what} column")
    return items


def _roster_spec(value, types):
    _exact(value, {"file"}, {"delimiter", "pointer", "columns", "filters", "product"}, "roster")
    _check(isinstance(value["file"], str) and _ID.fullmatch(value["file"]), "Name a roster file")
    pointer = value.get("pointer")
    if pointer is not None:
        _pointer(pointer)
    columns = value.get("columns")
    if columns is not None:
        _check(pointer is not None, "Columns name positions in a JSON roster")
        _check(
            isinstance(columns, list)
            and columns
            and all(c is None or (isinstance(c, str) and c) for c in columns),
            "Roster columns are names or null",
        )
        named = [c for c in columns if c is not None]
        _check(len(named) == len(set(named)), "Repeated roster column")
    delimiter = value.get("delimiter", "," if pointer is None else None)
    if pointer is None:
        _check(delimiter in _DELIMITERS, f"Use one of {_DELIMITERS!r} as the roster delimiter")
    else:
        _check(delimiter is None, "A JSON roster has no delimiter")
    filters = _conditions(
        value.get("filters"),
        types,
        keys_only=False,
        text_only=pointer is None,
        what="roster filter",
    )
    product = []
    for item in [] if value.get("product") is None else value["product"]:
        _check(isinstance(item, dict), "Expected product entries")
        name = _column_name(item.get("column"))
        _check(name in types, f"Product column {name!r} is not a key column")
        if "pointer" in item:
            _exact(item, {"column", "pointer"}, what="product")
            _check(pointer is not None, "Only a JSON roster can supply product values")
            product.append({"column": name, "pointer": _pointer(item["pointer"])})
        else:
            _exact(item, {"column", "values"}, what="product")
            values = _values(item["values"], types[name], f"product {name!r}")
            product.append({"column": name, "values": values})
    names = [p["column"] for p in product]
    _check(len(names) == len(set(names)), "Repeated product column")
    _check(not set(names) & {f["column"] for f in filters}, "Filter a product by its values")
    return {
        "file": value["file"],
        "delimiter": delimiter,
        "pointer": pointer,
        "columns": columns,
        "filters": filters,
        "product": product,
    }


def _csv_spec(value):
    _exact(value, {"keys"}, {"delimiter", "filters", "require", "roster", "order", "group"}, "CSV")
    delimiter = value.get("delimiter", ",")
    _check(delimiter in _DELIMITERS, f"Use one of {_DELIMITERS!r} as the delimiter")
    keys = value["keys"]
    _check(isinstance(keys, list) and 0 < len(keys) <= MAX_KEYS, f"List 1 to {MAX_KEYS} keys")
    normalized = []
    for item in keys:
        _exact(item, {"column", "type"}, what="key")
        _check(item["type"] in _TYPES, f"Key types are {', '.join(_TYPES)}")
        normalized.append({"column": _column_name(item["column"]), "type": item["type"]})
    types = {k["column"]: k["type"] for k in normalized}
    _check(len(types) == len(normalized), "Repeated key column")
    filters = _conditions(
        value.get("filters"), types, keys_only=True, text_only=True, what="filter"
    )
    requires = _conditions(
        value.get("require"), types, keys_only=False, text_only=True, what="requirement"
    )
    roster = None if value.get("roster") is None else _roster_spec(value["roster"], types)
    order = []
    for item in [] if value.get("order") is None else value["order"]:
        if isinstance(item, str):
            item = {"column": item, "values": None}
        _exact(item, {"column"}, {"values"}, "order")
        name = _column_name(item["column"])
        _check(name in types, f"Order by key columns, not {name!r}")
        values = item.get("values")
        if values is not None:
            values = _values(values, types[name], f"order {name!r}")
        order.append({"column": name, "values": values})
    _check(len({o["column"] for o in order}) == len(order), "Repeated order column")
    group = [] if value.get("group") is None else value["group"]
    _check(
        isinstance(group, list)
        and len(set(map(str, group))) == len(group)
        and all(isinstance(g, str) and g in types for g in group),
        "Group by distinct key columns",
    )
    return {
        "delimiter": delimiter,
        "keys": normalized,
        "filters": filters,
        "require": requires,
        "roster": roster,
        "order": order,
        "group": list(group),
    }


def _field(name, value):
    _check(isinstance(name, str) and _NAME.fullmatch(name), f"Invalid field name {name!r}")
    _check(isinstance(value, dict) and "read" in value, f"Describe field {name!r} with a helper")
    read = value["read"]
    if read == "metric":
        _exact(value, {"read", "metric"}, {"case"}, f"field {name!r}")
        _check(nonempty(value["metric"]), f"Name the metric of {name!r}")
        case = value.get("case")
        _check(case is None or nonempty(case), f"Empty case for {name!r}")
        return {"name": name, "read": read, "metric": value["metric"], "case": case}
    if read == "pointer":
        _exact(
            value,
            {"read", "pointer", "unit"},
            {"scale", "rounding", "metric", "case"},
            f"field {name!r}",
        )
        extra = {"pointer": _pointer(value["pointer"]), "case": value.get("case")}
        _check(extra["case"] is None or nonempty(extra["case"]), f"Empty case for {name!r}")
    elif read == "column":
        _exact(
            value,
            {"read", "column", "unit"},
            {"scale", "rounding", "metric"},
            f"field {name!r}",
        )
        extra = {"column": _column_name(value["column"])}
    else:
        _fail("invalid_selection", f"Unknown reader {read!r} for {name!r}")
    scale, rounding = value.get("scale", 1), value.get("rounding", "exact")
    try:
        measurements.check_conversion(scale, rounding)
    except Error as exc:
        _fail("invalid_selection", f"{name!r}: {exc}")
    label = value.get("metric")
    _check(label is None or nonempty(label), f"Empty metric for {name!r}")
    _check(nonempty(value["unit"]), f"Supply a unit for {name!r}")
    return {
        "name": name,
        "read": read,
        **extra,
        "unit": value["unit"],
        "scale": scale,
        "rounding": rounding,
        "metric": label,
    }


def _spec(fields, case, csv_spec):
    if isinstance(fields, dict):
        fields = list(fields.items())
    _check(
        isinstance(fields, list) and 0 < len(fields) <= MAX_MEMBERS,
        "Select at least one named field",
    )
    _check(all(isinstance(f, (list, tuple)) and len(f) == 2 for f in fields), "Pair names")
    items = [_field(name, value) for name, value in fields]
    names = [f["name"] for f in items]
    _check(len(names) == len(set(names)), "Repeated field name")
    reads = {f["read"] for f in items}
    _check(len(reads) == 1, "Use one reader for all fields of a selection")
    _check(case is None or nonempty(case), "Empty case")
    if csv_spec is not None:
        _check(reads == {"column"}, "Read CSV fields with column()")
        _check(case is None, "CSV keys identify each case")
        csv_spec = _csv_spec(csv_spec)
        cols = [f["column"] for f in items]
        _check(not set(cols) & {k["column"] for k in csv_spec["keys"]}, "Do not read a key")
    else:
        _check(reads != {"column"}, "Describe the CSV table to read column fields")
    return {"fields": items, "case": case, "csv": csv_spec}


def _respec(spec):
    """Normalize a stored specification and refuse anything that would change it."""
    _exact(spec, {"fields", "case", "csv"}, what="stored specification")
    _check(isinstance(spec["fields"], list), "Stored fields must be a list")
    fields = []
    for item in spec["fields"]:
        _check(isinstance(item, dict) and "name" in item, "Stored field lacks a name")
        fields.append((item["name"], {k: v for k, v in item.items() if k != "name"}))
    normalized = _spec(fields, spec["case"], spec["csv"])
    _check(canonical(normalized) == canonical(spec), "Stored specification is not normalized")
    return normalized


# --- Tables --------------------------------------------------------------------


def label(values):
    """Render an ordered key without ambiguity, for example ["mapped",16,0]."""
    return canonical(list(values)).decode()


def _sample(items):
    return items[:_DETAILS]


def _checked_rows(stream, delimiter, what, columns=None):
    try:
        reader = csv_rows.rows(stream, delimiter, columns)
        header = next(reader, None)
        if header is None:
            _fail("invalid_csv", f"{what} has no header")
        if not header or not all(header):
            _fail("invalid_csv", f"{what} has an empty column name")
        repeated = [name for name, count in Counter(header).items() if count > 1]
        if repeated:
            _fail(
                "invalid_csv",
                f"{what} repeats columns {repeated[:_SHOWN]!r}",
                {"columns": _sample(repeated)},
            )
        yield header
        malformed = []
        count = 0
        for n, record in enumerate(reader, 1):
            if len(record) != len(header):
                count += 1
                if len(malformed) < _DETAILS:
                    malformed.append(n)
            elif not count:
                yield record
        if count:
            _fail(
                "invalid_csv",
                f"{what} rows {malformed[:_SHOWN]} do not have {len(header)} cells",
                {"malformed_rows": malformed, "count": count},
            )
    except Error:
        raise
    except UnicodeDecodeError as exc:
        _fail("invalid_csv", f"{what} is not UTF-8: {exc}")
    except ValueError as exc:
        _fail("invalid_csv", f"{what}: {exc}")


@contextmanager
def _read_csv(view, row, delimiter, what, columns):
    """Check links and digest before parsing, without holding the file in RAM."""
    from .science import _file_bytes

    try:
        with tempfile.TemporaryFile() as staging:
            _file_bytes(view, row, destination=staging)
            staging.seek(0)
            with io.TextIOWrapper(staging, encoding="utf-8-sig", newline="") as stream:
                records = _checked_rows(stream, delimiter, what, columns)
                yield next(records), records
    except OSError as exc:
        raise Error("io_error", f"Cannot stage or read {what}: {exc}") from exc


def _file(view, key):
    from .science import _file_bytes

    row = typed(view, key, _FILE)
    return row, _file_bytes(view, row)


def _parse_json(data, what):
    try:
        return json_codec.loads(
            data.decode("utf-8"),
            parse_float=Decimal,
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
        )
    except Error:
        raise
    except (ValueError, RecursionError, InvalidOperation) as exc:
        _fail("invalid_roster", f"{what} is not strict JSON: {exc}")


def _require_independent(view, source, roster):
    """Refuse a roster that is the table itself: the same occurrence or the same bytes.

    A second capture of the table, a reinterpretation of it or a cache hit of
    its producing step would otherwise certify its own completeness.
    """
    from .science import _occurrence as acquisition

    shared = []
    if roster["id"] == source["id"]:
        shared.append("file")
    if acquisition(view, roster["artifact"])[0] == acquisition(view, source["artifact"])[0]:
        shared.append("occurrence")
    if roster["sha256"] == source["sha256"]:
        shared.append("bytes")
    if shared:
        _fail(
            "roster_not_independent",
            f"The roster {roster['id']} shares its {' and '.join(shared)} with the table "
            f"{source['id']}. Supply an expected inventory recorded separately.",
            {"roster": roster["id"], "source": source["id"], "shared": shared},
        )


def _roster(view, source, spec, types, keys):
    """Read the expected keys in roster order from a separate file Result."""
    roster = typed(view, spec["file"], _FILE)
    _require_independent(view, source, roster)
    require(
        canonical(roster["scope"]) == canonical(source["scope"]),
        "The roster has a different scope",
        "scope_mismatch",
    )
    if spec["pointer"] is None:
        needed = set(keys) | {c["column"] for c in spec["filters"]}
        with _read_csv(view, roster, spec["delimiter"], "Roster", needed) as (header, rows):
            records = (dict(zip(header, row)) for row in rows)
            return roster, _expand_roster(spec, types, keys, records, None)

    _, data = _file(view, spec["file"])
    doc = _parse_json(data, "Roster")
    items = measurements._at(doc, spec["pointer"])
    _check(isinstance(items, list) and items, "The roster pointer must select a list")

    def records():
        for n, item in enumerate(items, 1):
            if isinstance(item, dict):
                _check(spec["columns"] is None, "Roster rows are objects; omit columns")
                yield item
            elif isinstance(item, list):
                _check(spec["columns"] is not None, "Name the roster array positions")
                _check(len(item) == len(spec["columns"]), f"Roster row {n} has a different width")
                yield {c: v for c, v in zip(spec["columns"], item) if c is not None}
            else:
                _fail("invalid_roster", f"Roster row {n} is neither an object nor an array")

    return roster, _expand_roster(spec, types, keys, records(), doc)


def _expand_roster(spec, types, keys, records, doc):
    text = spec["pointer"] is None
    parse = _cell_key if text else _json_key
    dims = []
    for item in spec["product"]:
        name = item["column"]
        values = item.get("values")
        if values is None:
            values = measurements._at(doc, item["pointer"])
            _check(isinstance(values, list), f"Product {name!r} must select a list")
            try:
                values = _values(values, types[name], f"product {name!r}")
            except Error as exc:
                _fail("invalid_roster", str(exc))
        dims.append((name, values))
    product = {name for name, _ in dims}
    own = [k for k in keys if k not in product]
    width = prod(len(values) for _, values in dims)
    invalid, kept = [], []
    bad_count = 0
    for n, record in enumerate(records, 1):
        clash = sorted(product & set(record))
        if clash:
            _fail("invalid_roster", f"Roster row {n} also supplies product columns {clash}")
        absent = [c for c in own + [f["column"] for f in spec["filters"]] if c not in record]
        if absent:
            _fail("invalid_roster", f"Roster row {n} lacks columns {absent}")
        values, bad, keep = {}, False, True
        for name in dict.fromkeys(own + [f["column"] for f in spec["filters"]]):
            raw = record[name]
            if name in types:
                try:
                    values[name] = parse(raw, types[name])
                except (ValueError, TypeError):
                    bad_count += 1
                    if len(invalid) < _DETAILS:
                        invalid.append({"row": n, "column": name, "value": raw})
                    bad = True
            else:
                values[name] = raw
        if bad:
            continue
        for cond in spec["filters"]:
            if not any(_same(values[cond["column"]], v) for v in cond["in"]):
                keep = False
        if keep:
            # A complete roster needs at least one reading per distinct key.
            _check(
                (len(kept) + 1) * width <= MAX_MEMBERS,
                f"Roster exceeds {MAX_MEMBERS} keys after expansion",
                "invalid_roster",
            )
            kept.append({k: values[k] for k in own})
    if invalid:
        _fail(
            "invalid_roster",
            f"Invalid roster keys: {invalid[:_SHOWN]}",
            {"invalid_keys": invalid, "count": bad_count},
        )
    expected, seen, repeated = [], set(), []
    for values in kept:
        for combo in itertools.product(*(v for _, v in dims)):
            full = values | dict(zip((n for n, _ in dims), combo))
            key = tuple(full[k] for k in keys)
            if key in seen:
                repeated.append(key)
            seen.add(key)
            expected.append(key)
    if repeated:
        sample = [label(key) for key in _sample(repeated)]
        _fail(
            "duplicate_roster_key",
            f"The roster repeats {sample[:_SHOWN]}",
            {"duplicates": sample, "count": len(repeated)},
        )
    _check(expected, "The roster selects no keys")
    return expected


def _table(view, source, spec, columns):
    """Retain only the cells needed to compute selected readings."""
    needed = set(columns) | {item["column"] for item in spec["keys"] + spec["require"]}
    with _read_csv(view, source, spec["delimiter"], "CSV", needed) as (header, rows):
        slots, sequence, selected = _scan(spec, columns, header, rows)
    return _coverage(view, source, spec, slots, sequence, selected)


def _scan(spec, columns, header, rows):
    index = {name: i for i, name in enumerate(header)}
    selected = {c: index[c] for c in columns if c in index}
    types = {k["column"]: k["type"] for k in spec["keys"]}
    keys = [k["column"] for k in spec["keys"]]
    needed = keys + [c["column"] for c in spec["require"]]
    absent = [c for c in dict.fromkeys(needed) if c not in index]
    if absent:
        _fail("missing_column", f"The CSV lacks columns {absent}", {"columns": absent})
    # Key and requirement types are fixed by _csv_spec. Membership is constant
    # time even when almost every row is excluded by a long list.
    filters = {c["column"]: set(c["in"]) for c in spec["filters"]}
    requirements = {c["column"]: set(c["in"]) for c in spec["require"]}
    unmatched = {(c, canonical(v)) for c, vs in filters.items() for v in vs}
    invalid, failed, slots, sequence, repeated = [], [], {}, [], {}

    def typed_cells(n, record, names, values):
        ok = True
        for name in names:
            text = record[index[name]]
            try:
                values[name] = _cell_key(text, types[name])
            except ValueError:
                if len(invalid) < _DETAILS:
                    invalid.append({"row": n, "column": name, "text": text})
                ok = False
        return ok

    duplicate_count = 0
    for n, record in enumerate(rows, 1):
        # Type the filter columns of every row, so a malformed key cannot hide
        # a row from the selection. Other keys matter only for selected rows.
        values = {}
        if not typed_cells(n, record, filters, values):
            continue
        if not all(values[c] in allowed for c, allowed in filters.items()):
            continue
        for name in filters:
            unmatched.discard((name, canonical(values[name])))
        if not typed_cells(n, record, [k for k in keys if k not in filters], values):
            continue
        for name, allowed in requirements.items():
            found = values[name] if name in types else record[index[name]]
            if found not in allowed and len(failed) < _DETAILS:
                failed.append({"row": n, "column": name, "text": record[index[name]]})
        key = tuple(values[k] for k in keys)
        if key in slots:
            if duplicate_count < _DETAILS:
                repeated.setdefault(key, [slots[key]["row"]]).append(n)
                duplicate_count += 1
            continue
        _check(
            (len(slots) + 1) * len(columns) <= MAX_MEMBERS,
            f"Select at most {MAX_MEMBERS} readings",
        )
        slots[key] = {"row": n, "cells": [record[i] for i in selected.values()]}
        sequence.append(key)
    details = {}
    if invalid:
        details["invalid_keys"] = _sample(invalid)
    if repeated:
        details["duplicates"] = _sample([{"key": label(k), "rows": r} for k, r in repeated.items()])
    if failed:
        details["requirements"] = _sample(failed)
    if unmatched:
        details["unmatched_filters"] = sorted(
            [{"column": c, "value": json_codec.loads(v.decode())} for c, v in unmatched],
            key=lambda item: (item["column"], canonical(item["value"])),
        )
    if details:
        code = next(
            code
            for field, code in (
                ("invalid_keys", "invalid_key"),
                ("duplicates", "duplicate_key"),
                ("requirements", "requirement_failed"),
                ("unmatched_filters", "unmatched_filter"),
            )
            if field in details
        )
        summary = "; ".join(f"{k}: {v[:_SHOWN]}" for k, v in details.items())
        _fail(code, f"The CSV selection is invalid. {summary}", details)
    _check(sequence, "No CSV rows match the filters", "empty_selection")
    return slots, sequence, {name: i for i, name in enumerate(selected)}


def _coverage(view, source, spec, slots, sequence, selected):
    if spec["roster"] is None:
        coverage = {"basis": "none", "status": "unknown", "slots": len(sequence)}
        expected = None
    else:
        types = {k["column"]: k["type"] for k in spec["keys"]}
        roster, expected = _roster(view, source, spec["roster"], types, list(types))
        wanted = set(expected)
        missing = [k for k in expected if k not in slots]
        extra = [k for k in sequence if k not in wanted]
        if missing or extra:
            missing_sample = [label(k) for k in _sample(missing)]
            extra_sample = [{"key": label(k), "row": slots[k]["row"]} for k in _sample(extra)]
            _fail(
                "incomplete_coverage",
                f"The CSV does not match its roster. Missing {len(missing)}: "
                f"{missing_sample[:_SHOWN]}. Extra {len(extra)}: {extra_sample[:_SHOWN]}",
                {"missing": missing_sample, "extra": extra_sample},
            )
        coverage = {
            "basis": "roster",
            "status": "complete",
            "roster": roster["id"],
            "roster_sha256": roster["sha256"],
            "expected": len(expected),
        }
    return {
        "columns": selected,
        "slots": slots,
        "sequence": expected or sequence,
        "coverage": coverage,
    }


def _cached_table(view, source, spec, column):
    """Cache one projected column per table and review view, including its failure."""
    cache = getattr(view, "csv_tables", None)
    if cache is None:
        return _table(view, source, spec, [column])
    mark = (source["id"], canonical(spec), column)
    if mark not in cache:
        if len(cache) >= 4:
            cache.popitem(last=False)
        try:
            cache[mark] = _table(view, source, spec, [column])
        except Error as exc:
            cache[mark] = (exc.code, str(exc), getattr(exc, "details", None))
    cache.move_to_end(mark)
    hit = cache[mark]
    if isinstance(hit, tuple):
        raise SelectionError(*hit)
    return hit


def _csv_member(source, spec, table, key, *, column, unit, scale, rounding, metric):
    index = table["columns"].get(column)
    if index is None:
        _fail("missing_column", f"The CSV lacks column {column!r}", {"columns": [column]})
    slot = table["slots"][key]
    text = slot["cells"][index]
    if text == "":
        _fail("missing_value", f"No {column!r} value for {label(key)} in row {slot['row']}")
    try:
        value = measurements.convert(measurements.decimal_text(text), scale, rounding)
    except Error as exc:
        raise SelectionError(
            exc.code, f"{column!r} for {label(key)} in row {slot['row']}: {exc}"
        ) from None
    names = [k["column"] for k in spec["keys"]]
    fields = {
        "file": source["id"],
        "sha256": source["sha256"],
        "scope": source["scope"],
        "case_id": label(key),
        "metric": metric,
        "unit": unit,
        "value": value,
        "extractor": CSV,
        "column": column,
        "key": dict(zip(names, key)),
        "row": slot["row"],
        "scale": scale,
        "rounding": rounding,
        "table": spec,
        "coverage": table["coverage"]["status"],
    }
    roster = table["coverage"].get("roster")
    return fields, sorted({source["id"], *([roster] if roster else [])})


# --- Plans ---------------------------------------------------------------------


def _member_errors(errors):
    if errors:
        code = errors[0]["code"] if len({e["code"] for e in errors}) == 1 else "invalid_measurement"
        _fail(
            code,
            f"{len(errors)} readings failed: {[e['message'] for e in errors[:_SHOWN]]}",
            {"members": _sample(errors), "count": len(errors)},
        )


def _plan_pointer(view, source, spec):
    _, data = _file(view, source["id"])
    doc = measurements.numeric_document(data)
    members, errors = [], []
    for field in spec["fields"]:
        case = field["case"] or spec["case"] or source["id"]
        label_ = field["metric"] or field["pointer"]
        _check(nonempty(label_), f"Name the metric of {field['name']!r}")
        try:
            value = measurements.scaled_value(
                doc, field["pointer"], field["scale"], field["rounding"]
            )
        except Error as exc:
            errors.append({"name": field["name"], "code": exc.code, "message": str(exc)})
            continue
        fields = {
            "file": source["id"],
            "sha256": source["sha256"],
            "scope": source["scope"],
            "case_id": case,
            "metric": label_,
            "unit": field["unit"],
            "value": value,
            "extractor": POINTER,
            "pointer": field["pointer"],
            "scale": field["scale"],
            "rounding": field["rounding"],
        }
        members.append((field["name"], fields, [source["id"]]))
    _member_errors(errors)
    return {"members": members, "coverage": _named(members)}


def _named(members):
    return {"basis": "fields", "status": "complete", "expected": len(members)}


def _plan_manifest(view, source, spec):
    from .science import _manifest, _reading

    doc = _manifest(view, source)
    members, errors = [], []
    for field in spec["fields"]:
        case = field["case"] or spec["case"]
        _check(nonempty(case), f"Name the manifest case of {field['name']!r}")
        try:
            fields = _reading(source, doc, case, field["metric"])
        except Error as exc:
            errors.append({"name": field["name"], "code": exc.code, "message": str(exc)})
            continue
        members.append((field["name"], fields, [source["id"]]))
    _member_errors(errors)
    return {"members": members, "coverage": _named(members)}


def _rank(order, names):
    """Sort keys by listed values or ascending typed values. Ties keep roster order."""

    def rank(key):
        parts = []
        for item in order:
            value = key[names.index(item["column"])]
            if item["values"] is None:
                parts.append(value)
                continue
            for i, v in enumerate(item["values"]):
                if _same(value, v):
                    parts.append(i)
                    break
            else:
                _fail("invalid_selection", f"{item['column']} value {value!r} is not ordered")
        return parts

    return rank


def _plan_csv(view, source, spec):
    csv_spec = spec["csv"]
    table_spec = {k: csv_spec[k] for k in _TABLE}
    table = _table(view, source, table_spec, [f["column"] for f in spec["fields"]])
    names = [k["column"] for k in table_spec["keys"]]
    ordered = sorted(table["sequence"], key=_rank(csv_spec["order"], names))
    members, slots, errors = [], [], []
    for key in ordered:
        slot = {"key": dict(zip(names, key)), "row": table["slots"][key]["row"], "members": {}}
        for field in spec["fields"]:
            alias = field["name"] + label(key)
            try:
                fields, parents = _csv_member(
                    source,
                    table_spec,
                    table,
                    key,
                    column=field["column"],
                    unit=field["unit"],
                    scale=field["scale"],
                    rounding=field["rounding"],
                    metric=field["metric"] or field["column"],
                )
            except Error as exc:
                errors.append({"name": alias, "code": exc.code, "message": str(exc)})
                continue
            members.append((alias, fields, parents))
            slot["members"][field["name"]] = alias
        slots.append(slot)
    _member_errors(errors)
    groups = []
    if csv_spec["group"]:
        found = {}
        for slot in slots:
            mark = tuple(slot["key"][c] for c in csv_spec["group"])
            if mark not in found:
                found[mark] = {
                    "key": {c: slot["key"][c] for c in csv_spec["group"]},
                    "members": {f["name"]: [] for f in spec["fields"]},
                }
                groups.append(found[mark])
            for name, alias in slot["members"].items():
                found[mark]["members"][name].append(alias)
    return {
        "members": members,
        "coverage": table["coverage"],
        "slots": slots,
        "groups": groups,
    }


def _source(view, source_id, spec):
    source = view.get(source_id)
    read = spec["fields"][0]["read"]
    if source["kind"] == _FILE:
        _check(read in ("pointer", "column"), "Read a file Result with decimal() or column()")
    elif source["kind"] == _EXPERIMENT:
        _check(read == "metric", "Read a workflow manifest with metric()")
    else:
        _fail("invalid_selection", f"Select from a file Result or experiment, not {source['kind']}")
    return source


def _review(view):
    from .inspection import EvidenceView
    from .science import _Review

    if isinstance(view, EvidenceView):
        return _Review(view)
    return _Review(getattr(view, "store", view), snapshot=getattr(view, "snapshot", None))


def _require_current(view, source_id, spec):
    """Refuse new readings from a source or roster that review would not use.

    Checked before anything is computed or written, so ``preview`` reports the
    same cause as ``select``. ``load``, ``legend`` and review never call this:
    existing selections stay inspectable after a later decision.
    """
    review = _review(view)
    _source(review.view, source_id, spec)
    roster = (spec["csv"] or {}).get("roster")
    for role, key in [("source", source_id)] + ([("roster", roster["file"])] if roster else []):
        if role == "roster":
            typed(review.view, key, _FILE)
        review._assess([key])
        if key in review.live:
            continue
        state = review.status(key)
        details = {"role": role, "id": key, "status": state["status"]}
        changes = review.changes[key]
        if key in review.issue_codes:
            code, cause = review.issue_codes[key], review.issues[key]
        elif changes:
            code = "source_withdrawn"
            details["changes"] = [c["id"] for c in changes]
            cause = f"withdrawn by {', '.join(details['changes'])}"
        elif review.disputed[key]:
            code, cause = "source_unavailable", "disputed by an open objection"
        else:
            code = "source_unavailable"
            blocked = sorted(set(review.references.get(key, ())) - review.live)
            external = review.external_blockers[key]
            details.update(unavailable=blocked, external=external)
            cause = (
                f"depends on unavailable {', '.join(blocked + external)}"
                if blocked or external
                else "not usable in a review of this inventory"
            )
        details["code"] = code
        _fail(
            code,
            f"The {role} {key} is {state['status']}: {cause}. No new readings are selected "
            "from it; existing selections remain inspectable.",
            details,
        )
    return review.view


def _plan(view, source_id, spec):
    source = _source(view, source_id, spec)
    if source["kind"] == _FILE:
        plan = (_plan_csv if spec["csv"] is not None else _plan_pointer)(view, source, spec)
    else:
        plan = _plan_manifest(view, source, spec)
    marks = [canonical([fields, parents]) for _, fields, parents in plan["members"]]
    _check(len(marks) == len(set(marks)), "Two names select the same reading")
    plan["source"] = source
    return plan


def _record(plan, spec, ids):
    source = plan["source"]
    fields = {
        "source": source["id"],
        "scope": source["scope"],
        "spec": spec,
        "order": [alias for alias, _, _ in plan["members"]],
        "members": ids,
        "coverage": plan["coverage"],
    }
    if spec["csv"] is not None:
        fields.update(slots=plan["slots"], groups=plan["groups"])
    roster = plan["coverage"].get("roster")
    parents = sorted({source["id"], *ids.values(), *([roster] if roster else [])})
    return fields, parents


# --- Public operations ---------------------------------------------------------


def preview(view, source_id, *, fields, case=None, csv=None):
    """Compute every reading and the coverage without writing anything.

    Refused with the same cause as ``select`` when the source or roster is
    discredited, withdrawn or otherwise unusable.
    """
    spec = _spec(fields, case, csv)
    view = _require_current(view, source_id, spec)
    plan = _plan(view, source_id, spec)
    record, _ = _record(plan, spec, {})
    del record["members"]
    record["readings"] = {alias: fields for alias, fields, _ in plan["members"]}
    return record


def select(science, source_id, *, fields, case=None, csv=None):
    """Validate every reading and publish the results and group atomically.

    ``fields`` maps names to decimal(), column() or metric() descriptions, in
    order. Returns the stored selection record, including its ``id``. Nothing
    is written when the source or roster is discredited, withdrawn or unusable.
    """
    spec = _spec(fields, case, csv)
    store = science.store
    view = _require_current(store, source_id, spec)
    plan = _plan(view, source_id, spec)
    with store.batch():
        # Another writer can withdraw the source or roster while we parse it.
        current = View(store)
        current.require_complete()
        if current.records.limit != view.records.limit:
            _require_current(store, source_id, spec)
        ids = {}
        for alias, fields_, parents in plan["members"]:
            ids[alias] = store.add("result", science.study, fields_, parents=parents)["id"]
        record, parents = _record(plan, spec, ids)
        return store.add(KIND, science.study, record, parents=parents)


def load(view, selection_id):
    """Return a selection after recomputing each member from the stored bytes."""
    row = typed(view, selection_id, KIND)
    spec = _respec(row.get("spec"))
    plan = _plan(view, row.get("source"), spec)
    members = row.get("members")
    require(
        isinstance(members, dict)
        and row.get("order") == [alias for alias, _, _ in plan["members"]]
        and set(members) == set(row["order"]),
        "Selection members differ from its specification",
        "selection_mismatch",
    )
    for alias, fields, parents in plan["members"]:
        member = view.get(members[alias])
        require(
            member["kind"] == "result"
            and member["parents"] == parents
            and canonical({k: v for k, v in member.items() if k not in METADATA})
            == canonical(fields),
            f"Member {alias} differs from its source",
            "result_mismatch",
        )
    expected, parents = _record(plan, spec, members)
    require(
        canonical({k: v for k, v in row.items() if k not in METADATA}) == canonical(expected)
        and row["parents"] == parents,
        "Selection differs from its source",
        "selection_mismatch",
    )
    return dict(row)


def recheck(view, row):
    """Recompute one keyed CSV reading, including roster coverage, from stored bytes.

    Returns the IDs the reading depends on: its file and, when declared, the roster.
    """
    expected_fields = {
        "file",
        "sha256",
        "scope",
        "case_id",
        "metric",
        "unit",
        "value",
        "extractor",
        "column",
        "key",
        "row",
        "scale",
        "rounding",
        "table",
        "coverage",
    }
    require(
        row["kind"] == "result"
        and row.get("extractor") == CSV
        and set(row) - METADATA == expected_fields,
        "Invalid keyed CSV result",
    )
    table_spec = row["table"]
    _exact(table_spec, set(_TABLE), what="stored table")
    normalized = _csv_spec(table_spec)
    require(
        canonical({k: normalized[k] for k in _TABLE}) == canonical(table_spec),
        "Stored table is not normalized",
    )
    source = typed(view, row["file"], _FILE)
    _column_name(row["column"])
    table = _cached_table(view, source, table_spec, row["column"])
    names = [k["column"] for k in table_spec["keys"]]
    require(
        isinstance(row["key"], dict) and set(row["key"]) == set(names),
        "Result key has different columns",
    )
    key = tuple(row["key"][n] for n in names)
    require(key in table["slots"], f"No row {label(key)} in the source", "result_mismatch")
    try:
        measurements.check_conversion(row["scale"], row["rounding"])
    except Error as exc:
        raise Error("invalid_record", str(exc)) from None
    require(nonempty(row["unit"]) and nonempty(row["metric"]), "Invalid result labels")
    fields, parents = _csv_member(
        source,
        table_spec,
        table,
        key,
        column=row["column"],
        unit=row["unit"],
        scale=row["scale"],
        rounding=row["rounding"],
        metric=row["metric"],
    )
    require(
        row["parents"] == parents
        and canonical({k: v for k, v in row.items() if k not in METADATA}) == canonical(fields),
        "Result differs from its source file",
        "result_mismatch",
    )
    return parents


_LEGEND = ("case_id", "metric", "unit", "scale", "rounding", "extractor")


def legend(view, result_id):
    """Describe one reading from its saved records. This reads no blob."""
    row = view.get(result_id)
    require(row["kind"] == "result", f"Expected a result at {result_id}")
    meta = {k: row.get(k) for k in _LEGEND}
    if "file" in row:
        source = {"kind": _FILE, "id": row["file"], "sha256": row.get("sha256")}
        try:
            file = view.get(row["file"])
            source["text"] = file.get("text")
            for key in ("run", "node", "output"):
                if key in file:
                    source[key] = file[key]
            source.update(_occurrence(view, file.get("artifact")))
        except Error as exc:
            source["available"] = False
            source["issue"] = str(exc)
        if row.get("extractor") == CSV:
            source["locator"] = {
                "column": row.get("column"),
                "key": row.get("key"),
                "row": row.get("row"),
            }
            source["coverage"] = row.get("coverage")
            roster = (row.get("table") or {}).get("roster")
            source["roster"] = roster["file"] if roster else None
        else:
            source["locator"] = {"pointer": row.get("pointer")}
    else:
        source = {
            "kind": _EXPERIMENT,
            "id": row.get("experiment"),
            "manifest": row.get("manifest"),
            "locator": {"index": row.get("index"), "case_id": row.get("case_id")},
        }
        try:
            exp = view.get(row["experiment"])
            source["text"] = exp.get("text")
            if "table" in exp:
                # A measurement table is derived from many runs. It is not
                # an acquisition, so it never stands in for an occurrence.
                source.update(occurrence=None, derivation="measurement_table")
                source["table"] = exp["table"]
                source["runs"] = view.get(exp["table"]).get("runs")
            else:
                source["artifact"] = exp.get("artifact")
                source.update(_occurrence(view, exp.get("artifact")))
        except (Error, KeyError) as exc:
            source["available"] = False
            source["issue"] = str(exc)
    unrecorded = sorted(k for k, v in meta.items() if v is None)
    if (
        source.get("occurrence") is None
        and source["kind"] != "declaration"
        and "derivation" not in source
        and source.get("available") is not False
    ):
        unrecorded.append("occurrence")
    return {
        "id": result_id,
        "kind": row["kind"],
        "value": row.get("value"),
        "scope": row.get("scope"),
        "metadata": meta,
        "source": source,
        "unrecorded": unrecorded,
    }


def _occurrence(view, artifact):
    """Name the imported or captured occurrence, never only its digest.

    The occurrence is the one ``science._occurrence`` and ``provenance`` name:
    a cache hit shares the original acquisition, and the reused artifact is
    reported separately under ``reused``.
    """
    from .science import _occurrence as acquisition

    if artifact is None:
        return {"occurrence": None}
    try:
        occurrence, execution = acquisition(view, artifact)
        item = view.get(occurrence)
        copy = view.get(artifact) if artifact != occurrence else None
    except (Error, KeyError, TypeError) as exc:
        return {"occurrence": None, "available": False, "issue": str(exc)}
    found = {"occurrence": occurrence, "origin": item.get("origin"), "blob": item.get("blob")}
    if execution is not None:
        found["execution"] = execution
    for key, name in (("source", "path"), ("stream", "stream")):
        if item.get(key) is not None:
            found[name] = item[key]
    if copy is not None:
        found["reused"] = {
            "artifact": artifact,
            "execution": copy.get("execution"),
            "hit": copy.get("hit"),
        }
    return found

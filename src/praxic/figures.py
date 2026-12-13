"""Draw a verified table as an SVG figure whose points can be traced and rederived.

    result = export_figure("runs/sweep", "tables/sweep", "figures/error", x="panels", y="error")
    check = check_figure("runs/sweep", "tables/sweep", "figures/error")   # "verified", ...

`export_figure` reads the saved report, `table.csv` and the table's `provenance.json`
once each. It checks the table against the report with the same rules as
`check_table`, then draws the two declared numeric columns from those same bytes as a
scatter or line plot. It publishes a new directory holding `figure.svg` and
`provenance.json`, which maps every marker to its table row, branch, choices and exact
values. Nothing is fitted, smoothed, filtered or summarized. `check_figure` repeats the
table check, rederives the figure and compares every byte and claim without writing.
Only the standard library is used. See docs/figures.md.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from collections.abc import Mapping, Sequence
from itertools import pairwise
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Context, Decimal, DecimalException, localcontext
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._evidence import load_json
from .tables import (
    PROVENANCE_FILE as TABLE_PROVENANCE_FILE,
    TABLE_FILE,
    TRANSFORMATION as TABLE_TRANSFORMATION,
    _canonical,
    _derive,
    _differences,
    _Incomplete,
    _normalize as _columns,
    _publish,
    _read_regular,
    _report_file,
    _serialize,
    _stored_columns,
)

__all__ = [
    "CHECK_FORMAT",
    "EXPORT_FORMAT",
    "PROVENANCE_FORMAT",
    "PROVENANCE_VERSION",
    "TRANSFORMATION",
    "check_figure",
    "export_figure",
    "plot_results",
]

PROVENANCE_FORMAT = "praxic-figure-provenance"
PROVENANCE_VERSION = 1
EXPORT_FORMAT = "praxic-figure-export"
CHECK_FORMAT = "praxic-figure-check"
RESULT_VERSION = 1
# Bump the version whenever the same table and declaration could produce different bytes.
TRANSFORMATION = {"name": "praxic.figures.export_figure", "version": 1}

FIGURE_FILE = "figure.svg"
PROVENANCE_FILE = "provenance.json"

STYLES = ("scatter", "line")
SCALES = ("linear", "log")
TEXT_FIELDS = ("title", "x_label", "y_label", "x_unit", "y_unit")
DECLARATION_KEYS = ("x", "y", "series", "style", "x_scale", "y_scale", *TEXT_FIELDS)
MAX_SERIES = 12
MAX_SERIES_COLUMNS = 4
MAX_POINTS = 10000
MAX_TEXT = 200
MAX_ISSUES = 25

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f﻿]")
_PROVENANCE_KEYS = {"format", "version", "transformation", "source", "table", "figure", "points", "coincident"}
_CTX = Context(prec=34, rounding=ROUND_HALF_EVEN, Emax=999999, Emin=-999999)
_CENT = Decimal("0.01")

# Dark theme. Series differ by color, marker shape and line dash, so they stay
# distinguishable without color vision. Colors are Okabe-Ito hues lifted for a dark ground.
_BG, _PANEL, _FRAME, _GRID = "#0d1117", "#131a23", "#3b4554", "#222b37"
_TEXT, _MUTED, _FAINT = "#e6edf3", "#a3adbb", "#7d8794"
_COLORS = ("#56b4e9", "#e69f00", "#2fbf9b", "#f0e442", "#cc79a7", "#ff7f50", "#a48cf0", "#d0d4da")
_MARKERS = {
    "circle": None,
    "square": "M-4,-4H4V4H-4Z",
    "triangle": "M0,-5.2L4.6,2.8H-4.6Z",
    "diamond": "M0,-5.4L5,0L0,5.4L-5,0Z",
    "triangle-down": "M0,5.2L4.6,-2.8H-4.6Z",
}
_DASHES = (None, "7 4", "2 3", "9 3 2 3")
_FONT = "'Inter', 'Segoe UI', 'Helvetica Neue', Arial, 'DejaVu Sans', sans-serif"
_SUPERSCRIPT = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")

# Layout in SVG user units. Part of the transformation: changing any of them changes bytes.
_WIDTH = 960
_TOP, _PLOT_BOTTOM = 92, 508
_LEGEND_WIDTH = 236
_PLOT_RIGHT = _WIDTH - _LEGEND_WIDTH - 28


# ---------------------------------------------------------------------------- declarations


def _text(value: Any, where: str, *, optional: bool) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or _CONTROL.search(value) or len(value) > MAX_TEXT:
        raise ValueError(f"{where} must be a nonempty string of at most {MAX_TEXT} characters"
                         " without control characters")
    return value


def _normalize(declaration: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a figure declaration and return it with every field, in a fixed order."""
    if not isinstance(declaration, Mapping):
        raise ValueError("a figure declaration must be a mapping")
    unknown = sorted(str(k) for k in declaration if k not in DECLARATION_KEYS)
    if unknown:
        raise ValueError(f"unknown figure field(s) {', '.join(unknown)}")
    if "x" not in declaration or "y" not in declaration:
        raise ValueError("a figure needs an x column and a y column")
    x = _text(declaration["x"], "x", optional=False)
    y = _text(declaration["y"], "y", optional=False)
    if x == y:
        raise ValueError("x and y must name different columns")
    series = declaration.get("series")
    if series is None:
        series = []
    elif isinstance(series, str):
        series = [series]
    if not isinstance(series, Sequence) or isinstance(series, (str, bytes)):
        raise ValueError("series must be a column name or a list of column names")
    series = [_text(name, "series column", optional=False) for name in series]
    if len(set(series)) != len(series):
        raise ValueError("series repeats a column")
    if len(series) > MAX_SERIES_COLUMNS:
        raise ValueError(f"series takes at most {MAX_SERIES_COLUMNS} columns")
    out: dict[str, Any] = {"x": x, "y": y, "series": series}
    for key, allowed in (("style", STYLES), ("x_scale", SCALES), ("y_scale", SCALES)):
        value = declaration.get(key)
        value = allowed[0] if value is None else value
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"{key} must be one of {', '.join(allowed)}")
        out[key] = value
    for key in TEXT_FIELDS:
        out[key] = _text(declaration.get(key), key, optional=True)
    return out


# ---------------------------------------------------------------------------- table evidence


def _verified_table(raw: bytes, table: bytes, stored_raw: bytes,
                    mismatches: list[str], issues: list[str]) -> dict[str, Any] | None:
    """Check the table bytes against the report bytes, as check_table does.

    Returns the table provenance when every claim holds, otherwise None after adding
    the reasons to `mismatches` (contradicted) or `issues` (could not be checked)."""
    try:
        stored = load_json(stored_raw)
        declared = _stored_columns(stored)
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError is a ValueError
        issues.append(f"table {TABLE_PROVENANCE_FILE}: {exc}")
        return None
    before = len(mismatches)
    source, claimed_table = stored.get("source"), stored.get("table")
    if not isinstance(source, dict) or source.get("sha256") != sha256(raw).hexdigest():
        mismatches.append("report.json SHA-256 differs from the table provenance claim")
    if not isinstance(claimed_table, dict) or claimed_table.get("sha256") != sha256(table).hexdigest():
        mismatches.append(f"{TABLE_FILE} SHA-256 differs from the table provenance claim")
    if stored["transformation"].get("declaration_sha256") != sha256(_canonical(declared)).hexdigest():
        mismatches.append("table declaration differs from its recorded SHA-256")
    try:
        derived_table, derived = _derive(raw, declared)
    except _Incomplete as exc:
        issues.extend(f"table rederivation: {issue}" for issue in exc.args)
        return None
    if derived_table != table:
        mismatches.append(f"{TABLE_FILE} differs from the table rederived from the run")
    differences: list[str] = []
    _differences(stored, derived, "table provenance", differences)
    mismatches.extend(differences)
    return derived if len(mismatches) == before else None


# ---------------------------------------------------------------------------- numbers and axes


def _number(cell: dict[str, Any], text: str, column: str, where: str, scale: str,
            issues: list[str]) -> Decimal | None:
    kind, value = cell["kind"], cell.get("value")
    if kind == "artifact":
        issues.append(f"{where}: column {column!r} holds an artifact content ID, not a number")
        return None
    if kind == "output" and cell["type"] not in ("int", "float"):
        issues.append(f"{where}: column {column!r} is a {cell['type']} ({text!r}), not a number;"
                      " figures do not convert text or booleans")
        return None
    number = Decimal(value)  # exact for int and float
    if scale == "log" and number <= 0:
        issues.append(f"{where}: column {column!r} is {text}; a log scale needs values above zero")
        return None
    return number


def _nice(raw: Decimal) -> Decimal:
    """The smallest 1, 2 or 5 times a power of ten that is at least `raw` (> 0)."""
    exponent = raw.adjusted()
    mantissa = raw.scaleb(-exponent, _CTX)
    for factor in (1, 2, 5, 10):
        if mantissa <= factor:
            return Decimal(factor).scaleb(exponent)
    raise AssertionError("unreachable")


def _sup(exponent: int) -> str:
    return str(exponent).translate(_SUPERSCRIPT)


def _label(value: Decimal, resolution: int) -> str:
    """Tick text that shows `value` down to the digit 10**resolution."""
    if value == 0:
        return "0"
    magnitude = value.copy_abs().adjusted()
    if resolution >= -4 and magnitude < 6:
        places = max(0, -resolution)
        text = format(value.quantize(Decimal(1).scaleb(-places), context=_CTX), "f")
    else:
        digits = min(max(0, magnitude - resolution), 16)
        mantissa, exponent = format(value, f".{digits}e").split("e")
        text = f"{mantissa}×10{_sup(int(exponent))}"
    return text.replace("-", "−")


def _plain(value: Decimal, context=_CTX) -> str:
    value = value.normalize(context)
    if -7 < value.adjusted() < 16:
        return format(value, "f").replace("-", "−")
    return format(value, "e").replace("-", "−")


def _linear_ticks(lo: Decimal, hi: Decimal, count: int = 5) -> tuple[list[Decimal], Decimal]:
    with localcontext():
        step = _nice((hi - lo) / count)
        first = (lo / step).to_integral_value(rounding=ROUND_CEILING)
        ticks = []
        k = first
        while k * step <= hi and len(ticks) < 4 * count:
            ticks.append(k * step)
            k += 1
    return ticks, step


def _tick_labels(values, step, column, context):
    """Keep distinct numeric ticks readable, also on a short interval of a log axis."""
    resolution = step.adjusted()
    texts = [_label(t, resolution) for t in values]
    if len(values) < 2:
        raise _Incomplete(f"{column}: too few distinct ticks. Rescale the data.")
    if ((len(set(texts)) != len(texts) or max(map(len, texts)) > 10)
            and (values[0] > 0 or values[-1] < 0)):
        ref = values[0]
        offsets = ["+" + _label(t - ref, resolution) for t in values]
        if len(set(offsets)) == len(offsets) and (
                len(set(texts)) != len(texts) or max(map(len, offsets)) < max(map(len, texts))):
            reference = _plain(ref, context)
            if len(reference) > 85:
                raise _Incomplete(f"{column}: tick reference too long. Rescale the data.")
            return offsets, f"{_clip(column, 26)} tick labels are offsets from {reference}."
    if len(set(texts)) != len(texts):
        raise _Incomplete(f"{column}: ambiguous tick labels. Rescale the data.")
    return texts, None


def _axis(values: list[Decimal], scale: str, column: str) -> dict[str, Any]:
    """Resolve narrow intervals before padding or taking logarithms."""
    with localcontext(_CTX) as context:
        low_value, high_value = min(values), max(values)
        if low_value != high_value:
            magnitude = max(v.adjusted() for v in (low_value, high_value) if v)
            # Retain guard digits beyond the common prefix of the endpoints.
            precision = magnitude - (high_value - low_value).adjusted() + 18
            if precision > 128:
                raise _Incomplete(f"{column}: the range is too narrow. Subtract a reference or rescale the data.")
            context.prec = max(context.prec, precision)
        coords = [context.log10(v) for v in values] if scale == "log" else list(values)
        lo, hi = min(coords), max(coords)
        if lo == hi and low_value != high_value:
            raise _Incomplete(f"{column}: distinct endpoints cannot be resolved. Rescale the data.")
        if lo == hi:
            # One distinct value: centre it on a symmetric span that is clearly labeled.
            half = Decimal("0.5") if scale == "log" else (abs(lo) / 10 if lo else Decimal(1))
            lo, hi = lo - half, hi + half
        else:
            pad = (hi - lo) * Decimal("0.05")
            lo, hi = lo - pad, hi + pad
        ticks: list[tuple[Decimal, Decimal, str]] = []  # (coordinate, data value, text)
        minor: list[Decimal] = []
        note = None
        if scale == "linear":
            values_t, step = _linear_ticks(lo, hi)
            texts, note = _tick_labels(values_t, step, column, context)
            ticks = [(t, t, text) for t, text in zip(values_t, texts)]
        else:
            first = int(lo.to_integral_value(rounding=ROUND_CEILING))
            last = int(hi.to_integral_value(rounding=ROUND_FLOOR))
            decades = list(range(first, last + 1))
            if len(decades) >= 2:
                stride = 1
                while len([k for k in decades if k % stride == 0]) > 8:
                    stride = int(_nice(Decimal(stride + 1)))
                ticks = [(Decimal(k), Decimal(1).scaleb(k), f"10{_sup(k)}") for k in decades if k % stride == 0]
                if stride == 1 and len(decades) <= 12:
                    marks = [context.log10(Decimal(m)) for m in range(2, 10)]
                    for k in range(first - 1, last + 1):
                        minor.extend(k + m for m in marks if lo <= k + m <= hi)
            else:
                for k in range(first - 2, last + 2):
                    for m in (1, 2, 5):
                        value = Decimal(m).scaleb(k)
                        coord = context.log10(value)
                        if lo <= coord <= hi:
                            ticks.append((coord, value, _label(value, k)))
                if len(ticks) < 3:
                    low, high = context.power(10, lo), context.power(10, hi)
                    values_t, step = _linear_ticks(low, high)
                    texts, note = _tick_labels(values_t, step, column, context)
                    ticks = [(context.log10(t), t, label) for t, label in zip(values_t, texts) if t > 0]
    return {"scale": scale, "lo": lo, "hi": hi, "ticks": ticks, "minor": minor, "note": note,
            "coordinates": coords}


def _place(coord: Decimal, lo: Decimal, hi: Decimal, start: int, end: int) -> Decimal:
    with localcontext(_CTX):
        position = start + (coord - lo) / (hi - lo) * (end - start)
        return position.quantize(_CENT, rounding=ROUND_HALF_EVEN) + 0


def _num(value: Decimal) -> str:
    return format(value.normalize(_CTX), "f")


def _width(text: str) -> float:
    """A deterministic estimate of rendered text width at 12px."""
    narrow = sum(1 for ch in text if ch in ".,:;|!il1'⁰¹²³⁴⁵⁶⁷⁸⁹⁻ ")
    return 7.0 * (len(text) - narrow) + 4.0 * narrow


# ---------------------------------------------------------------------------- text


def _display(text: str) -> str:
    """Make arbitrary saved text safe for XML 1.0 without hiding unusual characters."""
    out = []
    for ch in text:
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F or 0xD800 <= code <= 0xDFFF or code in (0xFFFE, 0xFFFF):
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _xml(text: str) -> str:
    return (_display(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _axis_title(label: str, unit: str | None, scale: str) -> str:
    text = f"{label} ({unit})" if unit else label
    return f"{text}, log scale" if scale == "log" else text


# ---------------------------------------------------------------------------- derivation


def _cap(issues: list[str]) -> list[str]:
    if len(issues) <= MAX_ISSUES:
        return issues
    return [*issues[:MAX_ISSUES], f"and {len(issues) - MAX_ISSUES} more issue(s) of the same kinds"]


def _figure(declaration: dict[str, Any], table: bytes, table_sha: str, table_provenance: dict[str, Any],
            table_provenance_sha: str) -> tuple[bytes, dict[str, Any]]:
    """Rederive (SVG bytes, figure provenance) from a verified table. Raises _Incomplete."""
    columns = table_provenance["table"]["columns"]
    x_name, y_name, series_names = declaration["x"], declaration["y"], declaration["series"]
    issues: list[str] = []
    for role, name in (("x", x_name), ("y", y_name), *(("series", s) for s in series_names)):
        if name not in columns:
            issues.append(f"{role} column {name!r} is not in the table (columns: {', '.join(map(repr, columns))})")
    if issues:
        raise _Incomplete(*issues)
    xi, yi = columns.index(x_name), columns.index(y_name)
    si = [columns.index(s) for s in series_names]
    try:
        texts = list(csv.reader(io.StringIO(table.decode("utf-8"), newline="")))[1:]
    except csv.Error as exc:
        raise _Incomplete(f"Cannot read table cells: {exc}") from None
    rows = table_provenance["rows"]
    if len(rows) > MAX_POINTS:
        raise _Incomplete(f"the table has {len(rows)} rows; a figure draws at most {MAX_POINTS} points")

    points: list[dict[str, Any]] = []
    keys: dict[tuple[str, ...], int] = {}
    types = {}
    for row in rows:
        cells, text = row["cells"], texts[row["row"]]
        where = f"row {row['row']} (branch {row['branch']})"
        x = _number(cells[xi], text[xi], x_name, where, declaration["x_scale"], issues)
        y = _number(cells[yi], text[yi], y_name, where, declaration["y_scale"], issues)
        key = tuple(text[i] for i in si)
        identity = tuple((cells[i]["kind"], cells[i].get("type")) for i in si)
        if types.setdefault(key, identity) != identity:
            issues.append(f"{where}: different typed series values have the same CSV text. "
                          "Choose an unambiguous series column.")
        series = keys.setdefault(key, len(keys))
        if x is None or y is None:
            continue
        points.append({
            "row": row["row"], "branch": row["branch"], "choices": row["choices"], "series": series,
            "x": {**cells[xi], "text": text[xi]}, "y": {**cells[yi], "text": text[yi]},
            "series_cells": [{"column": columns[i], "text": text[i]} for i in si],
            "_x": x, "_y": y,
        })
    if len(keys) > MAX_SERIES:
        issues.append(f"series {', '.join(map(repr, series_names))} split the rows into {len(keys)} groups;"
                      f" a readable legend holds at most {MAX_SERIES}")
    labels = [", ".join(key) if key else "all rows" for key in keys]
    if len({_display(_clip(label, 22)) for label in labels}) != len(labels):
        labels = [f"{i + 1}. {json.dumps(key, ensure_ascii=False)}" for i, key in enumerate(keys)]
    if declaration["style"] == "line" and not issues:
        for series, label in enumerate(labels):
            members = sorted((p for p in points if p["series"] == series), key=lambda p: (p["_x"], p["row"]))
            for a, b in pairwise(members):
                if a["_x"] == b["_x"]:
                    issues.append(
                        f"series {label!r} has rows {a['row']} and {b['row']} at {x_name} = {a['x']['text']};"
                        " a line through them would be ambiguous. Add series columns that separate them"
                        " or use style 'scatter'")
                    break
    if issues:
        raise _Incomplete(*_cap(issues))

    try:
        x_axis = _axis([p["_x"] for p in points], declaration["x_scale"], declaration["x_label"] or x_name)
        y_axis = _axis([p["_y"] for p in points], declaration["y_scale"], declaration["y_label"] or y_name)
    except DecimalException:
        raise _Incomplete("Axis precision exceeded. Subtract a reference or rescale the data.") from None
    y_texts = [text for _, _, text in y_axis["ticks"]]
    left = int(min(max(72, 52 + max(_width(t) for t in y_texts)), 180))
    right, top, bottom = _PLOT_RIGHT, _TOP, _PLOT_BOTTOM

    # Drop every second x tick until the estimated labels no longer overlap.
    x_ticks = [(_place(c, x_axis["lo"], x_axis["hi"], left, right), v, t) for c, v, t in x_axis["ticks"]]
    while len(x_ticks) > 2 and any(
        float(b[0] - a[0]) < (_width(a[2]) + _width(b[2])) / 2 + 10 for a, b in pairwise(x_ticks)
    ):
        x_ticks = x_ticks[::2]
    y_ticks = [(_place(c, y_axis["lo"], y_axis["hi"], bottom, top), v, t) for c, v, t in y_axis["ticks"]]
    x_minor = [_place(c, x_axis["lo"], x_axis["hi"], left, right) for c in x_axis["minor"]]
    y_minor = [_place(c, y_axis["lo"], y_axis["hi"], bottom, top) for c in y_axis["minor"]]

    for point, cx, cy in zip(points, x_axis["coordinates"], y_axis["coordinates"]):
        point["_pos"] = (_place(cx, x_axis["lo"], x_axis["hi"], left, right),
                         _place(cy, y_axis["lo"], y_axis["hi"], bottom, top))
    coincident: dict[tuple[Decimal, Decimal], list[int]] = {}
    for number, point in enumerate(points):
        coincident.setdefault((point["_x"], point["_y"]), []).append(number)
    shared = [group for group in coincident.values() if len(group) > 1]

    x_title = _axis_title(declaration["x_label"] or x_name, declaration["x_unit"], x_axis["scale"])
    y_title = _axis_title(declaration["y_label"] or y_name, declaration["y_unit"], y_axis["scale"])
    title = declaration["title"] or f"{declaration['y_label'] or y_name} against {declaration['x_label'] or x_name}"
    missing_units = [name for name, unit in ((x_name, declaration["x_unit"]), (y_name, declaration["y_unit"]))
                     if unit is None]
    notes = []
    if declaration["style"] == "line":
        notes.append("Straight segments join each series in increasing x order. Nothing is fitted or smoothed.")
    if shared:
        count = sum(len(group) for group in shared)
        notes.append(f"{count} points share exact coordinates with another point. All of them are drawn.")
    if missing_units:
        notes.append(f"Units not declared for {' and '.join(missing_units)}.")
    notes.extend(note for note in (x_axis["note"], y_axis["note"]) if note)
    height = bottom + 82 + 18 * len(notes)

    styles = []
    marker_names = list(_MARKERS)
    for series in range(len(labels)):
        styles.append({
            "color": _COLORS[series % len(_COLORS)],
            "marker": marker_names[series % len(marker_names)],
            "dash": _DASHES[series % len(_DASHES)] if declaration["style"] == "line" else None,
        })

    def marker(series: int) -> str:
        style = styles[series]
        paint = f'fill="{style["color"]}" stroke="{_BG}" stroke-width="1.2"'
        shape = _MARKERS[style["marker"]]
        return f'<circle r="4.6" {paint}/>' if shape is None else f'<path d="{shape}" {paint}/>'

    report_sha = table_provenance["source"]["sha256"]
    def extent(axis):
        ordered = lambda point: point["_" + axis]
        return (min(points, key=ordered)[axis]["text"], max(points, key=ordered)[axis]["text"])

    x_range, y_range = extent("x"), extent("y")
    counted = f"{len(points)} point" + ("" if len(points) == 1 else "s")
    desc = (f"{declaration['style'].capitalize()} plot of {y_name} against {x_name}: {counted}"
            f" in {len(labels)} series, one per table row. {x_name} spans {x_range[0]} to"
            f" {x_range[1]}; {y_name} spans {y_range[0]} to {y_range[1]}."
            f" Table SHA-256 {table_sha}; report SHA-256 {report_sha}.")

    svg = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (f'<svg xmlns="http://www.w3.org/2000/svg" width="{_WIDTH}" height="{height}"'
         f' viewBox="0 0 {_WIDTH} {height}" role="img" aria-labelledby="figure-title figure-desc"'
         f' font-family="{_xml(_FONT)}" font-size="12">'),
        f'<title id="figure-title">{_xml(title)}</title>',
        f'<desc id="figure-desc">{_xml(desc)}</desc>',
        f'<rect width="{_WIDTH}" height="{height}" fill="{_BG}"/>',
        f'<text x="{left}" y="38" fill="{_TEXT}" font-size="18" font-weight="600">{_xml(_clip(title, 80))}</text>',
        (f'<text x="{left}" y="62" fill="{_MUTED}">{counted} from {TABLE_FILE} {table_sha[:12]}'
         f' and report {report_sha[:12]} (SHA-256 prefixes)</text>'),
        f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}" fill="{_PANEL}"/>',
        '<g stroke-width="1" aria-hidden="true">',
    ]
    for position, _, _ in x_ticks:
        svg.append(f'<line x1="{_num(position)}" y1="{top}" x2="{_num(position)}" y2="{bottom}" stroke="{_GRID}"/>')
    for position, _, _ in y_ticks:
        svg.append(f'<line x1="{left}" y1="{_num(position)}" x2="{right}" y2="{_num(position)}" stroke="{_GRID}"/>')
    for position in x_minor:
        svg.append(f'<line x1="{_num(position)}" y1="{bottom}" x2="{_num(position)}" y2="{bottom + 4}"'
                   f' stroke="{_FAINT}"/>')
    for position in y_minor:
        svg.append(f'<line x1="{left - 4}" y1="{_num(position)}" x2="{left}" y2="{_num(position)}"'
                   f' stroke="{_FAINT}"/>')
    for position, _, _ in x_ticks:
        svg.append(f'<line x1="{_num(position)}" y1="{bottom}" x2="{_num(position)}" y2="{bottom + 7}"'
                   f' stroke="{_MUTED}"/>')
    for position, _, _ in y_ticks:
        svg.append(f'<line x1="{left - 7}" y1="{_num(position)}" x2="{left}" y2="{_num(position)}"'
                   f' stroke="{_MUTED}"/>')
    svg.append(f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}" fill="none"'
               f' stroke="{_FRAME}"/>')
    svg.append("</g>")
    svg.append(f'<g fill="{_MUTED}" font-variant-numeric="tabular-nums" aria-hidden="true">')
    for position, _, text in x_ticks:
        svg.append(f'<text x="{_num(position)}" y="{bottom + 24}" text-anchor="middle">{_xml(text)}</text>')
    for position, _, text in y_ticks:
        svg.append(f'<text x="{left - 11}" y="{_num(position + 4)}" text-anchor="end">{_xml(text)}</text>')
    svg.append("</g>")
    middle_y = (top + bottom) // 2
    svg.append(f'<text x="{(left + right) // 2}" y="{bottom + 52}" fill="{_TEXT}" font-size="13"'
               f' text-anchor="middle">{_xml(_clip(x_title, 90))}</text>')
    svg.append(f'<text x="22" y="{middle_y}" fill="{_TEXT}" font-size="13" text-anchor="middle"'
               f' transform="rotate(-90 22 {middle_y})">{_xml(_clip(y_title, 60))}</text>')

    if declaration["style"] == "line":
        svg.append('<g fill="none" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">')
        for series in range(len(labels)):
            members = sorted((p for p in points if p["series"] == series), key=lambda p: (p["_x"], p["row"]))
            if len(members) < 2:
                continue
            path = " ".join(f"{_num(p['_pos'][0])},{_num(p['_pos'][1])}" for p in members)
            dash = styles[series]["dash"]
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            svg.append(f'<polyline points="{path}" stroke="{styles[series]["color"]}"{dash_attr}/>')
        svg.append("</g>")

    svg.append('<g id="points">')
    for number, point in enumerate(points):
        px, py = point["_pos"]
        choices = ", ".join(f"{k}={v}" for k, v in point["choices"].items())
        tip = (f"Row {point['row']}, branch {point['branch']}" + (f" ({choices})" if choices else "")
               + f": {x_name} = {point['x']['text']}, {y_name} = {point['y']['text']}")
        svg.append(f'<g id="point-{number}" data-row="{point["row"]}" data-branch="{point["branch"]}"'
                   f' transform="translate({_num(px)} {_num(py)})"><title>{_xml(tip)}</title>'
                   f'{marker(point["series"])}</g>')
    svg.append("</g>")

    legend_x = right + 28
    header = ", ".join(series_names) if series_names else "Series"
    svg.append('<g id="legend" font-size="12">')
    svg.append(f'<text x="{legend_x}" y="{top + 12}" fill="{_MUTED}">{_xml(_clip(header, 30))}</text>')
    for series, label in enumerate(labels):
        count = sum(1 for p in points if p["series"] == series)
        y = top + 36 + 22 * series
        style = styles[series]
        entry = f"{label} ({count})"
        svg.append(f'<g transform="translate({legend_x} {y})"><title>{_xml(entry)}</title>')
        if declaration["style"] == "line":
            dash_attr = f' stroke-dasharray="{style["dash"]}"' if style["dash"] else ""
            svg.append(f'<line x1="0" y1="0" x2="28" y2="0" stroke="{style["color"]}" stroke-width="1.8"'
                       f'{dash_attr}/>')
        svg.append(f'<g transform="translate(14 0)">{marker(series)}</g>')
        svg.append(f'<text x="38" y="4" fill="{_TEXT}">{_xml(_clip(entry, 26))}</text></g>')
    svg.append("</g>")
    for number, note in enumerate(notes):
        svg.append(f'<text x="{left}" y="{bottom + 82 + 18 * number}" fill="{_MUTED}">{_xml(note)}</text>')
    svg.append("</svg>")
    figure = ("\n".join(svg) + "\n").encode("utf-8")

    def axis_record(axis: dict[str, Any], name: str, label_key: str, unit_key: str,
                    ticks: list[tuple[Decimal, Decimal, str]]) -> dict[str, Any]:
        return {
            "column": name, "label": declaration[label_key] or name, "unit": declaration[unit_key],
            "scale": axis["scale"], "domain": [str(axis["lo"]), str(axis["hi"])],
            "ticks": [{"value": str(v), "label": t, "position": float(p)} for p, v, t in ticks],
            "note": axis["note"],
        }

    provenance = {
        "format": PROVENANCE_FORMAT,
        "version": PROVENANCE_VERSION,
        "transformation": {
            **TRANSFORMATION, "declaration": declaration,
            "declaration_sha256": sha256(_canonical(declaration)).hexdigest(),
        },
        "source": dict(table_provenance["source"]),
        "table": {
            "file": TABLE_FILE, "sha256": table_sha, "provenance_file": TABLE_PROVENANCE_FILE,
            "provenance_sha256": table_provenance_sha, "transformation": dict(TABLE_TRANSFORMATION),
            "declaration_sha256": table_provenance["transformation"]["declaration_sha256"],
            "rows": len(rows), "columns": list(columns),
        },
        "figure": {
            "file": FIGURE_FILE, "sha256": sha256(figure).hexdigest(), "media_type": "image/svg+xml",
            "width": _WIDTH, "height": height, "style": declaration["style"], "title": title,
            "plot_area": {"left": left, "top": top, "right": right, "bottom": bottom},
            "axes": {
                "x": axis_record(x_axis, x_name, "x_label", "x_unit", x_ticks),
                "y": axis_record(y_axis, y_name, "y_label", "y_unit", y_ticks),
            },
            "series": [
                {"series": series, "label": label, "key": dict(zip(series_names, key)),
                 "points": [n for n, p in enumerate(points) if p["series"] == series], **styles[series]}
                for series, (label, key) in enumerate(zip(labels, keys))
            ],
            "notes": notes,
        },
        "points": [
            {"point": n, "element": f"point-{n}",
             **{k: v for k, v in p.items() if not k.startswith("_")},
             "position": {"x": float(p["_pos"][0]), "y": float(p["_pos"][1])}}
            for n, p in enumerate(points)
        ],
        "coincident": shared,
    }
    return figure, provenance


# ---------------------------------------------------------------------------- export


def _destination(target: Any, *inside: Path) -> Path:
    if not isinstance(target, (str, os.PathLike)):
        raise TypeError("destination must be a path")
    target = Path(target)
    if target.name in ("", ".", ".."):
        raise ValueError("destination must name a new directory")
    if os.path.lexists(target):
        raise FileExistsError(f"{target} already exists; choose a new destination")
    if not target.parent.is_dir():
        raise ValueError(f"the parent of {target} must be an existing directory")
    final = target.parent.resolve() / target.name
    for folder in inside:
        folder = folder.resolve()
        if final == folder or folder in final.parents:
            raise ValueError("destination must be outside the saved run and table directories")
    return target


def _table_dir(table_dir: Any) -> Path:
    if not isinstance(table_dir, (str, os.PathLike)):
        raise TypeError("table_dir must be a path")
    return Path(table_dir)


def _plot(raw: bytes, declaration: dict[str, Any]) -> tuple[dict[str, bytes], dict]:
    """Derive both outputs from the report bytes in memory, including the preview in Studio."""
    spec = _normalize(declaration)
    names = (spec["x"], spec["y"], *spec["series"])
    table, metadata = _derive(raw, _columns({name: name for name in names}))
    trace = _serialize(metadata)
    svg, details = _figure(spec, table, sha256(table).hexdigest(), metadata, sha256(trace).hexdigest())
    return {
        "table/table.csv": table, "table/provenance.json": trace,
        "figure/figure.svg": svg, "figure/provenance.json": _serialize(details),
    }, details


def plot_results(run: str | os.PathLike[str], destination: str | os.PathLike[str], *,
                 x: str, y: str, expected_report: str | None = None, **options) -> dict[str, Any]:
    """Publish a table and figure together using named report outputs as columns.

    Plot options match export_figure. Pass expected_report to require a specific
    SHA-256 digest of report.json. The two subdirectories work with check_figure.
    """
    report_file = _report_file(run)
    target = _destination(destination, report_file.parent)
    raw = _read_regular(report_file)
    digest = sha256(raw).hexdigest()
    if expected_report is not None and digest != expected_report:
        raise ValueError("The report changed. Review the saved results again.")
    result = {"format": "praxic-result-plot", "version": 1, "source_sha256": digest,
              "mismatches": [], "issues": [], "status": "incomplete"}
    try:
        files, details = _plot(raw, {"x": x, "y": y, **options})
    except _Incomplete as exc:
        result["issues"] = _cap(list(exc.args))
        return result
    _publish(target, files)
    return {**result, "status": "exported", "destination": str(target),
            "figure_sha256": details["figure"]["sha256"], "table_sha256": details["table"]["sha256"],
            "declaration_sha256": details["transformation"]["declaration_sha256"],
            "points": len(details["points"]), "series": len(details["figure"]["series"])}


def export_figure(
    run: str | os.PathLike[str],
    table_dir: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    x: str,
    y: str,
    series: str | Sequence[str] | None = None,
    style: str = "scatter",
    x_scale: str = "linear",
    y_scale: str = "linear",
    title: str | None = None,
    x_label: str | None = None,
    y_label: str | None = None,
    x_unit: str | None = None,
    y_unit: str | None = None,
) -> dict[str, Any]:
    """Draw two numeric columns of a verified table as a new SVG figure with provenance.

    `run` is the saved run directory or report.json the table was exported from and
    `table_dir` holds `table.csv` and its `provenance.json`. The table must verify
    against the report (as with `check_table`), x and y must be numeric in every row,
    and a log scale needs values above zero. `series` names zero or more columns whose
    cell text groups the rows. `style` is "scatter" or "line" (straight segments in x
    order, refused when a series has two points at one x). `destination` must not
    exist; its parent must exist outside the run and table directories.

    Returns a JSON-ready dict with status "exported", "mismatch" (the table contradicts
    the report) or "incomplete"; nothing is written unless the status is "exported".
    Invalid declarations or destinations raise ValueError, an existing destination
    FileExistsError and an unreadable input OSError. See docs/figures.md.
    """
    declaration = _normalize({
        "x": x, "y": y, "series": series, "style": style, "x_scale": x_scale, "y_scale": y_scale,
        "title": title, "x_label": x_label, "y_label": y_label, "x_unit": x_unit, "y_unit": y_unit,
    })
    report_file = _report_file(run)
    folder = _table_dir(table_dir)
    target = _destination(destination, report_file.parent, folder)
    raw = _read_regular(report_file)
    table = _read_regular(folder / TABLE_FILE)
    table_provenance_raw = _read_regular(folder / TABLE_PROVENANCE_FILE)

    result: dict[str, Any] = {
        "format": EXPORT_FORMAT, "version": RESULT_VERSION, "status": "incomplete",
        "mismatches": [], "issues": [], "destination": None,
        "source_sha256": sha256(raw).hexdigest(), "table_sha256": sha256(table).hexdigest(),
        "table_provenance_sha256": sha256(table_provenance_raw).hexdigest(),
        "figure_sha256": None, "provenance_sha256": None,
        "declaration_sha256": sha256(_canonical(declaration)).hexdigest(), "declaration": declaration,
        "points": None, "series": None,
    }
    verified = _verified_table(raw, table, table_provenance_raw, result["mismatches"], result["issues"])
    if verified is None:
        result["status"] = "mismatch" if result["mismatches"] else "incomplete"
        return result
    try:
        figure, provenance = _figure(declaration, table, result["table_sha256"], verified,
                                     result["table_provenance_sha256"])
    except _Incomplete as exc:
        result["issues"] = list(exc.args)
        return result
    provenance_bytes = _serialize(provenance)
    _publish(target, {FIGURE_FILE: figure, PROVENANCE_FILE: provenance_bytes})
    result.update(
        status="exported", destination=str(target), figure_sha256=provenance["figure"]["sha256"],
        provenance_sha256=sha256(provenance_bytes).hexdigest(), points=len(provenance["points"]),
        series=len(provenance["figure"]["series"]),
    )
    return result


# ---------------------------------------------------------------------------- check


def _stored_declaration(provenance: Any) -> dict[str, Any]:
    """The declaration recorded in a figure provenance.json, revalidated. Raises ValueError."""
    if not isinstance(provenance, dict) or provenance.get("format") != PROVENANCE_FORMAT:
        raise ValueError(f"format must be {PROVENANCE_FORMAT!r}")
    if type(provenance.get("version")) is not int or provenance["version"] != PROVENANCE_VERSION:
        raise ValueError(f"unsupported version, expected {PROVENANCE_VERSION}")
    unknown = sorted(set(provenance) - _PROVENANCE_KEYS)
    if unknown:
        raise ValueError(f"unknown field(s) {', '.join(unknown)}")
    transformation = provenance.get("transformation")
    if not isinstance(transformation, dict):
        raise ValueError("transformation must be an object")
    for key, value in TRANSFORMATION.items():
        if transformation.get(key) != value or type(transformation.get(key)) is not type(value):
            raise ValueError(f"unsupported transformation {key} {transformation.get(key)!r}")
    stored = transformation.get("declaration")
    if not isinstance(stored, dict) or list(stored) != list(DECLARATION_KEYS):
        raise ValueError("transformation.declaration must list every figure field in order")
    declaration = _normalize(stored)
    if declaration != stored or type(stored["series"]) is not list:
        raise ValueError("transformation.declaration is not in normalized form")
    return declaration


def check_figure(
    run: str | os.PathLike[str],
    table_dir: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    declaration: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Rederive an exported figure from the run and table and compare every claim.

    Reads report.json, `table_dir/table.csv`, `table_dir/provenance.json`,
    `destination/figure.svg` and `destination/provenance.json` once each and writes
    nothing. Pass `declaration` (the keyword arguments given to `export_figure`) to also
    require that the recorded declaration equals the one you expect. Returns a JSON-ready
    dict with status "verified", "mismatch" or "incomplete". An invalid `declaration`
    raises ValueError.
    """
    expected = _normalize(declaration) if declaration is not None else None
    issues: list[str] = []

    def read(path: Path, what: str) -> bytes | None:
        try:
            return _read_regular(path)
        except OSError as exc:
            issues.append(f"cannot read {what}: {exc.strerror or exc}")
            return None

    report_file = _report_file(run)
    folder = _table_dir(table_dir)
    if not isinstance(destination, (str, os.PathLike)):
        raise TypeError("destination must be a path")
    target = Path(destination)
    return _check_figure_bytes(
        read(report_file, "report"),
        read(folder / TABLE_FILE, f"table {TABLE_FILE}"),
        read(folder / TABLE_PROVENANCE_FILE, f"table {TABLE_PROVENANCE_FILE}"),
        read(target / FIGURE_FILE, FIGURE_FILE),
        read(target / PROVENANCE_FILE, f"figure {PROVENANCE_FILE}"),
        expected=expected, read_issues=issues,
    )


def _check_figure_bytes(raw, table, table_provenance_raw, figure, provenance_raw, *, expected=None, read_issues=()):
    """Rederive a figure from one set of captured files without touching the filesystem."""
    result: dict[str, Any] = {
        "format": CHECK_FORMAT, "version": RESULT_VERSION, "status": "incomplete",
        "mismatches": [], "issues": list(read_issues),
        "source_sha256": None, "table_sha256": None, "table_provenance_sha256": None,
        "figure_sha256": None, "provenance_sha256": None,
        "claimed": {"source_sha256": None, "table_sha256": None, "table_provenance_sha256": None,
                    "figure_sha256": None, "declaration_sha256": None},
        "declaration_sha256": None, "points": None,
    }
    mismatches, issues = result["mismatches"], result["issues"]

    for key, data in (("source_sha256", raw), ("table_sha256", table),
                      ("table_provenance_sha256", table_provenance_raw),
                      ("figure_sha256", figure), ("provenance_sha256", provenance_raw)):
        if data is not None:
            result[key] = sha256(data).hexdigest()

    provenance = stored = None
    if provenance_raw is not None:
        try:
            provenance = load_json(provenance_raw)
            stored = _stored_declaration(provenance)
        except (ValueError, RecursionError) as exc:
            issues.append(f"figure {PROVENANCE_FILE}: {exc}")
            stored = None
    if stored is not None:
        claims = result["claimed"]
        for key, section, field in (("source_sha256", "source", "sha256"), ("table_sha256", "table", "sha256"),
                                    ("table_provenance_sha256", "table", "provenance_sha256"),
                                    ("figure_sha256", "figure", "sha256")):
            value = provenance.get(section)
            claims[key] = value.get(field) if isinstance(value, dict) else None
        claims["declaration_sha256"] = provenance["transformation"].get("declaration_sha256")
        for key, what in (("source_sha256", "report.json"), ("table_sha256", f"table {TABLE_FILE}"),
                          ("table_provenance_sha256", f"table {TABLE_PROVENANCE_FILE}"),
                          ("figure_sha256", FIGURE_FILE)):
            if result[key] is not None and claims[key] != result[key]:
                mismatches.append(f"{what} SHA-256 differs from the figure provenance claim")
        result["declaration_sha256"] = sha256(_canonical(stored)).hexdigest()
        if claims["declaration_sha256"] != result["declaration_sha256"]:
            mismatches.append("recorded figure declaration differs from its recorded SHA-256")
        if expected is not None and expected != stored:
            mismatches.append("recorded figure declaration differs from the expected declaration")

    verified = None
    if raw is not None and table is not None and table_provenance_raw is not None:
        verified = _verified_table(raw, table, table_provenance_raw, mismatches, issues)
    if verified is not None and stored is not None:
        try:
            derived_figure, derived = _figure(stored, table, result["table_sha256"], verified,
                                              result["table_provenance_sha256"])
        except _Incomplete as exc:
            issues.extend(f"figure rederivation: {issue}" for issue in exc.args)
        else:
            result["points"] = len(derived["points"])
            if figure is not None and derived_figure != figure:
                mismatches.append(f"{FIGURE_FILE} differs from the figure rederived from the table")
            differences: list[str] = []
            _differences(provenance, derived, "provenance", differences)
            mismatches.extend(differences)

    if mismatches:
        result["status"] = "mismatch"
    elif not issues:
        result["status"] = "verified"
    return result

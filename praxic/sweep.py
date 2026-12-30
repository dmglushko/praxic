"""One row per declared operation, including results that have never run."""

import json
import re
from decimal import Decimal, InvalidOperation

from .store import Error, argument


def _cell(study, name, *, value=False):
    """Leave long and binary contents behind a name. Never load a large file for a preview."""
    row = study.data(name)
    if row["path"]:
        if not value:
            return "@" + name if (study.root / row["path"]).is_file() else None
        try:
            with (study.root / row["path"]).open("rb") as source:
                data = source.read(81)
        except FileNotFoundError:
            return None
    else:
        key = row["content"] or study.digest_of(row)
        if key is None or not study.blobs.has(key):
            return None
        if study.blobs.path(key).stat().st_size > 80:
            return "@" + name
        data = study.blobs.read(key)
        if row["kind"] == "claim" and row["lean"]:
            data += b"\n" + row["lean"].encode()
    if len(data) <= 80:
        try:
            text = argument(data, name) if value else data.decode()
            if all(c.isprintable() or c in "\r\n" for c in text):
                return text
        except (Error, UnicodeDecodeError):
            pass
    return "@" + name


def _field(doc, pointer, name):
    try:
        for part in pointer.split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(doc, list):
                if not re.fullmatch("0|[1-9][0-9]*", part):
                    raise ValueError
                doc = doc[int(part)]
            else:
                doc = doc[part]
        return doc
    except (ValueError, KeyError, TypeError, IndexError):
        raise Error(f"No JSON field {pointer!r} in {name!r}") from None


class _Number(Decimal):
    """Keep the original JSON spelling, including trailing zeros and exponent notation."""

    def __new__(cls, token):
        number = super().__new__(cls, token)
        number.token = token
        return number

    def __str__(self):
        return self.token


def _integer(token):
    try:
        return int(token) if token != "-0" else _Number(token)
    except ValueError:  # Python's limit on decimal digits in an int
        return _Number(token)


def json_text(value):
    """Write only numbers validated by the JSON parser verbatim. Escape strings as usual."""
    if isinstance(value, _Number):
        return value.token
    if isinstance(value, list):
        return "[" + ",".join(map(json_text, value)) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + json_text(v) for k, v in value.items()) + "}"
    return json.dumps(value, allow_nan=False)


def table(study, template, *, state, inputs, name, fields):
    spec = study.template_spec(template)
    pointers = {}
    for field in fields:
        port, mark, path = field.partition(":/")
        if not mark or port not in spec["outputs"]:
            raise Error(f"Expected OUTPUT:/pointer for {template!r}, got {field!r}. "
                        f"Outputs: {', '.join(spec['outputs'])}")
        if re.search("~(?![01])", path):
            raise Error(f"Invalid JSON pointer in {field!r}. Escape ~ as ~0 and / as ~1")
        pointers.setdefault(port, {})[field] = "/" + path
    report = {}
    _, ops, states = study._select(template, state, inputs, name, table=True, report=report)
    # A folder can have different members in every operation.
    ports = dict.fromkeys(p for op in ops for p in op["inputs"]) or spec["inputs"]
    columns = ["operation", *("in." + p for p in ports)]
    pending = report.get("pending", {})
    if pending:
        columns.append("pending")
    outcomes = {op: state for key, state in (("failures", "failed"), ("blocked", "blocked"))
                for op in report.get(key, {})}
    if outcomes:
        columns.append("last_outcome")
    for p in spec["outputs"]:
        columns.extend(["out." + p, "state." + p, *pointers.get(p, {})])
    rows, warnings = [], report.get("warnings", [])
    for op in ops:
        row = dict.fromkeys(columns)
        row["operation"] = op["name"]
        if pending:
            row["pending"] = pending.get(op["name"], {}).get("state")
        if outcomes:
            row["last_outcome"] = outcomes.get(op["name"])
        for p, source in op["inputs"].items():
            row["in." + p] = _cell(study, source, value=spec["inputs"].get(p) == "value")
        for p, result in op["outputs"].items():
            row["state." + p] = states[result]["state"]
            if p not in pointers:
                row["out." + p] = _cell(study, result)
                continue
            run = study.run_of(result)
            if not run or not study.blobs.has(run["digest"]):
                continue
            row["out." + p] = "@" + result
            data = study.read(result)
            invalid = set()
            try:
                # set.add returns None, leaving other fields of the same result available.
                doc = json.loads(data, parse_int=_integer, parse_float=_Number, parse_constant=invalid.add)
            except (ValueError, InvalidOperation, RecursionError) as exc:
                raise Error(f"{result!r} is not JSON Praxic can read: {exc}") from None
            if invalid:
                tokens = ", ".join(sorted(invalid))
                warnings.append(f"{result!r} contains non-JSON numbers ({tokens}). Shown as null or empty.")
            for field, pointer in pointers[p].items():
                row[field] = _field(doc, pointer, result)
        rows.append(row)
    return {"columns": columns, "rows": rows, **({"warnings": warnings} if warnings else {})}

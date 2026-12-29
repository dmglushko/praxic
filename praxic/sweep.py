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


def _invalid_constant(token):
    raise ValueError(f"{token} is not a JSON number")


def _numbers(value, name):
    """Allow a float only if printing it preserves the decimal in the result."""
    if isinstance(value, Decimal):
        number = float(value)
        if Decimal(str(number)) != value:
            raise Error(f"Cannot show {value} from {name!r} without changing it. Read the result directly")
        return number
    if isinstance(value, list):
        return [_numbers(item, name) for item in value]
    if isinstance(value, dict):
        return {key: _numbers(item, name) for key, item in value.items()}
    return value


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
    _, ops, states = study._select(template, state, inputs, name, table=True)
    # A folder can have different members in every operation.
    ports = dict.fromkeys(p for op in ops for p in op["inputs"]) or spec["inputs"]
    columns = ["operation", *("in." + p for p in ports)]
    for p in spec["outputs"]:
        columns.extend(["out." + p, "state." + p, *pointers.get(p, {})])
    rows = []
    for op in ops:
        row = dict.fromkeys(columns)
        row["operation"] = op["name"]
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
            try:
                doc = json.loads(data, parse_float=Decimal, parse_constant=_invalid_constant)
                for field, pointer in pointers[p].items():
                    row[field] = _numbers(_field(doc, pointer, result), result)
            except Error:
                raise
            except (ValueError, InvalidOperation, RecursionError) as exc:
                raise Error(f"{result!r} is not JSON Praxic can read: {exc}") from None
        rows.append(row)
    return {"columns": columns, "rows": rows}

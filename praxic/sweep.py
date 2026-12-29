"""One row per declared operation, including results that have never run."""

import json

from .store import Error, argument


def _cell(study, name, *, value=False):
    """Leave long and binary contents behind a name. Never load a large file for a preview."""
    row = study.data(name)
    if row["path"]:
        if not value:
            return "@" + name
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
    if len(data) <= 80:
        try:
            text = argument(data, name) if value else data.decode()
            if text.rstrip("\r\n").isprintable():
                return text
        except (Error, UnicodeDecodeError):
            pass
    return "@" + name


def _field(doc, pointer, name):
    try:
        for part in pointer.split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(doc, list):
                if not part.isdecimal():
                    raise ValueError
                doc = doc[int(part)]
            else:
                doc = doc[part]
        return doc
    except (ValueError, KeyError, TypeError, IndexError):
        raise Error(f"No JSON field {pointer!r} in {name!r}") from None


def table(study, template, *, state, inputs, name, fields):
    spec = study.template_spec(template)
    pointers = {}
    for field in fields:
        port, mark, path = field.partition(":/")
        if not mark or port not in spec["outputs"]:
            raise Error(f"Expected OUTPUT:/pointer for {template!r}, got {field!r}. "
                        f"Outputs: {', '.join(spec['outputs'])}")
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
            row["out." + p] = "@" + result
            run = study.run_of(result)
            if not run or not study.blobs.has(run["digest"]):
                continue
            data = study.read(result)
            try:
                doc = json.loads(data)
            except ValueError:
                raise Error(f"{result!r} is not JSON") from None
            for field, pointer in pointers[p].items():
                row[field] = _field(doc, pointer, result)
        rows.append(row)
    return {"columns": columns, "rows": rows}

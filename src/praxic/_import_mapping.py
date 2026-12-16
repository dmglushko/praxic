"""Compile a reviewed mapping to v1 declarations and data for the adapter."""

import inspect
import json
import re
import shlex
from pathlib import Path

from ._import_config import pointer
from ._import_suggest import configuration, programs, relative, signature
from .cache import _validate_ext
from .modules import _NAME_RE


def _declare(group, name, **spec):
    if not isinstance(name, str) or not name or name in group:
        raise ValueError(f"Missing or duplicate name {name!r}")
    group[name] = spec


def _scratch(path, paths):
    path = relative(path)
    if path.split("/")[0] == ".inputs":
        raise ValueError("The .inputs directory is reserved")
    for other in paths:
        if path == other or path.startswith(other + "/") or other.startswith(path + "/"):
            raise ValueError(f"Conflicting scratch paths {path!r} and {other!r}")
    paths.add(path)
    return path


def _targets(files, plan):
    commands = plan["commands"]
    expected = {}
    if plan["kind"] == "cli" and not plan["source"] and not plan["function"]:
        for i, (_, start) in enumerate(programs(files, commands)):
            for j in range(start, len(commands[i])):
                expected["arg", (i, j)] = commands[i][j]
    elif plan["kind"] == "python" and commands == [] and plan["function"]:
        _, _, _, sig = signature(files, relative(plan["source"]), plan["function"])
        for key, param in sig.parameters.items():
            expected["python", key] = param
    else:
        raise ValueError("Choose either CLI commands or a Python function")
    for key in configuration(files, plan["config"]):
        expected["config", key] = None
    return expected


def _check_targets(files, plan):
    expected = _targets(files, plan)
    order = [key for (target, key), param in expected.items()
             if target == "python" and param.kind == inspect.Parameter.POSITIONAL_ONLY]
    env, positional = set(), []
    skipped = False
    for row in plan["rows"]:
        target, key = row["target"], row["key"]
        if not isinstance(key, str):
            raise ValueError("Expected text for mapping key")
        if target == "env":
            if not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*", key) or key in env:
                raise ValueError(f"Invalid or duplicate environment name {key!r}")
            env.add(key)
            continue
        if target == "arg":
            key = row["command"], row["index"]
            if any(type(n) != int for n in key):
                raise ValueError("Expected integer command and argument indices")
        if (target, key) not in expected:
            raise ValueError(f"Unknown or duplicate {target} target {key!r}")
        original = expected.pop((target, key))
        if target == "arg":
            prefix = row["prefix"]
            if not isinstance(prefix, str) or prefix and (not original.startswith(prefix) or not prefix.endswith("=")):
                raise ValueError(f"Invalid flag prefix {prefix!r}")
        if target == "python":
            if row["role"] == "default" and original.default is inspect.Parameter.empty:
                raise ValueError(f"{key} has no default")
            if original.kind == inspect.Parameter.POSITIONAL_ONLY:
                if row["role"] == "default":
                    skipped = True
                elif skipped or key != order[len(positional)]:
                    raise ValueError("Supply positional-only arguments in order without gaps")
                else:
                    positional.append(key)
    if expected:
        raise ValueError(f"Missing mappings for {list(expected)}")
    plan["positional"] = positional


def _results(plan, outputs, metrics):
    primary = "stdout" if plan["commands"] else "return"
    result = plan["result"]
    mode, name = result["mode"], result["name"]
    sources = set(outputs)
    if sources.intersection({"return", "stdout"}):
        raise ValueError("Choose a file port name other than return or stdout")
    if mode == "stdout" and primary == "stdout":
        _declare(outputs, name, type=result["type"], ext=result["ext"])
    elif mode == "metric" or mode == primary == "return":
        _declare(outputs, name, type="json", ext=".json")
        if mode == "metric":
            _declare(metrics, name, label=name)
    elif mode != "none":
        raise ValueError(f"Invalid {primary} mode {mode!r}")
    for item in plan["metrics"]:
        if item["source"] not in sources | {primary} or not isinstance(item["key"], str):
            raise ValueError("Choose a metric source and JSON pointer")
        pointer(item["key"])
        _declare(metrics, item["name"], label=item["name"])


def compile_mapping(files, plan, *, linked=False):
    if not _NAME_RE.fullmatch(plan["operation"]):
        raise ValueError("Use a lowercase operation identifier such as solve")
    if not all(isinstance(plan[key], list) for key in ("code", "rows", "metrics")):
        raise ValueError("Expected lists of code files, mapping rows and metrics")
    config = plan["config"]
    scratch = set()
    if config:
        plan["config"] = config = _scratch(config, scratch)
    _check_targets(files, plan)
    for path in plan["code"]:
        files.add(relative(path))
    inputs, outputs, settings, metrics, examples = {}, {}, {}, {}, {}
    for row in plan["rows"]:
        target, role, name, value = row["target"], row["role"], row["name"], row["value"]
        if isinstance(value, (list, dict)) or isinstance(value, str) and "\x00" in value:
            raise ValueError(f"Expected a scalar value for {row['key']}")
        if row.get("in_place"):
            if not linked or role != "input" or row["decode"] != "path" or row["in_place"] is not True:
                raise ValueError("in_place requires a linked file path input")
            _declare(outputs, name, type=row["format"], ext=row["ext"])
        if role == "setting":
            if value is None:
                raise ValueError("Settings need a non-null default")
            _declare(settings, name, type=row["type"], default=value)
        elif role == "input":
            if row["decode"] not in ("path", "json") or row["decode"] == "json" and target != "python":
                raise ValueError("Only Python arguments accept decoded JSON")
            _validate_ext(row["ext"])
            _declare(inputs, name, type=row["format"])
            if value != "":
                examples[name] = relative(value)
                files.example(examples[name])
        elif role == "output":
            row["value"] = _scratch(value, scratch)
            _declare(outputs, name, type=row["format"], ext=row["ext"])
        elif role == "config":
            if not config or target == "config":
                raise ValueError("Map the template path to an argument or environment variable")
        elif role == "fixed":
            nullable = target == "python" or (
                target == "config" and Path(config).suffix.lower() in (".json", ".yaml", ".yml")
            )
            if value is None and not nullable:
                raise ValueError(f"Null is unsupported for {row['key']}")
        elif role != "default" or target != "python":
            raise ValueError(f"Unsupported role {role!r} for {target!r}")
    _results(plan, outputs, metrics)
    plan["settings"] = list(settings)
    requires = {".yaml": ["PyYAML>=6,<7"], ".yml": ["PyYAML>=6,<7"],
                ".toml": ["tomli-w>=1,<2"]}.get(Path(config).suffix.lower(), [])
    manifest = dict(praxic_module=1, name=plan["name"], version="1.0.0", runtime="python",
                    entry="adapter.py", requires=requires, inputs=inputs, outputs=outputs,
                    settings=settings, metrics=metrics)
    manifest["x-operation"] = plan["operation"]
    return manifest, examples


def runtime_plan(plan):
    """Keep authoring paths and unused example values out of the computation key."""
    data = {key: plan[key] for key in ("source", "function", "config", "positional", "settings",
                                       "metrics", "result")}
    commands = [cmd.copy() for cmd in plan["commands"]]
    rows = []
    for item in plan["rows"]:
        row = item.copy()
        if row["role"] not in ("fixed", "output"):
            row["value"] = None
        if row["target"] == "arg":
            commands[row["command"]][row["index"]] = None
        rows.append(row)
    return dict(data, commands=commands, rows=rows)


def invocation(plan):
    lines, args = [], []
    commands = [command.copy() for command in plan["commands"]]
    for row in plan["rows"]:
        role, key, name = row["role"], row["key"], row["name"]
        if role == "default":
            continue
        if role == "fixed":
            value = json.dumps(row["value"]) if row["target"] in ("python", "config") else str(row["value"])
        elif role == "config":
            value = plan["config"]
        elif role == "output":
            value = row["value"]
        elif role == "input" and row["decode"] == "json":
            value = f"json({{{name}}})"
        else:
            value = "{" + name + "}"
        if row["target"] == "arg":
            commands[row["command"]][row["index"]] = row["prefix"] + value
        elif row["target"] == "python":
            args.append(value if key in plan["positional"] else f"{key}={value}")
        else:
            lines.append(f"{row['target']} {key} = {value}")
    if commands:
        lines.extend(shlex.join(c) for c in commands)
    else:
        lines.append(f"{plan['source']}: {plan['function']}({', '.join(args)})")
    result = plan["result"]
    if result["mode"] != "none":
        lines.append(f"{result['mode']} → {result['name']}")
    for item in plan["metrics"]:
        lines.append(f"{item['source']}{item['key']} → metric {item['name']}")
    return lines

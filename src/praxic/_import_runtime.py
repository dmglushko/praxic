"""Standalone adapter copied into an imported module. Runs only as a trusted stage."""

import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from ._import_config import child, pointer, read_config, render_config, unique
else:
    from _import_config import child, pointer, read_config, render_config, unique


def text(value):
    return str(value).lower() if isinstance(value, bool) else str(value)


def metric(value, key):
    for part in pointer(key):
        value = value[child(value, part)]
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"Expected a finite numeric metric at {key!r}")
    return value


def invoke(plan, root, values, stdout):
    if plan["commands"]:
        commands = plan["commands"]
        for row, value in values:
            if row["target"] == "arg":
                commands[row["command"]][row["index"]] = row["prefix"] + text(value)
        for index, command in enumerate(commands):
            if command[0] in ("python", "python3"):
                argv = [sys.executable, "-B", str(root / command[1]), *command[2:]]
            else:
                argv = [str(root / command[0]), *command[1:]]
            capture = stdout if index == len(commands) - 1 else subprocess.DEVNULL
            subprocess.run(argv, check=True, stdout=capture)
        return None

    source = root / plan["source"]
    sys.path[:0] = [str(source.parent), str(root)]
    spec = importlib.util.spec_from_file_location(source.stem, source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    args, kwargs = [], {}
    for row, value in values:
        if row["target"] == "python":
            if row["key"] in plan["positional"]:
                args.append(value)
            else:
                kwargs[row["key"]] = value
    return getattr(module, plan["function"])(*args, **kwargs)


def run(plan, root, flags):
    def flag(role, name):
        return flags[f"{role}.{name}" if plan.get("qualified") else name]

    config = plan["config"]
    if config:
        template = read_config(root / config, (root / config).read_text(encoding="utf-8"))
    values, outputs = [], {}
    for row in plan["rows"]:
        role, name, value = row["role"], row["name"], row["value"]
        if role == "default":
            continue
        if role == "setting":
            value = flag(role, name) if row["type"] == "str" else json.loads(flag(role, name))
        elif role == "input":
            if row["decode"] == "json":
                value = json.loads(flag(role, name).read_bytes(), object_pairs_hook=unique)
            else:
                value = ".inputs/" + name + row["ext"]
                Path(".inputs").mkdir(exist_ok=True)
                shutil.copyfile(flag(role, name), value)
                if row.get("in_place"):
                    outputs[name] = Path(value)
        elif role == "output":
            Path(value).parent.mkdir(parents=True, exist_ok=True)
            outputs[name] = Path(value)
        elif role == "config":
            value = config
        target, key = row["target"], row["key"]
        if target == "env":
            os.environ[key] = text(value)
        elif target == "config":
            *parts, last = pointer(key)
            parent = template
            for part in parts:
                parent = parent[child(parent, part)]
            parent[child(parent, last)] = text(value) if config.lower().endswith(".ini") else value
        else:
            values.append((row, value))
    if config:
        path = Path(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_config(path, template), encoding="utf-8")

    work = Path.cwd()
    mode, name = plan["result"]["mode"], plan["result"]["name"]
    with tempfile.TemporaryFile() as stdout:
        result = invoke(plan, root, values, stdout)
        os.chdir(work)
        if mode == "stdout":
            stdout.seek(0)
            with flag("output", name).open("wb") as stream:
                shutil.copyfileobj(stdout, stream)
        if plan["commands"] and (mode == "metric" or any(m["source"] == "stdout" for m in plan["metrics"])):
            stdout.seek(0)
            result = json.load(stdout, object_pairs_hook=unique)
    for port, path in outputs.items():
        if path.resolve() != Path.cwd() / path or not path.is_file():
            raise ValueError(f"Expected a regular output file in the work directory: {path}")
        shutil.copyfile(path, flag("output", port))
    if mode in ("return", "metric"):
        if mode == "metric":
            result = metric(result, "")
        flag("output", name).write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
    info = {}
    if mode == "metric":
        info[name] = result
    for item in plan["metrics"]:
        source = item["source"]
        if source in ("return", "stdout"):
            data = result
        else:
            data = json.loads(flag("output", source).read_bytes(), object_pairs_hook=unique)
        info[item["name"]] = metric(data, item["key"])
    if info:
        flags["info"].write_text(json.dumps(info, allow_nan=False), encoding="utf-8")


def main():
    directory = Path(__file__).resolve().parent
    plan = json.loads((directory / "mapping.json").read_bytes())
    # v1 passes flag/value pairs, including literal values beginning with '-'.
    flags = dict(zip((key[2:] for key in sys.argv[1::2]), sys.argv[2::2], strict=True))
    settings = {f"setting.{n}" if plan.get("qualified") else n for n in plan["settings"]}
    for name in flags.keys() - settings:
        flags[name] = Path(flags[name]).absolute()
    original = Path.cwd()
    with tempfile.TemporaryDirectory() as work:
        try:
            os.chdir(work)
            run(plan, directory / "snapshot", flags)
        finally:
            os.chdir(original)


if __name__ == "__main__":
    main()

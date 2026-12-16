"""Static import suggestions. Never import project code or ask programs for help."""

import ast
import inspect
import json
import re
import shlex
from pathlib import Path

from ._import_config import leaves, pointer, read_config, render_config

WARNINGS = [
    "Suggestions are guesses. Check every argument, type, default and file direction before creating.",
    "Only listed files are copied. Include local helpers in Code. External packages and inherited "
    "environment variables are not tracked.",
    "Runs execute trusted code without a sandbox. Fixed values and environment overrides are saved in "
    "the module. Do not enter secrets.",
]


def relative(value):
    if not isinstance(value, str) or not value.strip() or any(c in value for c in ("\x00", "\\", ":")):
        raise ValueError("Expected a project-relative path")
    value = value.removeprefix("./")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError(f"Expected a relative path without empty or dot components: {value!r}")
    return value


def programs(files, commands):
    if not isinstance(commands, list) or not commands:
        raise ValueError("Enter a command, one per line")
    for command in commands:
        if not isinstance(command, list) or not command or not all(isinstance(s, str) for s in command):
            raise ValueError("Expected a list of argument strings per command")
        if any(s in ("|", "||", "&&", ";", "&", ">", ">>", "<") for s in command):
            raise ValueError("Shell operators are unsupported. Enter one command per line.")
        python = command[0] in ("python", "python3")
        if python and (len(command) < 2 or not command[1].endswith(".py")):
            raise ValueError("Use python followed by a project-relative .py script")
        path = relative(command[int(python)])
        files.add(path, executable=not python)
        yield path, 2 if python else 1


def signature(files, source, function):
    if not source.endswith(".py"):
        raise ValueError("Choose a project Python file ending in .py")
    tree = ast.parse(files.add(source), filename=source)
    defs = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if not defs:
        raise ValueError("No top-level synchronous function found")
    functions = [node.name for node in defs]
    if not function:
        function = next((name for name in functions if not name.startswith("_")), functions[0])
    if functions.count(function) != 1:
        raise ValueError(f"Choose one unambiguous function from {', '.join(functions)}")
    args = defs[functions.index(function)].args
    if args.vararg or args.kwarg:
        raise ValueError("Use a function with explicit parameters instead of *args or **kwargs")
    param = inspect.Parameter
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults + args.kw_defaults
    params = []
    for arg, default in zip(positional + args.kwonlyargs, defaults, strict=True):
        kind = (param.POSITIONAL_ONLY if arg in args.posonlyargs else
                param.KEYWORD_ONLY if arg in args.kwonlyargs else param.POSITIONAL_OR_KEYWORD)
        params.append(param(arg.arg, kind, default=param.empty if default is None else default))
    return functions, function, f"{function}({ast.unparse(args)})", inspect.Signature(params)


def example_call(example):
    call = ast.parse(example.strip(), mode="eval").body
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        raise ValueError("Enter a simple example call such as solve(system, tol=1e-6)")
    return call


def example_args(call, function, sig):
    if call.func.id != function:
        raise ValueError(f"Enter an example call to {function}(...)")
    kwargs = {kw.arg: kw.value for kw in call.keywords}
    if None in kwargs or len(kwargs) != len(call.keywords):
        raise ValueError("Use unique, explicit keyword arguments")
    return sig.bind(*call.args, **kwargs).arguments


def configuration(files, config):
    if not config:
        return {}
    path = Path(config)
    obj = read_config(path, files.add(config).decode("utf-8"))
    fields = dict(leaves(obj))
    # Exercise the writer, including optional dependencies and round-trip semantics.
    rendered = read_config(path, render_config(path, obj))
    if json.dumps(rendered, sort_keys=True) != json.dumps(obj, sort_keys=True):
        raise ValueError("The configuration cannot be written back without changing its values")
    return fields


def identifier(value):
    name = re.sub("[^a-z0-9]+", "_", value.lower()).strip("_")
    if not name or not name[0].isalpha() or name == "info":
        name = "arg_" + name
    return name[:58]


def row(target, key, role, value, name, **extra):
    ext = Path(value).suffix if isinstance(value, str) else ""
    if not re.fullmatch(r"\.[a-zA-Z0-9]+", ext):
        ext = ".bin"
    return dict(target=target, key=key, role=role, value=value, name=identifier(name),
                type=type(value).__name__, format="json" if ext.lower() == ".json" else "file",
                decode="path", ext=ext, prefix="", **extra)


def parsed(value):
    try:
        number = json.loads(value)
        if type(number) in (float, int, bool):
            return number
    except ValueError:
        pass
    return value


def cli_rows(files, commands, config, *, previous=None):
    outputs = set()
    rows = []
    programs_info = list(programs(files, commands))
    for number, (command, (_, start)) in enumerate(zip(commands, programs_info)):
        for index in range(start, len(command)):
            token = command[index]
            prev = command[index - 1]
            prefix = ""
            if token.startswith("-") and "=" in token:
                flag, token = token.split("=", 1)
                prefix = flag + "="
            elif prev.startswith("-") and "=" not in prev:
                flag = prev
            else:
                flag = ""
            label = flag or f"arg_{index}"
            role, value = "fixed", token
            scalar = parsed(token)
            if token.startswith("-") and isinstance(scalar, str) and not prefix:
                label = token
            elif token and token not in outputs:
                kind = flag.lstrip("-").lower()
                if not config and kind in ("config", "config-file", "cfg") and files.exists(token):
                    config = relative(token)
                if config and token.removeprefix("./") == config:
                    role = "config"
                elif kind in ("o", "out", "output", "solution", "result", "save", "dest", "output-file"):
                    role = "output"
                elif (kind in ("input", "system", "input-file") or files.exists(token)
                      or previous is not None and (token.removeprefix("./") in previous
                                                   or kind == "i" and isinstance(scalar, str))):
                    role = "input"
                elif not isinstance(scalar, str):
                    role, value = "setting", scalar
                elif Path(token).suffix.lower() in (".json", ".txt", ".csv", ".dat", ".npy", ".bin"):
                    role = "output"
                elif previous is not None and Path(token).suffix.lower() in (".msh", ".vtk", ".vtu"):
                    role = "output"
                if role == "output":
                    outputs.add(token)
            name = Path(token).stem if not flag and role in ("input", "output") else label
            item = row("arg", label, role, value, name, command=number, index=index)
            item["prefix"] = prefix
            rows.append(item)
    return rows, config, Path(programs_info[0][0]).stem


def python_rows(files, sig, args, config):
    for key, param in sig.parameters.items():
        node = args.get(key, param.default)
        if node is param.empty or (key in args and isinstance(node, ast.Name)):
            path = (node.id if isinstance(node, ast.Name) else key) + ".json"
            item = row("python", key, "input", path if files.exists(path) else "", key)
            item.update(decode="json", format="json", ext=".json")
            yield item
            continue
        try:
            value = ast.literal_eval(node)
            if type(value) not in (int, float, str, bool):
                raise ValueError
        except (ValueError, TypeError):
            if key in args:
                raise ValueError(f"Use a scalar literal or input name for {key}") from None
            yield row("python", key, "default", "", key)
            continue
        role = "setting"
        if isinstance(value, str) and config and value.removeprefix("./") == config:
            role = "config"
        elif isinstance(value, str) and files.exists(value):
            role = "input"
        elif key.lower() in ("out", "output", "output_path") and isinstance(value, str):
            role = "output"
        item = row("python", key, role, value, key)
        if role == "input" and item["format"] == "json" and not key.endswith(("_path", "_file")):
            item["decode"] = "json"
        yield item


def suggest(files, body, *, previous=None):
    kind = body["kind"]
    config = relative(body["config"]) if body.get("config") else ""
    commands, functions = [], []
    source = function = display = ""
    if kind == "cli":
        commands = [shlex.split(line) for line in body["command"].splitlines() if line.strip()]
        rows, config, name = cli_rows(files, commands, config, previous=previous)
    elif kind == "python":
        source = relative(body["source"])
        example = body.get("example", "").strip()
        call = example_call(example) if example else None
        selected = body.get("function") or (call.func.id if call else None)
        functions, function, display, sig = signature(files, source, selected)
        args = example_args(call, function, sig) if call else {}
        rows = list(python_rows(files, sig, args, config))
        name = function
    else:
        raise ValueError("Choose cli or python")
    for key, value in configuration(files, config).items():
        rows.append(row("config", key, "setting", value, "_".join(pointer(key))))
    for key, value in body.get("env", {}).items():
        rows.append(row("env", key, "fixed", value, key))
    used = set()
    for item in rows:
        if type(item["value"]) is int and abs(item["value"]) >= 2**53:
            raise ValueError(f"{item['key']} exceeds the browser's safe integer range")
        if item["role"] in ("setting", "input", "output"):
            base = item["name"]
            n = 1
            while item["name"] in used:
                n += 1
                item["name"] = f"{base}_{n}"
            used.add(item["name"])
    code = body.get("code", [])
    if not isinstance(code, list):
        raise ValueError("Expected a list of extra code paths")
    for path in code:
        files.add(relative(path))
    name = identifier(name)
    mode = "return" if kind == "python" else "stdout"
    if any(item["role"] == "output" for item in rows):
        mode = "none"
    result = dict(name="result" if "result" not in used else "returned", mode=mode,
                  type="json" if kind == "python" else "file", ext=".json" if kind == "python" else ".txt")
    draft = dict(kind=kind, source=source, function=function, commands=commands, config=config, code=code,
                 rows=rows, result=result, metrics=[], name=name, operation=name, path=f"modules/{name}")
    return dict(draft=draft, functions=functions, signature=display, warnings=WARNINGS)

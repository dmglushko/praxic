"""`praxic module init|inspect|validate|check-env|run|pack|install`: researcher modules from the command line."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from ._cli_parser import ArgumentParser
from .config import load_config
from .modules import (
    Module,
    ModuleError,
    check_module_env,
    init_module,
    inspect_module,
    install_module,
    load_module,
    pack_module,
    run_module,
    validate_module,
)


def register(sub: Any) -> None:
    """Add the `module` command and its subcommands to an argparse subparsers object."""
    module_p = sub.add_parser("module", help="Create, check, run, pack and install researcher modules")
    msub = module_p.add_subparsers(dest="module_cmd", required=True)

    init_p = msub.add_parser("init", help="Write a runnable starter module into a new folder")
    init_p.add_argument("directory", type=Path, help="New or empty folder for the module")
    init_p.add_argument("--name", default=None, help="Module name (default: from the folder name)")

    inspect_p = msub.add_parser("inspect", help="Describe a module folder or pack without running its code")
    inspect_p.add_argument("path", type=Path, help="Module folder, its module.json, or a pack archive")

    validate_p = msub.add_parser("validate", help="Check a module folder or pack without running its code")
    validate_p.add_argument("path", type=Path, help="Module folder, its module.json, or a pack archive")

    check_p = msub.add_parser("check-env", help="Check Python distribution pins without running module code")
    check_p.add_argument("path", type=Path, help="Module folder, its module.json, or a pack archive")

    run_p = msub.add_parser("run", help="Run a module once as a cached stage")
    run_p.add_argument("path", type=Path, help="Module folder or its module.json")
    run_p.add_argument("--input", action="append", default=[], metavar="NAME=PATH",
                       help="Input file; repeat the same NAME for an input that takes several files")
    run_p.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="Setting value")
    run_p.add_argument("--copy-to", type=Path, default=None, metavar="DIR",
                       help="Also copy each output to DIR/<name><ext> (never overwrites)")
    run_p.add_argument("--cache-dir", "--cache", default=None, help="Cache directory (default: PRAXIC_CACHE_DIR or .praxic_cache)")
    mode = run_p.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="Run again and replace the cached result")
    mode.add_argument("--require-cached", action="store_true", help="Fail instead of running on a cache miss")

    pack_p = msub.add_parser("pack", help="Write the module's declared files to a portable zip with SHA-256 index")
    pack_p.add_argument("path", type=Path, help="Module folder or its module.json")
    pack_p.add_argument("-o", "--output", type=Path, default=None,
                        help="Archive to create (default: ./<name>-<version>.praxic.zip); never overwritten")

    install_p = msub.add_parser("install", help="Verify a pack and unpack it into a new folder (runs nothing)")
    install_p.add_argument("archive", type=Path, help="Pack archive made by `praxic module pack`")
    install_p.add_argument("destination", type=Path, help="New folder to create for the module")
    install_p.add_argument("--sha256", default=None, help="Expected SHA-256 of the archive")

    for parser in (init_p, inspect_p, validate_p, check_p, run_p, pack_p, install_p):
        parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")


def dispatch(args: argparse.Namespace) -> int:
    """Run the parsed `module` subcommand. Returns 0 on success, 1 for an invalid module, 2 on error."""
    try:
        return _COMMANDS[args.module_cmd](args)
    except (ModuleError, OSError, ValueError, RuntimeError) as exc:
        problems = exc.problems if isinstance(exc, ModuleError) else [str(exc)]
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc), "problems": problems}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(prog="praxic")
    register(parser.add_subparsers(dest="command", required=True))
    return dispatch(parser.parse_args(argv))


def _emit(args: argparse.Namespace, data: dict[str, Any], lines: list[str]) -> None:
    if args.json:
        print(json.dumps(data, indent=2, allow_nan=False))
    else:
        print("\n".join(lines))


def _init(args: argparse.Namespace) -> int:
    module = init_module(args.directory, name=args.name)
    example = module.root / "example.csv"
    _emit(args, {"status": "ok", "module": module.to_dict(), "example_input": str(example)}, [
        f"Created module {module.label} in {module.root}",
        f"Try it:  praxic module run {args.directory} --input values={example}",
        f"Then edit {module.entry} and module.json; `praxic module validate {args.directory}` checks it.",
    ])
    return 0


def _inspect(args: argparse.Namespace) -> int:
    info = inspect_module(args.path)
    lines = [f"{info['name']} {info['version']}" + (f"  [{info['category']}]" if info["category"] else "")]
    if info["description"]:
        lines.append(f"  {info['description']}")
    lines.append(f"  runs   {info['runtime']} {info['entry']}" + (f" (+ {', '.join(info['code'])})" if info["code"] else ""))
    for port in info["inputs"]:
        flags = ", ".join(f for f in ("optional", "multiple") if port[f])
        lines.append(f"  input  {port['name']}: {port['type']}" + (f" ({flags})" if flags else ""))
    for port in info["outputs"]:
        lines.append(f"  output {port['name']}: {port['type']} ({port['ext']})")
    for s in info["settings"]:
        detail = "required" if s["required"] else f"default {json.dumps(s['default'])}"
        if s["choices"] is not None:
            detail += f", one of {', '.join(json.dumps(c) for c in s['choices'])}"
        if s["min"] is not None or s["max"] is not None:
            detail += f", range [{'' if s['min'] is None else s['min']}, {'' if s['max'] is None else s['max']}]"
        lines.append(f"  set    {s['name']}: {s['type']} ({detail})")
    for m in info["metrics"]:
        unit = f" [{m['unit']}]" if m["unit"] else ""
        lines.append(f"  metric {m['name']}: {m['label']}{unit}" + (f", {m['direction']}" if m["direction"] else ""))
    if info["requires"]:
        lines.append(f"  needs  {', '.join(info['requires'])} (not installed by Praxic)")
    for name, version in info.get("python_lock", {}).items():
        lines.append(f"  locked {name}=={version}")
    if info["resources"]:
        lines.append("  uses   " + ", ".join(f"{k}={v}" for k, v in info["resources"].items()))
    if info.get("archive_sha256"):
        lines.append(f"  pack   sha256 {info['archive_sha256']}")
    _emit(args, {"status": "ok", "module": info}, lines)
    return 0


def _validate(args: argparse.Namespace) -> int:
    problems = validate_module(args.path)
    status = "invalid" if problems else "valid"
    _emit(args, {"status": status, "problems": problems},
          [f"{status.upper()}  {args.path}", *(f"  - {p}" for p in problems)])
    return 1 if problems else 0


def _check_env(args: argparse.Namespace) -> int:
    report = check_module_env(args.path)
    lines = [f"{report['status'].upper()}  {report['python']}"]
    if not report["python_lock"]:
        lines.append("  No Python distribution pins declared.")
    for name, expected in report["python_lock"].items():
        actual = report["installed"][name] or "missing"
        lines.append(f"  {name} requires {expected}, found {actual}")
    _emit(args, report, lines)
    return 1 if report["problems"] else 0


def _run(args: argparse.Namespace) -> int:
    module = load_module(args.path)
    inputs: dict[str, Any] = {}
    for item in args.input:
        name, path = _pair(item, "--input", "NAME=PATH")
        port = module.inputs.get(name)
        if port is not None and port.multiple:
            inputs.setdefault(name, []).append(path)
        elif name in inputs:
            raise ModuleError(f"--input {name} given twice, but input '{name}' takes one file")
        else:
            inputs[name] = path
    settings: dict[str, Any] = {}
    problems: list[str] = []
    for item in args.set:
        name, text = _pair(item, "--set", "NAME=VALUE")
        spec = module.settings.get(name)
        if spec is None:
            settings[name] = text  # resolve_settings reports it with a suggestion
            continue
        try:
            settings[name] = spec.parse(text)
        except ModuleError as exc:
            problems.extend(exc.problems)
    try:
        module.check_inputs(inputs)
    except ModuleError as exc:
        problems = [*exc.problems, *problems]
    if problems:
        raise ModuleError(problems, where=module.label)
    config = load_config()
    cache = config.open_cache(args.cache_dir)
    mode = "refresh" if args.refresh else "use" if args.require_cached else config.get("cache.mode")
    outputs = run_module(module, inputs, settings, cache=cache, mode=mode, require_cached=args.require_cached,
                         cpu_limit=config.get("machine.max_cores"))
    copies = _copy_outputs(module, outputs, args.copy_to) if args.copy_to is not None else {}
    metrics = module.metrics_of(outputs) if module.metrics else {}
    data = {
        "status": "ok", "module": module.name, "version": module.version,
        "outputs": {
            name: {"path": str(art.path), "content_id": art.content_id, "cached": art.cached,
                   "type": module.outputs[name].type, "copy": copies.get(name)}
            for name, art in outputs.items()
        },
        "metrics": {name: m["value"] for name, m in metrics.items()},
    }
    hit = all(art.cached for art in outputs.values())
    lines = [f"{'HIT' if hit else 'RAN'}  {module.label}"]
    for name, art in outputs.items():
        lines.append(f"  {name}: {copies.get(name) or art.path}")
    for name, m in metrics.items():
        unit = f" {m['unit']}" if m["unit"] else ""
        lines.append(f"  {m['label']}: {m['value']}{unit}")
    _emit(args, data, lines)
    return 0


def _pack(args: argparse.Namespace) -> int:
    result = pack_module(args.path, args.output)
    _emit(args, {"status": "ok", **result}, [
        f"Packed {result['name']} {result['version']} ({len(result['files'])} files) into {result['archive']}",
        f"  sha256 {result['sha256']}",
        f"Install with:  praxic module install {result['archive']} <new folder> --sha256 {result['sha256']}",
    ])
    return 0


def _install(args: argparse.Namespace) -> int:
    module = install_module(args.archive, args.destination, sha256=args.sha256)
    _emit(args, {"status": "ok", "module": module.to_dict()}, [
        f"Installed {module.label} into {module.root}",
        *([f"  It expects {', '.join(module.requires)}; Praxic does not install them."] if module.requires else []),
        f"Inspect with:  praxic module inspect {args.destination}",
    ])
    return 0


def _pair(item: str, flag: str, shape: str) -> tuple[str, str]:
    name, sep, value = item.partition("=")
    if not sep or not name:
        raise ModuleError(f"{flag} expects {shape}, got {item!r}")
    return name, value


def _copy_outputs(module: Module, outputs: dict[str, Any], directory: Path) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    targets = {name: directory / f"{name}{module.outputs[name].ext}" for name in outputs}
    taken = [str(t) for t in targets.values() if t.exists() or t.is_symlink()]
    if taken:
        raise ModuleError(f"--copy-to would overwrite {', '.join(taken)}; choose an empty folder")
    for name, target in targets.items():
        with open(outputs[name].path, "rb") as src, open(target, "xb") as dst:
            shutil.copyfileobj(src, dst)
    return {name: str(t) for name, t in targets.items()}


_COMMANDS = {
    "init": _init,
    "inspect": _inspect,
    "validate": _validate,
    "check-env": _check_env,
    "run": _run,
    "pack": _pack,
    "install": _install,
}


if __name__ == "__main__":
    raise SystemExit(main())

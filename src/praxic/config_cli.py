"""Inspect and edit configuration files without requiring a desktop."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import (
    FIELDS, PROFILES, SCOPES, config_path, load_config, new_config, parse_setting, read_config,
    save_config, with_setting,
)
from .config_compare import preview_import


def _diff_lines(result):
    lines = ["Declared changes"]
    for key, change in result["declared"].items():
        lines.append(f"  {key}: {json.dumps(change['before'])} -> {json.dumps(change['after'])}")
    if not result["declared"]:
        lines.append("  None")
    lines.append("Effective changes" if result["effective"] else "No effective value changes")
    for key, sources in result["sources"].items():
        parts = []
        for side in ("before", "after"):
            value = (result["effective"][key][side] if key in result["effective"]
                     else result["unchanged"][key])
            label = sources[side]
            limit = result["limits"].get(key, {}).get(side)
            if limit:
                label += f", requested {json.dumps(limit['requested'])} by {limit['source']}"
            parts.append(f"{json.dumps(value)} ({label})")
        lines.append(f"  {key}: {parts[0]} -> {parts[1]}")
    lines.append(f"Confirm with --expect-diff {result['diff_sha256']}")
    return lines


def register(sub, *, desktop=True) -> None:
    if desktop:
        from .studio import studio_arguments
        studio_arguments(sub.add_parser("configure", help="Open Studio settings or a workflow"))
    config = sub.add_parser("config", help="Inspect, edit and share settings")
    actions = config.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("show", "Show effective settings and where each came from"),
        ("profiles", "List built-in profiles"),
        ("init", "Create a configuration file"),
        ("set", "Set an override, creating a file if needed"),
        ("unset", "Remove an override and inherit the default"),
        ("validate", "Validate a settings file without executing it"),
        ("export", "Write portable settings without machine details to a new file"),
        ("diff", "Preview a portable configuration before import"),
        ("import", "Read a portable configuration into this project"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("--json", action="store_true")
        if name in ("set", "init", "unset", "show"):
            action.add_argument("--scope", choices=SCOPES, default=None if name == "show" else "project")
        if name == "init":
            action.add_argument("--profile", choices=tuple(PROFILES))
        if name in ("set", "unset"):
            action.add_argument("key", metavar="FIELD", help="Example: execution.cores")
        if name == "set":
            action.add_argument("value", help="Text, a number, true, false or a JSON array of GPU IDs")
        if name in ("validate", "import", "export", "diff"):
            action.add_argument("path", type=Path)
        if name == "import":
            action.add_argument("--expect-diff", metavar="SHA256",
                                help="Require the preview from config diff to match with --replace")
            action.add_argument("--replace", action="store_true", help="Replace a valid existing project file")


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "configure":
        from .studio import open_studio
        if args.workspace:
            return open_studio(workspace=args.workspace)
        if args.study:
            return open_studio(study=args.study)
        if args.module or args.new_module:
            return open_studio(module=args.module, new_module=args.new_module)
        if args.queue or args.new_queue or args.monitor:
            return open_studio(queue=args.queue, new_queue=args.new_queue, monitor=args.monitor)
        if args.workflow or args.blank:
            return open_studio(workflow=args.workflow, blank=args.blank)
        return open_studio(scope=args.scope)
    action = args.action
    if action == "profiles":
        result = {k: dict(title=t, description=d, settings=s) for k, (t, d, s) in PROFILES.items()}
        lines = [f"{k:<14} {item['description']}" for k, item in result.items()]
    elif action == "diff":
        result, _, _ = preview_import(args.path, config_path())
        lines = _diff_lines(result)
    elif action == "show" and not args.scope:
        config = load_config()
        result = config.describe()
        lines = []
        for key in FIELDS:
            value = config.values[key]
            display = json.dumps(value, ensure_ascii=False) if value is not None else "inherit"
            lines.append(f"{key:<35} {display:<20} {config.sources[key]}")
        for key, reason in config.limits.items():
            lines.append(f"{key} requested {reason['requested']} and was limited by {reason['limit']}")
    elif action in ("validate", "show"):
        source = args.path if action == "validate" else config_path(args.scope)
        result, _ = read_config(source, scope=getattr(args, "scope", None))
        lines = [f"Valid {result['scope']} configuration  {source}"] if action == "validate" else [
            json.dumps(result, indent=2, ensure_ascii=False)]
    else:
        scope = getattr(args, "scope", "project")
        target = args.path if action == "export" else config_path(scope)
        revision = None
        if action == "init":
            data = new_config(scope, profile=args.profile)
        elif action == "export":
            data = load_config().portable()
        elif action == "import":
            if target.exists() and args.path.samefile(target):
                raise ValueError("Choose a proposal file separate from the active project configuration")
            if args.expect_diff is not None:
                if not args.replace:
                    raise ValueError("--expect-diff requires --replace")
                preview, data, revision = preview_import(args.path, target)
                if preview["diff_sha256"] != args.expect_diff:
                    raise ValueError("Configuration preview changed or invalid token. Run config diff again")
            else:
                data, _ = read_config(args.path, scope="project")
                if args.replace and target.exists():
                    _, revision = read_config(target, scope=scope)
        else:
            try:
                data, revision = read_config(target, scope=scope)
            except FileNotFoundError:
                if action != "set":
                    raise
                data = new_config(scope)
            value = parse_setting(args.key, args.value) if action == "set" else None
            if action == "set" and value is None:
                raise ValueError("Use config unset to remove a setting")
            data = with_setting(data, args.key, value)
        digest = save_config(target, data, expected_sha256=revision)
        result = {"status": "saved", "scope": data["scope"], "path": str(target), "sha256": digest}
        lines = [f"Saved {data['scope']} settings  {target}"]
    print(json.dumps(result, indent=2, allow_nan=False) if args.json else "\n".join(lines))
    return 0

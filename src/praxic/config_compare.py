"""Read-only comparison of portable project settings."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Mapping

from .config import FIELDS, _entries, config_path, read_config, resolve_config


def compare_settings(current: dict | None, proposed: dict, *, machine: dict | None = None,
                     env: Mapping[str, str] | None = None) -> dict:
    """Compare two project documents under the same machine and environment.

    Return declared and effective value changes by field, plus sources, limits
    and unchanged effective values for affected fields. None means no project
    on the current side. Pass env={} for a preview without environment overrides.
    """
    result, _ = _compare(current, proposed, machine, dict(os.environ) if env is None else env)
    return result


def _compare(current, proposed, machine, env):
    if proposed is None:
        raise ValueError("Expected a proposed project configuration")
    before = resolve_config(project=current, machine=machine, env=env)
    after = resolve_config(project=proposed, machine=machine, env=env)
    old, new = _entries(before.project), _entries(after.project)
    result = {"declared": {}, "effective": {}, "unchanged": {}, "sources": {}, "limits": {}}
    for key in FIELDS:
        if key.startswith("machine."):
            continue
        if old.get(key) != new.get(key):
            result["declared"][key] = {"before": old.get(key), "after": new.get(key)}
        if before.values[key] != after.values[key]:
            result["effective"][key] = {"before": before.values[key], "after": after.values[key]}
        sources = {"before": before.sources[key], "after": after.sources[key]}
        limits = {"before": before.limits.get(key), "after": after.limits.get(key)}
        if (key in result["declared"] or key in result["effective"]
                or sources["before"] != sources["after"] or limits["before"] != limits["after"]):
            result["sources"][key] = sources
            if key not in result["effective"]:
                result["unchanged"][key] = after.values[key]
            if any(limits.values()):
                result["limits"][key] = limits
    return result, (before, after)


def _optional(path, scope):
    try:
        return read_config(path, scope=scope)
    except FileNotFoundError:
        return None, None


def preview_import(path: Path, target: Path) -> tuple[dict, dict, str | None]:
    """Return CLI preview, validated proposal and the revision to pass to save_config."""
    env = dict(os.environ)
    proposed, proposed_sha = read_config(path, scope="project")
    current, revision = _optional(target, "project")
    machine = machine_sha = None
    if env.get("PRAXIC_NO_CONFIG") != "1":
        try:
            local = config_path("machine", env=env)
            if env.get("PRAXIC_MACHINE_CONFIG"):
                machine, machine_sha = read_config(local, scope="machine")
            else:
                machine, machine_sha = _optional(local, "machine")
        except (OSError, ValueError) as exc:
            raise ValueError("Cannot read machine settings. Check config show --scope machine") from exc
    result, settings = _compare(current, proposed, machine, env)
    # Bind the exact file bytes and both resolutions, including source-only changes.
    payload = [revision, machine_sha, proposed_sha, *(item.describe() for item in settings)]
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    result["diff_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    return result, proposed, revision

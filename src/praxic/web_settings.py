"""Project and machine settings for the browser Studio. No Qt.

The page edits the same versioned files as `praxic config`. Every write
stays inside the opened project, except the machine file in the user's
configuration directory.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .config import (
    FIELDS, PROFILES, SCOPES, _directory_env, _entries, _nest, config_path, new_config, parse_setting,
    read_config, resolve_config, save_config, validate_config,
)
from .config_compare import compare_settings
from .presets import preset_catalog

__all__ = ["request"]

TITLES = {
    "profile": {key: title for key, (title, _, _) in PROFILES.items()},
    "cache.mode": {"use": "Read and write", "refresh": "Run and replace", "off": "Bypass cache",
                   "read_only": "Read only"},
    "cache.bundle": {"link": "Link final outputs", "outputs": "Keep final outputs", "stages": "Keep all stages"},
    "machine.lock_mode": {"flock": "Local file locks", "lockfile": "Shared lock file", "none": "No locking"},
}
HELP = {
    "profile": "Bundled defaults for a kind of work.",
    "preset": "Sets the starting measurements for a new study.",
    "execution.cores": "Shared by branches and their stage processes.",
    "execution.lazy": "Schedule independent steps within each branch together.",
    "execution.repeats": "How often to measure each newly executed stage.",
    "execution.warmup": "Unmeasured steps before the first timed repetition.",
    "execution.max_branches": "A capped report counts as partial evidence.",
    "execution.continue_on_error": "Keep results from other branches if a step fails.",
    "launch.max_new_stage_executions": "Zero permits cached requests only. Repeats count together.",
    "launch.timeout_s": "Stop a trusted script after this many seconds.",
    "cache.mode": "Stage-specific policies can override this default.",
    "cache.verify_hashes": "Check the contents of cached files before reuse.",
    "cache.bundle": "Keep files with the run if the cache is later cleared.",
    "resident.cpu_mb": "Bytes held by a configured session in host memory.",
    "resident.gpu_mb": "Per-device budget for live values. No automatic transfers.",
    "resident.max_cached": "Zero releases unpinned results after their last use.",
    "replay.cores": "CPU affinity and local budget inside a replay.",
    "replay.timeout_s": "Includes starting the isolated environment.",
    "replay.memory_mb": "Include thread stacks and library mappings.",
    "replay.scratch_mb": "Limits the temporary filesystem and each file.",
    "slurm.workers": "Maximum number of workers in the array.",
    "slurm.cpus": "Cores requested for each worker task.",
    "slurm.gpus": "Zero requests a CPU-only worker.",
    "slurm.mem": "Use a Slurm size such as 8G or 512M.",
    "slurm.time": "Use hours, minutes and seconds, for example 02:00:00.",
    "machine.max_cores": "Upper bound for local runs, queues and isolated replays.",
    "machine.memory_mb": "Admission limit for queues and configured resident sessions.",
    "machine.gpu_ids": "Comma-separated visible IDs. Use [] to disable GPUs.",
    "machine.resource_pool": "Use a dedicated local directory to share CPU, memory and GPU reservations "
                             "across queues.",
    "machine.gpu_memory_mb": "Upper bound per GPU in configured resident sessions.",
    "machine.cache_dir": "Absolute path. Defaults to .praxic_cache in the working directory.",
    "machine.cache_max_gb": "Evict least recently used objects as space runs out.",
    "machine.lock_mode": "Existing caches keep their original locking method.",
    "machine.slurm_cache_dir": "Absolute path shared by all workers.",
    "machine.partition": "Scheduler partition for generated launch scripts.",
    "machine.account": "Scheduler account for generated launch scripts.",
}
PLACEHOLDERS = {
    "execution.max_branches": "All branches", "launch.max_new_stage_executions": "No limit",
    "launch.timeout_s": "No limit", "cache.mode": "Stage default", "cache.bundle": "Link final outputs",
    "machine.lock_mode": "Automatic", "machine.cache_dir": ".praxic_cache",
    "machine.max_cores": "Available cores", "machine.memory_mb": "Available memory",
    "machine.gpu_ids": "From allocation", "machine.gpu_memory_mb": "No limit",
    "machine.resource_pool": "Independent queues",
    "machine.cache_max_gb": "No limit", "slurm.mem": "e.g. 8G", "slurm.time": "e.g. 02:00:00",
}
# Each group is (title, fields, machine only). Pages without groups are drawn by the client.
PAGES = (
    ("setup", "Overview", "Choose the defaults to share with this project.", (
        ("", ("profile", "preset"), False),), ""),
    ("execution", "Execution", "Set how scripts and module workflows run on this computer.", (
        ("Local scheduling", ("machine.max_cores", "machine.memory_mb", "machine.resource_pool"), True),
        ("Run defaults", ("execution.cores", "execution.lazy", "execution.max_branches",
                          "execution.continue_on_error"), False),
        ("Measurement policy", ("execution.repeats", "execution.warmup"), False),
        ("Script launcher", ("launch.max_new_stage_executions", "launch.timeout_s"), False)),
     "Launcher limits apply to praxic run. Planning also uses the time limit."),
    ("cache", "Cache & files", "Decide when to reuse computed results and which files to keep.", (
        ("Storage on this machine", ("machine.cache_dir", "machine.cache_max_gb", "machine.lock_mode"), True),
        ("Reuse and retention", ("cache.mode", "cache.verify_hashes", "cache.bundle"), False)),
     "Bypassing a file cache can still create temporary files. Use a resident session to keep "
     "intermediates in memory."),
    ("memory", "Memory & GPU", "Keep live values in memory with explicit limits per device.", (
        ("Local limits", ("machine.memory_mb", "machine.gpu_memory_mb", "machine.gpu_ids"), True),
        ("Resident session", ("resident.cpu_mb", "resident.gpu_mb", "resident.max_cached"), False)),
     "Configured sessions count the size of live values. Leave room for device libraries, allocator "
     "pools and temporary workspaces."),
    ("replay", "Isolated replay", "Set defaults for trusted experiments run in a fresh Linux namespace.", (
        ("Resource limits", ("replay.cores", "replay.timeout_s", "replay.memory_mb", "replay.scratch_mb"),
         False),),
     "Replay needs Bubblewrap and Linux user namespaces. A replay starts with an empty cache."),
    ("slurm", "Slurm", "Prepare scripts for a worker pool. No jobs are submitted here.", (
        ("Cluster settings", ("machine.slurm_cache_dir", "machine.account", "machine.partition"), True),
        ("Worker allocation", ("slurm.workers", "slurm.cpus", "slurm.gpus", "slurm.mem", "slurm.time"), False)),
     "Run praxic slurm render from the project directory to generate scripts for review."),
    ("effective", "Effective settings",
     "See which values would apply after saving, including environment overrides.", (), ""),
    ("diagnostics", "Diagnostics", "Hardware, tools and packages seen by this project's Python.", (), ""),
    ("review", "Review", "Compare two methods with a saved protocol and write an interactive offline report.",
     (), "The report contains observed values and check results. It opens offline in a browser."),
)


def display(key, value):
    """Human text for a value. None shows what an unset field means."""
    if value is None:
        return PLACEHOLDERS.get(key, "No limit" if key.startswith("resident.") else
                                "Not set" if key.startswith(("machine.", "slurm.")) else "Script default")
    if type(value) is bool:
        return "On" if value else "Off"
    if isinstance(value, list):
        return ", ".join(value) or "[]"
    if key == "preset":
        return preset_catalog()[value]["title"]
    shown = TITLES.get(key, {}).get(value, str(value))
    unit = FIELDS[key].unit if key in FIELDS else ""
    return f"{shown} {unit}" if unit else shown


def _text(key, value):
    """Editor text that parse_setting reads back to the same value."""
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(value) if value else "[]"
    return str(value)


def _source(label):
    if label.startswith("profile:"):
        return TITLES["profile"][label.split(":", 1)[1]] + " profile"
    if label.startswith("machine."):
        return FIELDS[label].title
    return label.capitalize()


def _inside(root, path):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _target(root, text, *, new=False):
    """A path inside the project. Existing targets must not be symbolic links."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Enter a path inside the project")
    raw = Path(text.strip())
    if raw.name in ("", ".", ".."):
        raise ValueError(f"Choose a file or folder name, not {text!r}")
    path = raw if raw.is_absolute() else root / raw
    try:
        path = path.parent.resolve(strict=True) / path.name
    except FileNotFoundError:
        raise ValueError(f"Folder not found for {text}") from None
    if not _inside(root, path) or path == root:
        raise ValueError("Choose a path inside the project")
    if new:
        if path.exists() or path.is_symlink():
            raise ValueError(f"{path.relative_to(root)} already exists. Choose a new name")
    elif path.is_symlink() or not path.exists():
        raise ValueError(f"{path.relative_to(root)} not found inside the project")
    return path


class _Context:
    """Files and environment for one request. Nothing is cached between requests."""

    def __init__(self, project):
        self.root = Path(project.root).resolve()
        self.python = Path(project.python)
        self.lock = getattr(project, "lock", None)
        self.env = _directory_env(self.root)
        machine = config_path("machine", env=self.env)
        local = self.root / "praxic.json"
        chosen = config_path("project", env=self.env) if self.env.get("PRAXIC_CONFIG") else local
        if not _inside(self.root, chosen.parent.resolve() / chosen.name):
            raise ValueError("PRAXIC_CONFIG selects a file outside this project. Unset it to edit settings here.")
        self.paths = {"project": chosen, "machine": machine}
        if chosen.resolve() == machine.resolve():
            raise ValueError("Choose different files for project and machine settings.")
        self.docs, self.revisions = {}, {}
        for scope, path in self.paths.items():
            try:
                self.docs[scope], self.revisions[scope] = read_config(path, scope=scope)
            except FileNotFoundError:
                self.docs[scope], self.revisions[scope] = new_config(scope), None

    def settings(self, scope, draft, *, editing=False):
        docs = {**self.docs, scope: draft}
        # Machine defaults are previewed as a new project would see them.
        if editing and scope == "machine":
            docs["project"] = new_config()
        return resolve_config(**docs, env=self.env)

    def check(self, revisions):
        if not isinstance(revisions, dict):
            raise ValueError("Expected the revisions shown in the editor")
        for scope in SCOPES:
            if revisions.get(scope) != self.revisions[scope]:
                raise ValueError(f"{scope.capitalize()} settings changed. Reload before continuing.")


def _scope(body):
    scope = body.get("scope", "project")
    if scope not in SCOPES:
        raise ValueError("Choose project or machine settings")
    return scope


def _draft(scope, values):
    """Parse editor text field by field. Return the document and messages for invalid fields."""
    if not isinstance(values, dict):
        raise ValueError("Expected an object of settings")
    flat, errors = {}, {}
    for key, raw in values.items():
        if key not in FIELDS:
            raise ValueError(f"Unknown setting {key!r}")
        if key.startswith("machine.") and scope != "machine":
            raise ValueError(f"{key} belongs in the machine configuration")
        if raw is None:
            continue
        if not isinstance(raw, str):
            raise ValueError(f"Expected text for {key}")
        raw = raw.strip()
        if not raw:
            continue
        if key == "machine.gpu_ids" and not raw.startswith("["):
            raw = json.dumps([item.strip() for item in raw.split(",")])
        try:
            flat[key] = parse_setting(key, raw)
        except ValueError as exc:
            errors[key] = str(exc)
    return validate_config({**new_config(scope), **_nest(flat)}), errors


def _values(doc):
    return {key: _text(key, value) for key, value in _entries(doc).items()}


def _presets():
    return {slug: {"title": doc["title"], "match": list(doc["match"]),
                   "metrics": {role: {"column": metric["column"], "unit": metric["unit"],
                                      "direction": metric["direction"], "description": metric["description"]}
                               for role, metric in doc["metrics"].items()}}
            for slug, doc in preset_catalog().items()}


def _state(ctx):
    notes = []
    if ctx.env.get("PRAXIC_NO_CONFIG") == "1":
        notes.append("PRAXIC_NO_CONFIG=1 is set. Commands started from here skip both files.")
    overridden = [name for name in ("PRAXIC_PROFILE", "PRAXIC_CORES", "PRAXIC_CACHE_DIR",
                                    "PRAXIC_CACHE_MAX_GB", "PRAXIC_CACHE_LOCK_MODE") if ctx.env.get(name)]
    if overridden:
        notes.append("Environment overrides: " + ", ".join(overridden))
    fields = {}
    for key, spec in FIELDS.items():
        choices = ([] if spec.kind not in ("choice", "bool") else
                   [["true", "On"], ["false", "Off"]] if spec.kind == "bool" else
                   [[choice, display(key, choice).removesuffix(" " + spec.unit)] for choice in spec.choices])
        fields[key] = {"title": spec.title, "kind": spec.kind, "unit": spec.unit, "help": HELP.get(key, ""),
                       "choices": choices, "machine": key.startswith("machine.")}
    pages = [{"id": page, "title": title, "subtitle": subtitle, "note": note,
              "groups": [{"title": name, "fields": list(keys), "machine": local} for name, keys, local in groups]}
             for page, title, subtitle, groups, note in PAGES]
    return {
        "paths": {scope: str(path) for scope, path in ctx.paths.items()},
        "relative": {scope: str(path.relative_to(ctx.root)) if _inside(ctx.root, path) else None
                     for scope, path in ctx.paths.items()},
        "exists": {scope: ctx.revisions[scope] is not None for scope in SCOPES},
        "revisions": ctx.revisions,
        "values": {scope: _values(ctx.docs[scope]) for scope in SCOPES},
        "fields": fields, "pages": pages, "presets": _presets(), "notes": notes,
        "profiles": {key: {"title": title, "description": text, "settings": settings}
                     for key, (title, text, settings) in PROFILES.items()},
    }


def _view(ctx, body):
    scope = _scope(body)
    draft, errors = _draft(scope, body.get("values", {}))
    editing = ctx.settings(scope, draft, editing=True)
    applied = ctx.settings(scope, draft)
    flat = _entries(draft)
    fields = {}
    for key in FIELDS:
        if key in flat:
            rest = {k: v for k, v in flat.items() if k != key}
            inherited = ctx.settings(scope, validate_config({**new_config(scope), **_nest(rest)}),
                                     editing=True).values[key]
        else:
            inherited = editing.values[key]
        value, source = editing.values[key], editing.sources[key]
        limit = editing.limits.get(key)
        hint = PROFILES[value][1] if key == "profile" else HELP.get(key, "")
        if limit and limit["requested"] is not None:
            hint = f"Limited to {display(key, value)} by {_source(limit['limit'])}."
        elif source == "environment":
            hint = f"The environment currently sets this to {display(key, value)}."
        fields[key] = {"effective": display(key, value), "source": source, "inherited": display(key, inherited),
                       "hint": hint, "error": errors.get(key)}
    effective = []
    for key in FIELDS:
        limit = applied.limits.get(key)
        effective.append({"key": key, "title": FIELDS[key].title, "value": display(key, applied.values[key]),
                          "source": applied.sources[key], "local": key in flat,
                          "requested": None if not limit else display(key, limit["requested"])})
    return {"scope": scope, "errors": errors, "fields": fields, "effective": effective,
            "preset": editing.get("preset"), "profile": editing.get("profile")}


def _save(ctx, body):
    scope = _scope(body)
    draft, errors = _draft(scope, body.get("values", {}))
    if errors:
        raise ValueError("Fix the highlighted settings before saving")
    expected = body.get("expected")
    if expected != ctx.revisions[scope]:
        raise ValueError(f"{scope.capitalize()} settings changed on disk. Reload before saving.")
    if body.get("imported") is not None:
        ctx.check(body["imported"])
    digest = save_config(ctx.paths[scope], draft, expected_sha256=expected)
    return {"saved": scope, "sha256": digest, "state": _state(_Context(ctx.project))}


def _export(ctx, body):
    scope = _scope(body)
    draft, errors = _draft(scope, body.get("values", {}))
    if errors:
        raise ValueError("Fix the highlighted settings before exporting")
    target = _target(ctx.root, body.get("path"), new=True)
    if target in [p.resolve() for p in ctx.paths.values()]:
        raise ValueError("Use Save for the active configuration. Export to a new file.")
    digest = save_config(target, ctx.settings(scope, draft).portable())
    return {"path": str(target.relative_to(ctx.root)), "sha256": digest}


def _import(ctx, body):
    source = _target(ctx.root, body.get("path"))
    if ctx.paths["project"].exists() and source.samefile(ctx.paths["project"]):
        raise ValueError("Choose a different file from the active project configuration.")
    ctx.check(body.get("revisions"))
    proposed, digest = read_config(source, scope="project")
    diff = compare_settings(ctx.docs["project"], proposed, machine=ctx.docs["machine"], env=ctx.env)
    rows = []
    for key, sources in diff["sources"].items():
        values = diff["effective"].get(key)
        before, after = (values["before"], values["after"]) if values else (diff["unchanged"][key],) * 2
        declared = diff["declared"].get(key)
        bound = diff["limits"].get(key, {}).get("after")
        if bound:
            note = (f"Requested {display(key, bound['requested'])}. {_source(bound['limit'])} limits the "
                    f"effective value to {display(key, after)}.")
        else:
            note = f"Source {_source(sources['before'])} → {_source(sources['after'])}"
        rows.append({"key": key, "title": FIELDS[key].title, "before": display(key, before),
                     "after": display(key, after), "source": _source(sources["after"]), "limited": bool(bound),
                     "declared": None if not declared else [
                         "Inherit" if v is None else display(key, v) for v in (declared["before"], declared["after"])],
                     "note": note})
    return {"path": str(source.relative_to(ctx.root)), "sha256": digest, "rows": rows,
            "declared": len(diff["declared"]), "changed": len(diff["effective"]),
            "values": _values(proposed), "revisions": ctx.revisions}


def _diagnostics(ctx):
    """Ask the project's own Python first, since packages and limits belong to that runtime."""
    note = None
    try:
        result = subprocess.run([str(ctx.python), "-I", "-m", "praxic", "doctor", "--json"], cwd=ctx.root,
                                text=True, capture_output=True, timeout=120)
        if result.returncode:
            raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else
                             f"Exit {result.returncode}")
        report = json.loads(result.stdout)
        runtime = str(ctx.python)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        from .doctor import diagnose

        report = diagnose(cache_dir=ctx.settings("project", ctx.docs["project"]).cache_path())
        runtime = "Studio"
        note = f"The project Python could not run praxic doctor ({exc}). Showing Studio's own runtime."
    return {"report": report, "runtime": runtime, "note": note}


def _create(ctx, body):
    kind = body.get("kind")
    target = _target(ctx.root, body.get("name"), new=True)
    preset, profile = body.get("preset"), body.get("profile")
    catalog = preset_catalog()
    if preset not in catalog:
        raise ValueError("Choose a built-in preset")
    relative = str(target.relative_to(ctx.root))
    if kind == "project":
        if profile not in PROFILES:
            raise ValueError("Choose a built-in profile")
        from .starters import create_project

        result = create_project(target, preset=preset, profile=profile)
        return {"kind": kind, "path": relative, "files": result.get("files", []), "run": result.get("run"),
                "review": result.get("review")}
    if kind == "sample":
        from .preset_cli import _init

        _init(target, catalog[preset])
        return {"kind": kind, "path": relative, "review": {
            "source": f"{relative}/observations.csv", "protocol": f"{relative}/review.json",
            "out": f"{relative}/review.html"}}
    raise ValueError("Choose a project or sample")


def _review(ctx, body):
    from .visual_review import write_review_html

    source = _target(ctx.root, body.get("source"))
    protocol = _target(ctx.root, body.get("protocol"))
    out = _target(ctx.root, body.get("out"), new=True)
    if out.suffix.lower() not in (".html", ".htm"):
        raise ValueError("Name the report with an .html extension")
    result = write_review_html(source, protocol, out)
    return {"path": str(out.relative_to(ctx.root)), "status": result["status"],
            "baseline": result["baseline"], "candidate": result["candidate"], "cases": len(result["pairs"]),
            "issues": list(result["issues"])[:4]}


_WRITES = {"settings-save": _save, "settings-export": _export, "settings-create": _create,
           "settings-review": _review}


def request(project, action, body):
    """Handle one `settings-*` API action for a trusted project."""
    if not isinstance(body, dict):
        raise ValueError("Expected an object")
    ctx = _Context(project)
    ctx.project = project
    if action == "settings-state":
        return _state(ctx)
    if action == "settings-view":
        return _view(ctx, body)
    if action == "settings-import":
        return _import(ctx, body)
    if action == "settings-diagnostics":
        return _diagnostics(ctx)
    handler = _WRITES.get(action)
    if handler is None:
        raise ValueError("Unknown settings action")
    if ctx.lock is None:
        return handler(ctx, body)
    if not ctx.lock.acquire(blocking=False):
        raise ValueError("Another project action is in progress")
    try:
        return handler(ctx, body)
    finally:
        ctx.lock.release()

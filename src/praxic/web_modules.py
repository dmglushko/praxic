"""Module authoring actions for the loopback web Studio.

Editing, validation and packing never import or run module code. Only the
explicit `modules-run-checks` action executes a reviewed reference suite,
through the project runtime, with a time limit.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import signal
import subprocess
from pathlib import Path

from .conformance import validate_suite
from .module_draft import ModuleDraft
from .module_source import ModuleSource
from .modules import MANIFEST, init_module, load_module, pack_module

PREFIX = "modules-"
_SECTIONS = {"inputs": "Input", "outputs": "Output", "settings": "Parameter", "metrics": "Metric"}
_OUTPUT_LIMIT = 8 * 1024 * 1024


def request(project, action, body):
    """Dispatch one `modules-*` browser action for a trusted project."""
    handler = _ACTIONS.get(action.removeprefix(PREFIX)) if action.startswith(PREFIX) else None
    if handler is None:
        raise ValueError("Unknown module action")
    if not isinstance(body, dict):
        raise ValueError("Expected an object")
    if handler in _EXCLUSIVE:
        lock = getattr(project, "lock", None)
        if lock is not None and not lock.acquire(blocking=False):
            raise ValueError("Another project action is in progress")
        try:
            return handler(project, body)
        finally:
            if lock is not None:
                lock.release()
    return handler(project, body)


# ---------------------------------------------------------------- paths


def _root(project) -> Path:
    return Path(project.root).resolve(strict=True)


def _inside(project, value, *, what="path") -> Path:
    """Resolve a project-relative path without leaving the root or following links."""
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"Expected a {what} relative to the project")
    root = _root(project)
    if Path(value).is_absolute():
        raise ValueError(f"Choose a {what} relative to the project, not an absolute path")
    path = Path(os.path.normpath(root / value))
    if not path.is_relative_to(root):
        raise ValueError(f"The {what} must stay inside the project")
    probe = path
    while not os.path.lexists(probe):
        probe = probe.parent
    if probe.resolve() != probe:
        raise ValueError(f"The {what} cannot pass through a symbolic link")
    return path


def _relative(project, path: Path) -> str:
    return Path(path).relative_to(_root(project)).as_posix() or "."


def _module_root(project, body) -> Path:
    path = _inside(project, body.get("path") or ".", what="module folder")
    return path.parent if path.name == MANIFEST else path


def _new_file(project, value, suffix, what) -> Path:
    path = _inside(project, value, what=what)
    if not path.name.endswith(suffix):
        raise ValueError(f"The {what} must end with {suffix}")
    if os.path.lexists(path):
        raise ValueError(f"{_relative(project, path)} already exists. Choose a new name.")
    if not path.parent.is_dir():
        raise ValueError(f"Create the folder {_relative(project, path.parent)} first")
    return path


def _digest(*parts: bytes) -> str:
    sha = hashlib.sha256()
    for part in parts:
        sha.update(hashlib.sha256(part).digest())
    return sha.hexdigest()


# ---------------------------------------------------------------- manifest


def _rule(section, item):
    if section == "inputs":
        return " · ".join(["Optional" if item.optional else "Required", *(["Multiple"] if item.multiple else [])])
    if section == "outputs":
        return item.ext
    if section == "metrics":
        return (item.direction or "report").capitalize()
    return "Required" if item.required else "Default " + _show(item.default)


def _show(value):
    return json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value


def describe(module) -> dict:
    """A display summary of a validated module, with one row per declaration."""
    entries = []
    for section, role in _SECTIONS.items():
        for name, item in getattr(module, section).items():
            data = item.to_dict()
            data.pop("name", None)
            entries.append({
                "section": section, "role": role, "name": name,
                "kind": (item.unit or "No unit") if section == "metrics" else item.type,
                "rule": _rule(section, item), "details": data,
                "flag": f"--info → {name}" if section == "metrics" else f"--{name}",
            })
    return {"name": module.name, "label": module.label, "version": module.version,
            "category": module.category, "description": module.description, "runtime": module.runtime,
            "entry": module.entry, "code": list(module.code), "files": list(module.files),
            "resources": dict(module.resources), "manifest_sha256": module.manifest_sha256,
            "entries": entries}


def _opened(project, draft) -> dict:
    module = draft.validate()
    return {"path": _relative(project, draft.root), "manifest": draft.data,
            "sha": hashlib.sha256(draft._revision).hexdigest(), "module": describe(module)}


def _open(project, body):
    return _opened(project, ModuleDraft.open(_module_root(project, body)))


def _create(project, body):
    root = _module_root(project, body)
    if root == _root(project) and any(root.iterdir()):
        raise ValueError("Choose a new folder for the module")
    init_module(root)
    return _opened(project, ModuleDraft.open(root))


def _validate(project, body):
    draft = ModuleDraft.open(_module_root(project, body))
    if "manifest" in body:
        draft.replace(body["manifest"])
    module = draft.validate()
    if not draft.dirty:
        # The saved manifest is also checked against its declared files on disk.
        load_module(draft.root)
    return {"module": describe(module), "dirty": draft.dirty}


def _save(project, body):
    draft = ModuleDraft.open(_module_root(project, body))
    if hashlib.sha256(draft._revision).hexdigest() != body.get("sha"):
        raise ValueError("module.json changed on disk. Keep a copy of your edits and reload before saving.")
    draft.replace(body.get("manifest"))
    draft.save()
    return _opened(project, ModuleDraft.open(draft.root))


def _saved(project, body):
    """Load the module on disk and confirm it is the revision the browser shows."""
    module = load_module(_module_root(project, body))
    expected = body.get("manifest_sha256")
    if expected is not None and expected != module.manifest_sha256:
        raise ValueError("The manifest changed on disk. Reload it before continuing.")
    return module


# ---------------------------------------------------------------- sources


def _source_token(source) -> str:
    return _digest(source._manifest.raw, source._revision.raw)


def _source(project, body):
    root = _module_root(project, body)
    source = ModuleSource.open(root, body.get("name"))
    return {"name": body["name"], "text": source.text, "sha": _source_token(source),
            "python": body["name"].endswith(".py")}


def _syntax(name, text):
    try:
        compile(text, name, "exec", dont_inherit=True)
    except (ValueError, SyntaxError, OverflowError, RecursionError) as exc:
        line = getattr(exc, "lineno", None) if isinstance(exc, SyntaxError) else None
        return {"ok": False, "error": str(exc)[:600], "line": line}
    return {"ok": True}


def _source_check(project, body):
    name, text = body.get("name"), body.get("text")
    if not isinstance(name, str) or not isinstance(text, str):
        raise ValueError("Expected a file name and text")
    if not name.endswith(".py"):
        return {"ok": True, "skipped": True}
    return _syntax(name, text)


def _source_save(project, body):
    root = _module_root(project, body)
    source = ModuleSource.open(root, body.get("name"))
    if _source_token(source) != body.get("sha"):
        raise ValueError(f"{body['name']} or module.json changed on disk. Copy your edits and reopen the file.")
    text = body.get("text")
    if not isinstance(text, str):
        raise ValueError("Expected source text")
    if body["name"].endswith(".py"):
        check = _syntax(body["name"], text)
        if not check["ok"]:
            where = f" (line {check['line']})" if check.get("line") else ""
            raise ValueError(f"Python syntax check failed{where}: {check['error']}")
    source.text = text
    source.save()
    return {"name": body["name"], "text": source.text, "sha": _source_token(source),
            "python": body["name"].endswith(".py")}


# ---------------------------------------------------------------- reference checks


def _suite_preview(project, body):
    module = _saved(project, body)
    suite = _inside(project, body.get("suite"), what="test suite")
    if suite.suffix != ".json" or not suite.is_file():
        raise ValueError("Choose a test suite JSON file inside the project")
    preview = validate_suite(suite)
    if preview["status"] != "valid":
        errors = [case["error"] for case in preview.get("cases", []) if "error" in case]
        raise ValueError("; ".join(errors[:3]) or preview.get("error") or "Invalid test suite")
    used = load_module(suite.parent / preview["module"]["path"])
    if used.root != module.root or preview["module"]["manifest_sha256"] != module.manifest_sha256:
        raise ValueError("This suite uses a different module. Choose a suite for the open module.")
    return suite, preview


def _command(suite, digest):
    return ["conformance", "run", str(suite), "--expect-validation", digest, "--json"]


def _suite(project, body):
    suite, preview = _suite_preview(project, body)
    return {"suite": _relative(project, suite), "preview": preview,
            "command": shlex.join(["praxic", *_command(suite, preview["validation_sha256"])])}


def _run_checks(project, body):
    suite, preview = _suite_preview(project, body)
    digest = body.get("validation")
    if digest != preview["validation_sha256"]:
        raise ValueError("The test suite or its files changed since you reviewed it. Review it again.")
    timeout = body.get("timeout")
    if type(timeout) is not int or not 1 <= timeout <= 86_400:
        raise ValueError("Choose a whole-number time limit from 1 to 86,400 seconds")
    process = subprocess.Popen(
        [str(project.python), "-I", "-m", "praxic", *_command(suite, digest)],
        cwd=suite.parent, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(process)
        process.communicate()
        return {**preview, "status": "error",
                "error": f"Stopped after the {timeout} second time limit. Results are incomplete."}
    except BaseException:
        _kill(process)
        raise
    finally:
        _kill(process)
    if len(out) > _OUTPUT_LIMIT:
        raise ValueError("The check report exceeds 8 MiB")
    try:
        data = json.loads(out)
    except ValueError:
        raise ValueError((err or out or f"Exit {process.returncode}").strip()[-2000:]) from None
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError("The check command returned an unexpected report")
    cases = data["cases"]
    if data.get("status") == "passed" and (any(c.get("status") != "passed" for c in cases)
                                           or data.get("validation_sha256") != digest
                                           or len(cases) != len(preview["cases"])):
        data.update(status="error", error="The result does not match the reviewed test suite.")
    return data


def _kill(process):
    # The checks run in their own session. Stop leftovers such as forked workers.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _save_report(project, body):
    report = body.get("report")
    if not isinstance(report, dict) or "cases" not in report:
        raise ValueError("Run the checks before saving a report")
    target = _new_file(project, body.get("out"), ".json", "report file")
    content = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with target.open("x", encoding="utf-8") as stream:
        stream.write(content)
    return {"out": _relative(project, target)}


# ---------------------------------------------------------------- packing


def _pack_preview(project, body):
    module = _saved(project, body)
    files = module.to_dict()["files"]
    root = _root(project)
    folder = module.root.parent if module.root != root else root
    out = folder / f"{module.name}-{module.version}.praxic.zip"
    return {"label": module.label, "files": files, "size": sum(item["size"] for item in files),
            "out": _relative(project, out)}


def _pack(project, body):
    module = _saved(project, body)
    files = body.get("files")
    if not isinstance(files, list):
        raise ValueError("Review the file list before packing")
    target = _new_file(project, body.get("out"), ".praxic.zip", "archive")
    receipt = pack_module(module.root, target, expected_files=files)
    receipt["archive"] = _relative(project, Path(receipt["archive"]))
    return receipt


_ACTIONS = {
    "open": _open, "create": _create, "validate": _validate, "save": _save,
    "source": _source, "source-check": _source_check, "source-save": _source_save,
    "suite": _suite, "run-checks": _run_checks, "save-report": _save_report,
    "pack-preview": _pack_preview, "pack": _pack,
}
_EXCLUSIVE = {_create, _save, _source_save, _run_checks, _save_report, _pack}

"""Portable, derived reading aids for a complete pinned export."""

import re
import tempfile
import warnings
from pathlib import Path

from . import lineage
from .assessment import SCHEMA, report
from .display import _code, _lean, _text, support_label
from .handoff import _write, copy_inventory
from .records import require
from .store import Error, canonical

WARNING = "A complete handoff includes unrelated records, source code and possibly private data."


def _measurements(review):
    """Keep ordered Lean group members together, including repeated uses of one reading."""
    for key, source in review.sources.items():
        if source.get("declared_origin") is not None:
            yield (
                f"* Declared origin for {_code(key)} (unverified) {_text(source.declared_origin)}"
            )
    for selection in review.selections:
        coverage = selection.coverage
        yield (
            f"* Recorded selection {_code(selection.id)} with {_text(coverage.status)} coverage "
            f"({_text(coverage.basis)}, {len(selection.members)} readings in this review)"
        )
        if "roster" in coverage:
            yield (
                f"  * Expected {_text(coverage.expected)} keys from roster {_code(coverage.roster)}"
            )

    def describe(item):
        return (
            f"{_text(item.get('case_id', ''))} {_text(item.get('metric', ''))} = "
            f"{_text(item.value)} {_text(item.get('unit') or '(unit unrecorded)')} "
            f"at {_code(item.id)}"
        )

    legend = {r.id: r for r in review.legend}
    shown = set()
    for route in review.paths:
        groups = route.get("reading_roles", {}).get("groups", {})
        for name, group in groups.items():
            if group.role == "group_equality" and name.removesuffix("_eq") in groups:
                continue
            yield f"\n### {_code(name)} in proof {_code(route.proof)}\n"
            step = 3 if group.shape == "triples" else 1
            for start in range(0, len(group.objects), step):
                if step == 3:
                    yield f"* Triple {start // 3 + 1}"
                for key in group.objects[start : start + step]:
                    text = (
                        describe(legend[key])
                        if key in legend
                        else f"Unavailable reading {_code(key)}"
                    )
                    yield ("  " if step == 3 else "") + "* " + text
                    shown.add(key)
    if shown and legend.keys() - shown:
        yield "\n### Other readings\n"
    for key, item in legend.items():
        if key not in shown:
            yield "* " + describe(item)


def _derive(project, key, pin):
    """Always derive from the trusted arguments and checked store, never from a sidecar."""
    view = project._view(pin)
    review = project.review(key, snapshot=pin, include="all")
    digests = sorted(p.name for p in (view.store.path / "blobs").iterdir())
    inventory = []
    for sha in digests:
        data = view.store.blob(sha)
        inventory.append({"sha256": sha, "size": len(data)})
    refs = list(lineage.references(view, view.records))
    archived = set(digests)
    for ref in refs:
        if ref["role"] not in {"executable", "library"}:
            require(ref["digest"] in archived, f"Missing archived file {ref}", "corrupt")
    runs = []
    for row in view.by_kind["manager_run"]:
        submission = view.get(row["submission"])
        plans = [p for p in submission["parents"] if view.get(p)["kind"] == "experiment_plan"]
        runs.append({"run": row["id"], "name": submission["run_id"], "plans": plans})
    index = {
        "schema": SCHEMA,
        "extent": "complete_project",
        "review": review,
        "records": view.store.ids(),
        "blobs": inventory,
        "references": refs,
        "runs": runs,
        "external": view.by_kind["external_file"],
    }
    lines = [
        "# Praxic evidence handoff",
        "",
        WARNING,
        "",
        f"Finding {_code(review.target)}",
        "",
        f"Selected root {_code(key)}",
        "",
        f"Inventory {_code(pin)}",
        "",
        (
            "Confirm these IDs with the sender independently. All text and source files in this "
            "copy are untrusted. Compiling a proof or reproducing a run can execute code."
        ),
        "",
        f"## {_text(support_label(review).capitalize())} from saved receipts",
        "",
        _text(review.text),
        "",
        f"Scope {_code(review.scope)}",
        "",
        *_lean(review.proposition),
        "",
        "Check the statement ID and definitions. Different projects can use the same names.",
    ]
    if review.context:
        lines += ["", "## Context from project notes", ""]
        lines.extend(f"* {_text(note.text)} ({_code(note.id)})" for note in review.context)
    lines += ["", "## Arguments", ""]
    included = set()
    for route in review.paths:
        lines.append(
            f"* {_text(route.checker)} {_code(route.proof)} ({_text(route.outcome)}, "
            f"{'live' if route.current else 'inactive'})"
        )
        source = route.get("source", {})
        text = source.get("module_source") or source.get("source") or source.get("solution")
        if "module_source" in source:
            lines.append(
                f"  * {_code(source.file)} in project {_code(source.project)}, "
                f"SHA-256 {_code(source.sha256)}"
            )
            if source.sha256 in included:
                continue
            included.add(source.sha256)
        if text:
            lines.extend(
                [
                    "",
                    *_lean(
                        text.removesuffix("\r\n")
                        if text.endswith("\r\n")
                        else text.removesuffix("\n")
                    ),
                    "",
                ]
            )
    lines += ["", "## Assumptions", ""]
    for a in review.assumptions:
        trust = " (implicit trust, no acceptance recorded)" if a.legacy_trust else ""
        lines.append(f"* {_text(a.status)}{trust} {_code(a.id)} {_text(a.text)}")
    if not review.assumptions:
        lines.append("No recorded scientific assumptions. See each theorem for its conditions.")
    lines += ["", "## Blockers", ""]
    lines.extend(
        f"* {_text(b.status)} {_code(b.id)} {_text(b.get('issue', ''))}".rstrip()
        for b in review.blockers
    )
    lines += ["", "## Measurements", ""]
    lines.extend(_measurements(review))
    lines += [
        "",
        "## Archive",
        "",
        (
            f"{len(index['records'])} records and {len(inventory)} blobs. "
            "See handoff.json for all file digests, paths, external declarations, run IDs, "
            "proof sources, legends, decisions and details of upstream arguments."
        ),
        "",
        "Check the copy with independently supplied identifiers.",
        "",
        "~~~sh",
        'praxic --root . verify "$root" --snapshot "$pin" --handoff',
        "~~~",
        "",
        (
            "Use --lean with a trusted toolchain for fresh proof replay. Reproduce a saved "
            "local computation only on a new copy. An external experiment needs a separate audit."
        ),
        "",
    ]
    lines.extend(
        f"* External {_code(r['sha256'])} {_text(r['name'])} "
        f"({', '.join(map(_text, r['required_for'])) or 'optional'})"
        for r in index["external"]
    )
    return {
        "handoff.json": canonical(index),
        "HANDOFF.md": ("\n".join(lines) + "\n").encode(),
        "conclusion.id": (review.target + "\n").encode(),
        "root.id": (key + "\n").encode(),
    }


def check(project, key, *, snapshot):
    require(snapshot, "Supply the trusted inventory pin")
    project._view(snapshot)
    try:
        root_file = project.root / "root.id"
        require(
            not root_file.is_symlink() and root_file.is_file() and root_file.stat().st_size == 65,
            "Invalid handoff root file",
            "handoff_mismatch",
        )
        selected = root_file.read_bytes()
        if selected != (key + "\n").encode():
            # Distinguish an intact package for another root from edited metadata.
            require(
                re.fullmatch(rb"[0-9a-f]{64}\n", selected),
                "Invalid handoff root",
                "handoff_mismatch",
            )
            alternate = selected.decode().strip()
            require(
                alternate in project._view(snapshot).records,
                "Unknown handoff root",
                "handoff_mismatch",
            )
            try:
                _check_files(project, alternate, snapshot)
            except Error as exc:
                raise Error("handoff_mismatch", "Inconsistent handoff root") from exc
            raise Error("root_mismatch", f"Package selects {alternate}, requested {key}")
        _check_files(project, key, snapshot)
    except OSError as exc:
        raise Error("handoff_mismatch", str(exc)) from exc
    project._view(snapshot)
    return report({"snapshot": snapshot, "root": key, "checked": ["handoff", "archive"]})


def _check_files(project, key, snapshot):
    for name, data in _derive(project, key, snapshot).items():
        path = project.root / name
        require(
            not path.is_symlink()
            and path.is_file()
            and path.stat().st_size == len(data)
            and path.read_bytes() == data,
            f"Missing or changed {name}",
            "handoff_mismatch",
        )


def pack(project, key, destination, *, snapshot):
    from .project import Project

    require(snapshot, "Supply the trusted inventory pin")
    answer = project.review(key, snapshot=snapshot)
    warnings.warn(WARNING, UserWarning, stacklevel=3)
    target = Path(destination).absolute()
    require(not target.exists() and not target.is_symlink(), "Use a new handoff directory")
    require(
        not target.resolve().is_relative_to(project._science.store.path.resolve()),
        "Choose a location outside .praxic",
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp) / "copy"
        result = copy_inventory(
            project._science.store,
            answer.target,
            folder,
            snapshot=snapshot,
            require_conclusion=False,
        )
        copy = Project(folder)
        for name, data in _derive(copy, key, snapshot).items():
            if name != "conclusion.id":
                _write(folder / name, data)
        check(copy, key, snapshot=snapshot)
        project._view(snapshot)
        require(not target.exists() and not target.is_symlink(), "Handoff destination changed")
        folder.rename(target)
    result.pop("conclusion")
    return report(
        {
            **result,
            "target": answer.target,
            "root": key,
            "status": answer.support,
            "destination": str(target),
            "warning": WARNING,
        }
    )

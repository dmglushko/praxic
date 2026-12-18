"""Prepare separate workspaces for a two-agent field study. Never run study code."""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
LIBRARY = HERE.parents[2] / "praxic-lab" / "field-studies"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def supply(spec, library, workspace, phase):
    for line in (spec / "files.sha256").read_text().splitlines():
        if not line.strip():
            continue
        expected, name = line.split(maxsplit=1)
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or path.parts[0] not in {"input", "release"}:
            raise ValueError(f"Unexpected study file {name}")
        if path.parts[0] == "release" and phase == "first":
            continue
        target = workspace / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(library / path, target)
        if digest(target) != expected:
            raise ValueError(f"Study input differs from its pin: {name}")


def brief(workspace, spec, phase):
    assignment = (spec / f"{phase}.md").read_text()
    instructions = (spec / "instructions.md").read_text()
    (workspace / "TASK.md").write_text(assignment.rstrip() + "\n\n" + instructions)
    shutil.copyfile(spec / "feedback.md", workspace / "FEEDBACK.md")


def start(run, case, library):
    spec = run / "coordinator"
    spec.mkdir()
    for name in ("first.md", "second.md", "files.sha256", "required.txt"):
        shutil.copyfile(CASES / case / name, spec / name)
    for name in ("instructions.md", "feedback.md", "notes.md"):
        shutil.copyfile(HERE / name, spec / name)
    (spec / "study.json").write_text(
        json.dumps({"case": case, "library": str(library.resolve() / case)}, indent=2) + "\n"
    )
    first = run / "first"
    (first / "handoff").mkdir(parents=True)
    brief(first, spec, "first")
    supply(spec, library / case, first, "first")


def follow(run, second):
    spec = run / "coordinator"
    library = Path(json.loads((spec / "study.json").read_text())["library"])
    source = run / "first" / "handoff"
    if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
        raise ValueError("Replace links with portable files before transferring the handoff.")
    frozen = second / "inherited"
    shutil.copytree(source, frozen)
    inventory = {
        p.relative_to(frozen).as_posix(): digest(p)
        for p in sorted(frozen.rglob("*"))
        if p.is_file()
    }
    required = (spec / "required.txt").read_text().splitlines()
    for name in filter(None, required):
        if name not in inventory or not (frozen / name).stat().st_size:
            raise ValueError(f"Missing or empty handoff/{name}")
    (second / "FROZEN.json").write_text(json.dumps(inventory, indent=2) + "\n")
    shutil.copyfile(run / "first" / "TASK.md", second / "ORIGINAL.md")
    (second / "handoff").mkdir()
    brief(second, spec, "second")
    supply(spec, library, second, "second")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    begin = commands.add_parser("start", help="prepare a new run")
    cases = sorted(p.parent.name for p in CASES.glob("*/first.md"))
    begin.add_argument("case", choices=cases)
    begin.add_argument("run", type=Path)
    begin.add_argument("--library", type=Path, default=LIBRARY)
    commands.add_parser("follow", help="freeze the handoff and prepare phase two").add_argument(
        "run", type=Path
    )
    args = parser.parse_args()
    new = args.action == "start"
    dest = args.run if new else args.run / "second"
    if dest.exists() or dest.is_symlink():
        parser.error(f"Already exists: {dest}")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            stage = Path(tmp) / "ready"
            stage.mkdir(mode=0o700)
            if new:
                start(stage, args.case, args.library)
            else:
                follow(args.run, stage)
            stage.rename(dest)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print((args.run / ("first" if new else "second") / "TASK.md").resolve())


if __name__ == "__main__":
    main()

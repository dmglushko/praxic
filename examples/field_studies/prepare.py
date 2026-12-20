"""Prepare separate workspaces for a multi-stage field study. Never run study code."""

import argparse
import hashlib
import json
import secrets
import shutil
import tempfile
from pathlib import Path

if __package__:
    from . import electricity, evaluate
else:
    import electricity
    import evaluate

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
LIBRARY = HERE.parents[2] / "praxic-lab" / "field-studies"
PHASE_ORDER = {"first": 1, "second": 2, "third": 3}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def case_config(folder):
    path = folder / "case.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def _safe_rel(name):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unexpected study path {name}")
    return path


def supply(spec, library, workspace, phase):
    release_phase = case_config(spec).get("release_phase", {})
    for line in (spec / "files.sha256").read_text().splitlines():
        if not line.strip():
            continue
        expected, name = line.split(maxsplit=1)
        path = _safe_rel(name)
        if path.parts[0] not in {"input", "release"}:
            raise ValueError(f"Unexpected study file {name}")
        if path.parts[0] == "release":
            needed = release_phase.get(name, "second")
            if PHASE_ORDER[phase] < PHASE_ORDER[needed]:
                continue
        target = workspace / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(library / path, target)
        if digest(target) != expected:
            raise ValueError(f"Study input differs from its pin: {name}")


def brief(workspace, spec, phase):
    config = case_config(spec)
    assignment = (spec / f"{phase}.md").read_text()
    if phase == "first" and config.get("peer"):
        role = "calendar" if workspace.name == "first" else config["peer"]
        assignment = assignment.replace("ROLE", role)
    instructions = (spec / "instructions.md").read_text()
    if phase == "first" and (spec / "install.md").exists():
        assignment = (spec / "install.md").read_text() + "\n" + assignment
    for name in config.get("stage_files", {}).get(phase, []):
        rel = _safe_rel(name)
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(spec / rel, target)
    seed_rel = config.get("stage_seeds", {}).get(phase)
    if seed_rel:
        target = workspace / _safe_rel(seed_rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(spec / "seeds" / f"{phase}.txt", target)
    (workspace / "TASK.md").write_text(assignment.rstrip() + "\n\n" + instructions)
    shutil.copyfile(spec / "feedback.md", workspace / "FEEDBACK.md")


def start(run, case, library):
    spec = run / "coordinator"
    spec.mkdir()
    case_dir = CASES / case
    for name in ("first.md", "second.md", "files.sha256", "required.txt"):
        shutil.copyfile(case_dir / name, spec / name)
    if (case_dir / "third.md").exists():
        for name in ("third.md", "second-required.txt"):
            shutil.copyfile(case_dir / name, spec / name)
    if (case_dir / "case.json").is_file():
        shutil.copyfile(case_dir / "case.json", spec / "case.json")
    config = case_config(spec)
    copied = set()
    for files in config.get("stage_files", {}).values():
        for name in files:
            if name in copied:
                continue
            rel = _safe_rel(name)
            dest = spec / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(case_dir / rel, dest)
            copied.add(name)
    for phase, seed_rel in config.get("stage_seeds", {}).items():
        _safe_rel(seed_rel)
        seed_path = spec / "seeds" / f"{phase}.txt"
        seed_path.parent.mkdir(parents=True, exist_ok=True)
        seed_path.write_text(str(secrets.randbits(63)) + "\n")
    for name in ("instructions.md", "feedback.md", "notes.md", "install.md"):
        shutil.copyfile(HERE / name, spec / name)
    (spec / "study.json").write_text(
        json.dumps({"case": case, "library": str(library.resolve() / case)}, indent=2) + "\n"
    )
    for name in ("first", config.get("peer")):
        if name:
            first = run / name
            (first / "handoff").mkdir(parents=True)
            brief(first, spec, "first")
            supply(spec, library / case, first, "first")


def freeze(source, target, required):
    if source.is_symlink() or any(
        p.is_symlink() or not (p.is_dir() or p.is_file()) for p in source.rglob("*")
    ):
        raise ValueError("Use portable regular files in the handoff.")
    shutil.copytree(source, target)
    inventory = {
        p.relative_to(target).as_posix(): digest(p)
        for p in sorted(target.rglob("*"))
        if p.is_file()
    }
    for name in filter(None, required.read_text().splitlines()):
        if name not in inventory or not (target / name).stat().st_size:
            raise ValueError(f"Missing or empty handoff/{name}")
    return inventory


def follow(run, dest):
    spec = run / "coordinator"
    config = case_config(spec)
    library = Path(json.loads((spec / "study.json").read_text())["library"])
    third = (run / "second/TASK.md").is_file()
    phase, previous = ("third", "second") if third else ("second", "first")
    if not (spec / f"{phase}.md").is_file():
        raise ValueError("No further stage for this study")
    if third and config.get("peer"):
        evaluate.handoff(run)
    elif third:
        first = freeze(run / "first/handoff", dest / "original", spec / "required.txt")
        if first != json.loads((run / "second/FROZEN.json").read_text()):
            raise ValueError("Original handoff changed")
    if third:
        dest.mkdir(exist_ok=True)
        shutil.copyfile(run / "second/TASK.md", dest / "PREVIOUS.md")
    required = spec / ("second-required.txt" if third else "required.txt")
    inventory = freeze(run / previous / "handoff", dest / "inherited", required)
    pre_check = config.get("pre_release_check", {}).get(phase)
    if pre_check == "pendulum_forecast":
        # Consume all rows before making any withheld data available.
        list(evaluate.forecast_rows((dest / "inherited/forecast.csv").read_bytes()))
    elif pre_check == "electricity_forecasts":
        peer = run / config["peer"]
        other = freeze(peer / "handoff", dest / "peer", required)
        (dest / "PEER.json").write_text(json.dumps(other, indent=2) + "\n")
        shutil.copyfile(peer / "TASK.md", dest / "PEER.md")
        for folder in ("inherited", "peer"):
            electricity.validate(dest / folder / "forecast.csv", library / "input")
    elif pre_check == "electricity_comparison":
        for name, folder in (("calendar", "inherited"), ("weather", "peer")):
            if inventory[f"{name}.csv"] != digest(run / "second" / folder / "forecast.csv"):
                raise ValueError(f"Changed {name} forecast")
    (dest / "FROZEN.json").write_text(json.dumps(inventory, indent=2) + "\n")
    shutil.copyfile(run / "first/TASK.md", dest / "ORIGINAL.md")
    (dest / "handoff").mkdir()
    supply(spec, library, dest, phase)
    brief(dest, spec, phase)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    begin = commands.add_parser("start", help="prepare a new run")
    cases = sorted(p.parent.name for p in CASES.glob("*/first.md"))
    begin.add_argument("case", choices=cases)
    begin.add_argument("run", type=Path)
    begin.add_argument("--library", type=Path, default=LIBRARY)
    commands.add_parser(
        "follow", help="freeze the handoff and prepare the next phase"
    ).add_argument("run", type=Path)
    args = parser.parse_args()
    new = args.action == "start"
    dest = args.run if new else args.run / ("third" if (args.run / "second").exists() else "second")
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
    print(((dest / "first" if new else dest) / "TASK.md").resolve())


if __name__ == "__main__":
    main()

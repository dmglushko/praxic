"""Provision one offline Bubblewrap workspace per researcher and run commands there."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import prepare
else:
    import prepare

ROOT = prepare.HERE.parents[1]
CACHE = Path.home() / ".cache/praxic/field-wheels"
LEAN = Path.home() / ".cache/praxic/fieldtrial/lean/lean-4.37.0-linux"


def snapshot(source):
    source.mkdir()
    for name in ("README.md", "LICENSE", "setup.cfg", "pyproject.toml"):
        shutil.copyfile(ROOT / name, source / name)
    for name in ("docs", "praxic_evidence"):
        for path in (ROOT / name).rglob("*"):
            # The decision log discusses the pilot and later assignments.
            if (
                path == ROOT / "docs/decisions.md"
                or ROOT / "docs/decisions" in path.parents
            ):
                continue
            if path.suffix in {".md", ".py", ".lean"} and path.is_file():
                dest = source / path.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)


def _host_requirements(reqs, work):
    resolved = []
    it = iter(reqs)
    for item in it:
        if item == "-r":
            resolved.extend(["-r", str(work / next(it))])
        else:
            resolved.append(item)
    return resolved


def command(work, wheels, args):
    cmd = [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind",
        "/etc/ssl/certs",
        "/etc/ssl/certs",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(work),
        "/work",
        "--ro-bind",
        str(wheels),
        "/wheels",
        "--chdir",
        "/work",
    ]
    for name in ("bin", "lib", "lib64", "sbin"):
        if Path("/", name).exists():
            cmd.extend(["--symlink", f"usr/{name}", f"/{name}"])
    # Debian's /usr/bin/which points outside the mounted /usr tree.
    which = Path("/etc/alternatives/which")
    if which.is_symlink() and which.resolve().is_relative_to("/usr"):
        cmd.extend(["--symlink", str(which.resolve()), str(which)])
    env = {
        "PATH": "/work/.venv/bin:/usr/bin:/bin",
        "HOME": "/work",
        "LANG": "C.UTF-8",
        "PIP_NO_INDEX": "1",
        "PIP_FIND_LINKS": "/wheels",
        "VIRTUAL_ENV": "/work/.venv",
    }
    if LEAN.is_dir():
        cmd.extend(["--ro-bind", str(LEAN), "/lean"])
        env["PRAXIC_LEAN_TOOLCHAIN"] = "/lean"
        env["PATH"] += ":/lean/bin"
    config = prepare.case_config(work.parent / "coordinator")
    if work.name == "first" and "reference_threads" in config:
        for library in ("OPENBLAS", "OMP", "MKL", "NUMEXPR", "BLIS"):
            env[f"{library}_NUM_THREADS"] = str(config["reference_threads"])
    if config.get("peer") and work.name in ("first", config["peer"]):
        plan = work.parent / "coordinator" / f"resources-{work.name}.md"
        if plan.is_file():
            cmd.extend(["--ro-bind", str(plan), "/work/RESOURCES.md"])
    stage_files = config.get("stage_files", {}).get(work.name, [])
    ro_entries = list(
        dict.fromkeys(
            (
                "input",
                "release",
                "inherited",
                "original",
                "peer",
                "PEER.json",
                "PEER.md",
                "TASK.md",
                "FROZEN.json",
                "ORIGINAL.md",
                "PREVIOUS.md",
                *stage_files,
            )
        )
    )
    for name in ro_entries:
        path = work / name
        if path.is_symlink():
            raise ValueError(f"linked mount {name}")
        if path.exists():
            cmd.extend(["--ro-bind", str(path), f"/work/{name}"])
    for key, value in env.items():
        cmd.extend(["--setenv", key, value])
    return cmd + ["--", *args]


def setup(work):
    spec = work.parent / "coordinator"
    config = prepare.case_config(spec)
    reqs = config.get("requirements", [])
    source, wheels = spec / "source", spec / "wheels"
    if work.name == "first":
        snapshot(source)
        wheels.mkdir()
        requirements = _host_requirements(reqs, work)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["python3", "-m", "venv", tmp], check=True)
            pip = [
                f"{tmp}/bin/python",
                "-m",
                "pip",
                "download",
                "--only-binary=:all:",
                "--dest",
                str(wheels),
                "setuptools>=77",
                "wheel",
                *requirements,
            ]
            if CACHE.is_dir():
                pip.extend(["--find-links", str(CACHE)])
            if (
                not CACHE.is_dir()
                or subprocess.run(
                    pip + ["--no-index"],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ).returncode
            ):
                subprocess.run(pip, check=True)
        CACHE.mkdir(parents=True, exist_ok=True)
        for path in wheels.glob("*.whl"):
            if not (CACHE / path.name).exists():
                shutil.copyfile(path, CACHE / path.name)
        pins = {
            str(p.relative_to(spec)): prepare.digest(p)
            for folder in (source, wheels)
            for p in folder.rglob("*")
            if p.is_file()
        }
        (spec / "environment.json").write_text(json.dumps(pins, sort_keys=True, indent=2))
    for name, pin in json.loads((spec / "environment.json").read_text()).items():
        if prepare.digest(spec / name) != pin:
            raise ValueError(f"Environment changed: {name}")
    shutil.copytree(source, work / "distribution")

    def run(*args):
        subprocess.run(command(work, wheels, args), check=True)

    if LEAN.is_dir():
        run("/usr/bin/which", "lean", "lake", "bwrap")
        run("lean", "--version")
    run("python3", "-m", "venv", ".venv")
    if reqs:
        run("python", "-m", "pip", "install", *reqs)
    if work.name in ("first", config.get("peer")):
        if config.get("peer"):
            role = "calendar" if work.name == "first" else config["peer"]
            run("git", "init", "-b", f"dm/{role}", "code")
            run("git", "-C", "code", "config", "user.name", "Researcher")
            run("git", "-C", "code", "config", "user.email", "research@example.invalid")
            # Identical root commit, without shared writable Git metadata.
            stamp = "2000-01-01T00:00:00Z"
            run(
                "env",
                f"GIT_AUTHOR_DATE={stamp}",
                f"GIT_COMMITTER_DATE={stamp}",
                "git",
                "-C",
                "code",
                "commit",
                "--allow-empty",
                "-m",
                "Forecast baseline",
            )
        run(
            "python",
            "-c",
            "import importlib.util; assert not importlib.util.find_spec('praxic_evidence')",
        )
    else:
        run("python", "-m", "pip", "install", "./distribution")
        run("praxic", "--help")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "exec", "check"])
    parser.add_argument("workspace", type=Path)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    work = args.workspace.resolve()
    if work.name not in ("first", "weather", "second", "third") or not (work / "TASK.md").is_file():
        parser.error("Expected a staged researcher directory")
    if args.action == "setup":
        setup(work)
    elif args.args:
        audit_log = work.parent / "coordinator" / f"{args.action}-audit-{work.name}.jsonl"
        if audit_log.parent.is_dir():
            entry = {
                "timestamp": datetime.now(UTC).isoformat(),
                "phase": work.name,
                "args": args.args,
                "cpus": sorted(os.sched_getaffinity(0)),
            }
            with audit_log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry) + "\n")
        os.execvp("bwrap", command(work, work.parent / "coordinator/wheels", args.args))
    else:
        parser.error("Provide a command to run")


if __name__ == "__main__":
    main()

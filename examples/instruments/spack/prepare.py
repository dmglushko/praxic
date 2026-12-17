"""Concretize the Ubuntu Poisson solver's external packages in a private directory."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from praxic_evidence.instruments.spack import collect, make_manifest, observe

# Spack name, Debian binary package pattern, declared variants, required SONAME stems.
EXTERNALS = (
    ("petsc", r"libpetsc-real[\d.]+", "~complex+hdf5+mpi", ("libpetsc_real",)),
    ("openmpi", r"libopenmpi\d+", "", ("libmpi", "libmpi_mpifh", "libopen-pal")),
    (
        "openblas",
        "libopenblas0-pthread",
        " threads=pthreads",
        ("libblas", "liblapack", "libopenblas"),
    ),
    ("hdf5", r"libhdf5-\d+", "~mpi", ("libhdf5_serial",)),
    ("hdf5", r"libhdf5-openmpi-\d+", "+mpi", ("libhdf5_openmpi",)),
)


def _owner(path):
    line = subprocess.check_output(["/usr/bin/dpkg-query", "-S", path], text=True)
    owner, _, found = line.rstrip("\n").partition(": ")
    if found != path or "," in owner:
        raise ValueError(f"No unique package owner for {path}")
    return owner


def declarations(libraries):
    """Use installed package metadata for the exact shared objects selected by glibc."""
    specs, packages = [], {}
    for name, binary, variants, stems in EXTERNALS:
        sonames = []
        for stem in stems:
            matches = [s for s in libraries if s.startswith(stem + ".so.")]
            if len(matches) != 1:
                raise ValueError(f"Expected one {stem} shared object, found {matches}")
            sonames.append(matches[0])
        owners = {_owner(libraries[s]["path"]) for s in sonames}
        if len(owners) != 1:
            raise ValueError(f"Multiple providers for {name}: {owners}")
        owner = owners.pop()
        fields = "${source:Package} ${Version} ${db:Status-Status}"
        source, version, status = subprocess.check_output(
            ["/usr/bin/dpkg-query", "-W", "-f=" + fields, owner], text=True
        ).split()
        if source != name or status != "installed" or not re.fullmatch(binary, owner.split(":")[0]):
            raise ValueError(f"Unexpected provider {owner} for {name}")
        match = re.fullmatch(r"(?:\d+:)?(\d+(?:\.\d+)+)(?:\+(?:dfsg|repack|ds)\d*)?-[^-]+", version)
        if not match:
            raise ValueError(f"Unsupported Debian version {version} for {name}")
        spec = f"{name}@={match[1]}{variants}"
        specs.append(spec)
        package = packages.setdefault(name, {"buildable": False, "externals": []})
        package["externals"].append(
            {
                "spec": spec,
                "prefix": "/usr",
                "extra_attributes": {
                    "deb_package": owner,
                    "deb_version": version,
                    "praxic_sonames": " ".join(sonames),
                },
            }
        )
    return {
        "spack": {
            "specs": specs,
            "packages": packages,
            "view": False,
            "concretizer": {
                "unify": False,  # Both serial and MPI HDF5 are present.
                "reuse": False,
                "externals": {"completion": "architecture_only"},
            },
        }
    }


def concretize(root, environment):
    """Use pinned checkouts, wheels and a private home, cache, config and temporary area."""
    config = root / "config"
    python = root / "venv/bin/python"
    env = {
        "HOME": root / "home",
        "TMPDIR": root / "tmp",
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "SPACK_USER_CONFIG_PATH": config,
        "SPACK_SYSTEM_CONFIG_PATH": root / "system",
        "SPACK_USER_CACHE_PATH": root / "cache",
        "SPACK_PYTHON": python,
    }
    for path in (env["HOME"], env["TMPDIR"], config, root / "environment"):
        path.mkdir()

    def run(*args):
        subprocess.run(args, cwd=root, env=env, check=True)

    for repo, tag, commit in (
        ("spack", "v1.2.3", "be8513b8308bf81eba7bbecdc8380b830ecc4eea"),
        ("spack-packages", "v2026.10.1", "3ebd010da9b44edbfd14adc1f08d2c1a129e3f6a"),
    ):
        run("git", "clone", "-q", "--depth=1", "-b", tag, f"https://github.com/spack/{repo}.git")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root / repo, env=env)
        if revision.decode().strip() != commit:
            raise ValueError(f"Unexpected Git commit for {repo} {tag}")
    run(sys.executable, "-m", "venv", root / "venv")
    run(
        python,
        "-m",
        "pip",
        "install",
        "--only-binary=:all:",
        "clingo==5.8.0",
        "cffi==2.1.1",
        "pycparser==3.12",
    )
    repo_path = json.dumps(str(root / "spack-packages/repos/spack_repo/builtin"))
    (config / "repos.yaml").write_text(f"repos::\n  builtin: {repo_path}\n")
    (config / "bootstrap.yaml").write_text("bootstrap:\n  enable: false\n")
    (config / "config.yaml").write_text("config:\n  build_jobs: 2\n")
    directory = root / "environment"
    (directory / "spack.yaml").write_text(json.dumps(environment, indent=2) + "\n")
    spack = root / "spack/bin/spack"
    run(spack, "compiler", "find", "--scope=user", "/usr/bin")
    run(spack, "-e", directory, "concretize")
    run(spack, "-e", directory, "find", "-clv")
    return directory / "spack.lock"


def help_libraries(root, executable, expected):
    """Trace initialization in one trusted, single-CPU solver --help invocation."""
    directory = root / "probe"
    directory.mkdir()
    solver = Path(shutil.copyfile(executable, directory / "solver"))
    solver.chmod(0o700)
    if observe(solver) != expected:
        raise ValueError("Staging the solver changed its identity or library resolution")
    environment = {
        "HOME": root / "home",
        "TMPDIR": root / "tmp",
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }
    trace = directory / "ld-debug"
    result = subprocess.run(
        [
            "/usr/bin/taskset",
            "-c",
            str(min(os.sched_getaffinity(0))),
            "/usr/bin/env",
            "LD_DEBUG=libs",
            f"LD_DEBUG_OUTPUT={trace}",
            solver,
            "--help",
        ],
        cwd=directory,
        env=environment,
        check=True,
        stdout=subprocess.PIPE,
        timeout=30,
    )
    (directory / "help.txt").write_bytes(result.stdout)
    (log,) = directory.glob("ld-debug.*")
    text = log.read_text()
    if f"transferring control: {solver}\n" not in text:
        raise ValueError("Missing solver in glibc initialization trace")
    return re.findall(r"^\s*\d+:\s*calling init: (.+)$", text, re.MULTILINE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory for all setup and evidence")
    parser.add_argument("executable", type=Path, help="trusted Poisson reference solver")
    args = parser.parse_args()
    root = args.directory.resolve()
    before = observe(args.executable)
    environment = declarations(before["libraries"])
    root.mkdir(parents=True)
    lock = concretize(root, environment)
    paths = help_libraries(root, args.executable, before)
    manifest = make_manifest(lock, args.executable, help_libraries=paths)
    if manifest["observed"] != before:
        raise ValueError("Executable or libraries changed while concretizing")
    path = root / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    record = collect(path, args.executable)
    print(path, record["spec_digest"])


if __name__ == "__main__":
    main()

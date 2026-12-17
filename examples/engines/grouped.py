"""Capture an existing four-mesh Poisson experiment as a single fresh Praxic stage."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from praxic_evidence import dispatch, tables
from praxic_evidence.capture import read_artifact
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.records import require
from praxic_evidence.science import Science
from praxic_evidence.store import Store, digest, parse

from . import control

BINARY = (
    "case",
    "import",
    "reference_assemble",
    "reference_solve",
    "solution_build",
    "diff",
    "mesh_stats",
)
FIELDS = tuple(f"{name}-{i}.h5" for i in range(4) for name in ("mesh", "solution"))
# Fingerprint of the archived poisson_runner and poisson_test_solver sources.
SOURCE_SHA256 = "3f4bb470f4108379e1f9f00e8c7ffb94c2470b6cb22ca8f3a5611c8c292f6551"


def files(project, archive):
    """Select the pinned source tree, its libraries and all application code."""
    source = {"native_sweep.py": Path(__file__).with_name("native_sweep.py")}
    for name in ("native_parallel.py", "slab.py", "mesh_summary.py"):
        source[name] = project / "scripts/praxic_trial" / name
    for name in ["libpoisson_blake3.so", *("poisson_" + b for b in BINARY)]:
        source["build/" + name] = project / "build" / name
    source["build/gmsh"] = Path("/usr/bin/gmsh")
    fingerprint = hashlib.sha256()
    for package in ("poisson_runner", "poisson_test_solver"):
        for path in sorted((archive / package).rglob("*.py")):
            name = path.relative_to(archive).as_posix()
            fingerprint.update(name.encode() + b"\0")
            fingerprint.update(hashlib.sha256(path.read_bytes()).digest())
            source[f"python/{name}"] = path
    require(fingerprint.hexdigest() == SOURCE_SHA256, "The original Poisson archive changed")
    return source


def run(root, project, prefix, cores):
    root.mkdir(parents=True, exist_ok=False)
    store = Store(root)
    store.init()
    cpus = sorted(os.sched_getaffinity(0))
    require(len(cpus) >= cores, "Not enough CPUs in the inherited allocation")
    archive = prefix / "poisson/reference/python"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        cwd = Path(tmp)
        sources = files(project, archive)
        for name, path in sources.items():
            (cwd / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, cwd / name)
        stage = dispatch.Stage(
            "sweep",
            {
                "name": "sweep",
                "argv": [sys.executable, "-I", "-B", "native_sweep.py", str(cores)],
                "code": sorted(sources),
                "outputs": ["reading.json", "poisson.zip", *FIELDS],
            },
        )
        submission = dispatch.prepare(
            store,
            "grouped",
            "fresh",
            [stage],
            cwd=cwd,
            engine="local",
            policy=Policy(
                placement={"cpus": cpus}, record=["cpu_model", "architecture", "affinity", "hwloc"]
            ),
        )
        result = submission.run()

    science = Science(store, study="grouped")
    experiment = science.from_runs(
        [result["id"]],
        node="sweep",
        output="reading.json",
        text="Native Poisson P2 sweep over four meshes",
        scope="Maximum of four recorded quadrature estimates in ppb",
    )
    key = science.result(experiment, "four-p2-meshes", "max_ppb")
    (root / "result.id").write_text(key + "\n")
    return key


def verify(root, reference):
    """Check all stored native files independently of the sweep worker and its checkout."""
    store = Store(root)
    view = View(store)
    view.require_complete()
    key = (root / "result.id").read_text().strip()
    result = view.get(key)
    table = tables.read(view, view.get(result["experiment"])["table"])
    (source,) = table["provenance"]["sources"]
    report = dispatch.inspect_run(view, source["manager_run"])
    require(set(report["nodes"]) == {"sweep"}, "Expected one sweep")
    step = report["nodes"]["sweep"]
    outputs = step["outputs"]

    def content(name):
        return read_artifact(store, view.get(outputs[name]))

    reading = parse(content("reading.json"))
    cpus = report["placement"]["coordinator_affinity"]
    cores = reading["cores"]
    expected = [r["l2_rel_ceil_ppb"] for r in reference]
    require(
        step["fresh"]
        and reading["affinity"]
        == cpus
        == step["facts"]["affinity"]
        == step["facts"]["hwloc"]["affinity"]
        and cores in (1, 4)
        and str(cores) == view.get(step["producer"])["argv"][-1]
        and result["kind"] == "result"
        and result["metric"] == "max_ppb"
        and result["case_id"] == reading["case_id"] == "four-p2-meshes"
        and result["value"] == reading["max_ppb"] == max(expected)
        and reading["ceilings_ppb"] == expected
        and len(reference) == len(reading["rows"]) == 4,
        "Grouped sweep result does not match the recorded experiment",
    )
    for i, (row, old) in enumerate(zip(reading["rows"], reference, strict=True)):
        for name in ("mesh", "solution"):
            require(digest(content(f"{name}-{i}.h5")) == old["sha256"][name], "Different field")
        require(
            all(
                row[k] == old[k]
                for k in (
                    "h_max",
                    "degree",
                    "n_nodes",
                    "n_elements",
                    "sha256",
                    "l2_rel",
                    "h1_rel",
                    "energy_rel",
                )
            ),
            "Different native errors or HDF5 output",
        )
    with zipfile.ZipFile(io.BytesIO(content("poisson.zip"))) as z:
        names = z.namelist()
        require(
            len(names) == len(set(names))
            and all(item.compress_type == zipfile.ZIP_STORED for item in z.infolist())
            and z.testzip() is None,
            "Invalid native bundle",
        )
        native = control.verify(zipfile.Path(z), reference, wide=True, slots=cores, cpus=cpus)
    require(reading["reports"] == native["reports"], "Inconsistent native reports")
    return {
        "engine": report["engine"],
        "cores": cores,
        "cpus": cpus,
        "run": report["id"],
        "elapsed_ns": report["elapsed_ns"],
        "result": key,
        "max_reported_ppb": result["value"],
        "snapshot": view.snapshot,
        "archive": outputs["poisson.zip"],
        "native": native,
    }


def reference(handoff):
    view = View(Store(handoff))
    view.require_complete()
    (source,) = [
        row for row in view.by_kind["measurement_table"] if row["projection"] == "poisson-p2-v1"
    ]
    return tables.read(view, source["id"])["metrics"][1:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--cores", type=int, choices=[1, 4], default=4)
    parser.add_argument("--project", type=Path, default=Path.home() / "praxic-lab/poisson")
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".cache/praxic/fieldtrial")
    parser.add_argument("--verify", type=Path, metavar="HANDOFF", help="Only check the saved data")
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.verify:
        print(json.dumps(verify(root, reference(args.verify)), indent=2))
    else:
        print(run(root, args.project.resolve(), args.prefix.resolve(), args.cores))


if __name__ == "__main__":
    main()

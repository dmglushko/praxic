"""Verify unwrapped Poisson controls directly from their native run bundles."""

import json
import re
from collections import Counter

from praxic_evidence.records import require
from praxic_evidence.store import digest

_FILES = {
    "import_mesh": "mesh",
    "assemble_native": "problem",
    "solve_native": "solver_result",
    "build_solution": "solution",
    "mesh_stats": "stats",
    "diff_solution": "diff",
}


def verify(root, reference, *, wide=False, warm=False, slots=None, cpus=None):
    """Match all six HDF5 objects per solution without importing Poisson."""
    inventory, hashes, counts = set(), {}, Counter()
    placements = []
    sizes = {float(row["h_max"]): i for i, row in enumerate(reference)} if wide else {}
    for folder in ("run", "analysis"):
        raw = (root / folder / "report.json").read_bytes()
        hashes[folder] = digest(raw)
        report = json.loads(raw)
        require(
            not report["dry_run"]
            and report["saved_run"]
            and report["branch_count"] == len(report["branches"]) == len(reference),
            "Incomplete native experiment",
        )
        misses = 0
        for branch in report["branches"]:
            choice = branch["choice_values"]
            index = sizes[choice["h_max"]] if wide else str(choice["degree"])
            require(not branch["error"], "Failed native branch")
            for stage in branch["stages"]:
                name = stage["stage"]
                require(not stage["dry_run"] and stage["request_key"], "Missing native stage")
                if stage["status"] == "MISS":
                    require(
                        not stage["cached"] and stage["execution"]["exit_code"] == 0,
                        "Unconfirmed native execution",
                    )
                    misses += 1
                else:
                    require(stage["cached"] or stage["reused"], "Unknown native outcome")
                if slots is not None and name == "solve_native":
                    require(stage["status"] == "MISS", "Expected a new native solve")
                    env = stage["execution"]["environment"]
                    p = env.get("placement")
                    require(
                        env["cpu_count"] == len(cpus)
                        and all(
                            env["threading"].get(k) == "1"
                            for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
                        ),
                        "Native solve has different CPU or thread settings",
                    )
                    if slots == 4:
                        require(
                            p
                            and p["pinned"]
                            and p["attempts"] == p["held"] == 1
                            and p["cpus"] in {str(cpu) for cpu in cpus},
                            "Unexpected solver placement or retry inside the native sweep",
                        )
                        placements.append(int(p["cpus"]))
                    else:
                        require(slots == 1 and p is None, "Unexpected placement in serial Poisson")
                counts[stage["status"]] += 1
                if name in ("case_inputs", "gmsh"):
                    continue
                label = _FILES[name]
                artifact = stage["outputs"]["out"]["$artifact"]
                file = artifact["object"]
                require(
                    (index, label) not in inventory
                    and re.fullmatch(r"[a-f0-9]{64}\.h5", file)
                    and file == stage["content_ids"]["out"] + ".h5"
                    and artifact["content_id"] == stage["content_ids"]["out"]
                    and artifact["request_key"] == stage["request_key"]
                    and digest((root / folder / "objects" / file).read_bytes())
                    == reference[index]["sha256"][label],
                    f"Unwrapped {label} differs from the matched experiment",
                )
                inventory.add((index, label))
        require(misses == report["cache_misses"], "Wrong native execution count")
    require(
        len(inventory) == 6 * len(reference)
        and counts.total() == 8 * len(reference)
        and counts["MISS"] == (0 if warm else 29 if wide else 12),
        "Unexpected native reuse or missing files",
    )
    return {"reports": hashes, "calls": dict(counts), "solver_cpus": placements}

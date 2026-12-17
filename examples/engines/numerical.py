"""Reassemble each audited Poisson system, including cache hits and parallel branches."""

from collections import Counter

from praxic_evidence import dispatch, poisson_check
from praxic_evidence.graph import View
from praxic_evidence.records import require
from praxic_evidence.store import Store


def _pairs(directory, row):
    return [directory], [row["cold_id"], row["warm_id"]]


def _projects(root, audit):
    for row in audit["matrix"]:
        yield _pairs(root / "matrix" / row["engine"] / row["profile"], row)
    for engine, row in audit["batch"].items():
        yield [root / "batch" / engine / "project"], [row["run"]]
    for engine, row in audit["acceptance"].items():
        path = root / "acceptance" / engine
        yield [p.parent for p in path.glob("*/.praxic")], row["graphs"]
    yield [root / "handoff"], [row["manager_run"] for row in audit["handoff"]["rows"]]
    for engine, row in audit.get("overlap", {}).items():
        yield [root / "overlap" / engine], row["graphs"]
    if "switch" in audit:
        yield [root / "switch"], [row["run"] for row in audit["switch"]]
    if "cost" in audit:
        for i, pair in enumerate(audit["cost"]["pairs"], 1):
            yield [root / "cost" / f"pair-{i}"], pair["graphs"]
    for engine, result in audit.get("parallel", {}).items():
        if engine == "native":
            continue
        for jobs, series in result.items():
            for i, row in enumerate(series["samples"], 1):
                path = root / audit["parallel_directory"] / f"round-{i}" / engine / f"jobs-{jobs}"
                yield [path], [row["id"]]
    for engine, result in audit.get("timing", {}).items():
        if engine != "native":
            for i, row in enumerate(result["samples"], 1):
                yield _pairs(root / "timing" / f"round-{i}" / engine / "bare", row)


def audit_all(root, audit):
    """Verify exactly the expected manager runs, independent of the sidecar readings."""
    results = {}
    counts = Counter()
    versions = None
    for directories, expected in _projects(root, audit):
        found = []
        for directory in directories:
            view = View(Store(directory))
            view.require_complete()
            for run in view.by_kind["manager_run"]:
                key = run["id"]
                require(key not in results and key in expected, f"Unexpected manager run {key}")
                report = dispatch.inspect_run(view, key)
                nodes = report["nodes"]
                if "summary" in nodes:
                    branches = [(f"m{i}_", 2) for i in range(4)]
                else:
                    branches = [("", d) for d in (1, 2) if f"p{d}_assess" in nodes]
                require(len(nodes) in (9, 14, 34) and branches, "Unrecognized run")
                found.append(key)
                checks = []
                for branch, degree in branches:
                    row = poisson_check.check(view, report, degree, branch=branch, hdf5=True)
                    versions = versions or row["libraries"]
                    require(versions == row["libraries"], "Different numerical readers")
                    counts[f"P{degree}"] += 1
                    checks.append(
                        {
                            "branch": branch,
                            "degree": degree,
                            "mesh": row["case_id"],
                            "residual": row["relative_residual"],
                            "l2_ppb": row["element_l2_rel_ceil_ppb"],
                            "passes": row["passes"],
                        }
                    )
                results[key] = checks
        require(sorted(found) == sorted(expected), f"Missing numerical run in {directories}")
    residuals = [float(row["residual"]) for rows in results.values() for row in rows]
    return {
        "runs": len(results),
        "counts": dict(counts),
        "max_relative_residual": max(residuals),
        "libraries": versions,
        "checks": results,
    }

"""Reopen all four mesh branches and reconstruct concurrency on the same host clock."""

import argparse
import json
from pathlib import Path
from statistics import median

from praxic_evidence.dispatch import RECORDED_ENGINES, inspect_run
from praxic_evidence.engines import receipts
from praxic_evidence.engines.receipts import peak
from praxic_evidence.poisson import screened_slab
from praxic_evidence.records import require
from praxic_evidence.store import Store, parse

from . import control, grouped


def check(root, engine, jobs, cpus, reference, *, controls=False, single_stage=False):
    wall = None
    if controls or (root / "wall.json").is_file():
        clock = json.loads((root / "wall.json").read_bytes())
        wall = clock["elapsed_ns"]
        require(
            type(wall) is int
            and wall > 0
            and clock == {"engine": engine, "cpus": cpus, "jobs": jobs, "elapsed_ns": wall},
            "Invalid process timer",
        )
    if engine == "native":
        saved = json.loads((root / "native.json").read_bytes())
        evidence = control.verify(root, reference, wide=True, slots=jobs, cpus=cpus)
        ceilings = [row["l2_rel_ceil_ppb"] for row in reference]
        require(
            wall
            and saved["reports"] == evidence["reports"]
            and saved["cores"] == jobs
            and saved["affinity"] == cpus
            and len(saved["rows"]) == len(reference) == 4
            and saved["result"] == {"ceilings_ppb": ceilings, "max_ppb": max(ceilings)},
            "Wrong native conditions or aggregate",
        )
        for measured, expected in zip(saved["rows"], reference, strict=True):
            require(
                all(
                    measured[k] == expected[k]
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
                "Unwrapped numerical outcome changed",
            )
        return {**evidence, "jobs": jobs, "wall_ns": wall}
    if single_stage:
        verified = grouped.verify(root, reference)
        require(
            verified["engine"] == engine
            and verified["cores"] == jobs
            and verified["cpus"] == cpus
            and wall >= verified["elapsed_ns"] > 0,
            "The grouped sweep differs from the timed command",
        )
        return {**verified, "wall_ns": wall}
    store = Store(root)
    saved = json.loads((root / "parallel.json").read_bytes())
    report = inspect_run(store, saved["id"])
    placement = report["placement"]
    nodes = report["nodes"]
    serial = engine in ("aiida", "poisson") or (engine == "local" and report["version"] == "1")
    limit = 1 if serial else jobs
    require(
        report["engine"] == saved["engine"] == engine
        and report["elapsed_ns"] == saved["elapsed_ns"]
        and (wall is None or wall >= report["elapsed_ns"] > 0)
        and placement["coordinator_affinity"] == sorted(cpus)
        and saved["cpus"] == cpus
        and placement["requested_jobs"] == saved["jobs"] == jobs
        and placement["effective_jobs"] == limit
        and len(nodes) == 34
        and len(saved["rows"]) == 4,
        "Incomplete four-mesh graph or different CPU set",
    )
    edges = receipts.check(store, report, root / saved["attempt"])
    commands = []
    solvers = []
    boots = set()
    topology = set()
    cores = set()
    for name, row in nodes.items():
        core = 0 if name in ("case_inputs", "summary") else int(name.split("_")[0][1:])
        facts = row["facts"]
        require(
            row["fresh"] and facts["affinity"] == facts["hwloc"]["affinity"] == [cpus[core]],
            "Unexpected affinity or cached job",
        )
        (siblings,) = facts["hwloc"]["locality"]["cores"]
        require(set(siblings).intersection(cpus) == {cpus[core]}, "Mesh branches share a core")
        cores.add(tuple(siblings))
        topology.add(facts["hwloc"]["topology_digest"])
        boots.add(store.get(row["worker"])["boot_id"])
        commands.append(store.get(row["execution"]))
    require(
        len(boots) == len(topology) == 1
        and len(cores) == 4
        and len({c["id"] for c in commands}) == 34,
        "Inconsistent worker clock or repeated execution",
    )
    ceilings = []
    for i, record in enumerate(saved["rows"]):
        row = screened_slab(store, report, branch=f"m{i}_")
        require(
            all(row[k] == v for k, v in record.items())
            and row["sha256"] == reference[i]["sha256"]
            and row["h_max"] == reference[i]["h_max"]
            and row["l2_rel_ceil_ppb"] == reference[i]["l2_rel_ceil_ppb"],
            "Mesh, finite element solution or reported result differs from the reference",
        )
        ceilings.append(row["l2_rel_ceil_ppb"])
        meta = parse(store.blob(store.get(row["solver_meta"])["blob"]))
        require(meta["affinity"] == [cpus[i]], "Unexpected solver affinity")
        solvers.append(meta)
    reduction = store.get(nodes["summary"]["outputs"]["summary.json"])
    require(
        parse(store.blob(reduction["blob"]))
        == saved["result"]
        == {"ceilings_ppb": ceilings, "max_ppb": max(ceilings)},
        "Incorrect reduction",
    )
    active, solving = peak(commands), peak(solvers)
    require(1 <= solving <= active <= limit, "Unexpected number of overlapping commands")
    result = {
        "id": report["id"],
        "elapsed_ns": report["elapsed_ns"],
        "wall_ns": wall,
        "jobs": jobs,
        "command_peak": active,
        "solver_peak": solving,
        "effective_jobs": limit,
        "edges": edges,
    }
    require(edges == 60, "Expected 60 four-mesh graph edges")
    result.update(
        engine=engine,
        version=report["version"],
        stages=len(nodes),
        matching_files=sum(len(row["sha256"]) for row in reference),
    )
    if engine == "local" and report["version"] == "2":
        require(
            active <= placement["peak_jobs"] <= limit,
            "The local schedule does not cover the expected four-mesh workload",
        )
        result["peak_jobs"] = placement["peak_jobs"]
    return result


def audit(root: Path, reference):
    campaign = json.loads((root / "campaign.json").read_bytes())["settings"]
    summary = {}
    for manager in campaign["engines"]:
        results = {}
        for jobs in (1, 4):
            rows = [
                check(
                    root / f"round-{i + 1}" / manager / f"jobs-{jobs}",
                    manager,
                    jobs,
                    campaign["cpus"],
                    reference,
                    controls=campaign["controls"],
                    single_stage=campaign["mode"] == "grouped",
                )
                for i in range(campaign["rounds"])
            ]
            series = {"samples": rows}
            if manager != "native":
                series["median_seconds"] = median(x["elapsed_ns"] for x in rows) / 1e9
            if all(x["wall_ns"] for x in rows):
                series["wall_median_seconds"] = median(x["wall_ns"] for x in rows) / 1e9
            results[str(jobs)] = series
        summary[manager] = results
    return summary


def verify_local(root, handoff):
    """Reopen a single Praxic trial and compare it with a five-mesh handoff."""
    data = parse((root / "parallel.json").read_bytes())
    cpus, jobs = data["cpus"], data["jobs"]
    require(
        type(jobs) is int
        and jobs in (1, 4)
        and isinstance(cpus, list)
        and all(type(cpu) is int for cpu in cpus)
        and len(set(cpus)) == len(cpus) == 4,
        "Expected four distinct CPUs and one or four jobs",
    )
    require(data.get("engine") in RECORDED_ENGINES, "Expected a recorded manager")
    return check(root, data["engine"], jobs, cpus, grouped.reference(handoff))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", type=Path, required=True, metavar="HANDOFF")
    args = parser.parse_args()
    print(json.dumps(verify_local(args.directory, args.verify), indent=2))

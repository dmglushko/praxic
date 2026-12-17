"""Audit a saved P2 experiment that ran three times through an isolated Slurm controller.

Only the read-only checks remain here. The launcher and the managers it drove are kept on
the dm/lean-workflow-managers branch.
"""

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2]
sys.path.insert(0, str(SOURCE))

from praxic_evidence import performance, poisson_check
from praxic_evidence.engines import receipts
from praxic_evidence.records import require
from praxic_evidence.science import Science
from praxic_evidence.store import parse

MODES = {
    "aiida": "core.slurm",
    "snakemake": "slurm-executor",
    "nextflow": "slurm-executor",
    "parsl": "SlurmProvider",
}
STUDY = "screened-slab"
SCOPE = "Screened slab, P2, one mesh, h_max=2.0. Recorded quadrature estimate only."
ATTEMPTS = {"fresh": "first", "cached": "second", "duplicate": "first"}


def options(prefix):
    from graph import TOOLS, Options

    return Options(degrees=(2,), tools=TOOLS, prefix=prefix)


def controller(session, jobs):
    """Match the job inventory to actual submissions and launches, allowing no extras."""
    pattern = r"JobId=(\d+) SLUID=(\S+)"
    base = session / "slurm"
    config = (base / "controller.conf").read_text().splitlines()
    require(
        "SLURM_VERSION = 25.11.4" in config and "MinJobAge = 3600 sec" in config,
        "Slurm setup changed",
    )
    submitted = re.findall(
        r"_slurm_rpc_submit_batch_job: " + pattern, (base / "slurmctld.log").read_text()
    )
    launched = re.findall("Launching batch " + pattern, (base / "slurmd.log").read_text())
    require(
        sorted(submitted) == sorted(launched) == sorted((str(i), s) for i, s in jobs)
        and len({i for i, _ in jobs}) == len({s for _, s in jobs}) == len(jobs),
        "Missing, duplicated or unexpected Slurm work",
    )


def inspect(root, project, native):
    from lab import instruments, reference_check, summarize

    data = parse((root / "launch.json").read_bytes())
    require(Path(data["project"]) == project, "This evidence comes from another worktree")
    g = Science(root / "study", study=STUDY)
    plan = g.open_experiment(data["plan"])
    engine = plan.record["engine"]
    require(data["engine"] == engine, "Wrong engine")
    reference = json.loads(native.read_bytes())
    runs = parse((root / "study" / "runs.json").read_bytes())
    require(set(runs) == set(ATTEMPTS), "Incomplete Slurm experiment")
    rows, jobs, producers = {}, [], {}
    opt = options(Path(data["prefix"]))
    for mode in ATTEMPTS:
        rid = runs[mode]
        report = plan.report(rid)
        attempt = Path(parse(g.store.blob(g[rid]["plan"]))["run_dir"]).parent
        edges = receipts.check(g.store, report, attempt)
        projection = parse(g.store.blob(g[rid]["receipts"]))
        mapping = projection["slurm"]["tasks"]
        ids = sorted({(t["job_id"], t["sluid"]) for t in mapping.values()})
        nodes = report["nodes"]
        require(
            set(nodes) == set(mapping)
            and len(nodes) == 9
            and len(ids) == (1 if engine == "parsl" else 9)
            and all(
                row[mode] and row["allocation"]["affinity"] == [data["cpu"]]
                for row in nodes.values()
            ),
            "Unexpected task or placement counts",
        )
        jobs.extend(ids)
        if mode == "fresh":
            producers = nodes
        for name, row in nodes.items():
            first = producers[name]
            require(
                all(row[k] == first[k] for k in ("execution", "producer", "worker"))
                and {k: g[v]["blob"] for k, v in row["outputs"].items()}
                == {k: g[v]["blob"] for k, v in first["outputs"].items()}
                and (row["result"] == first["result"]) == (mode != "cached")
                and row["facts"]["slurm"] == first["allocation"]["slurm"]
                and (row["request"] == first["request"]) == (mode != "cached")
                and (row["elapsed_ns"] is not None) == (mode == "fresh")
                and row["allocation"]["slurm"]["job_id"] == mapping[name]["job_id"],
                f"Wrong producing or scheduling identity for {name}",
            )
        summary = summarize(g.store, report)
        reference_check(summary, reference)
        observed = instruments(g.store, report, summary, opt.tools)
        row = poisson_check.check(g.store, report, 2, hdf5=True)
        require(
            row["l2_rel_ceil_ppb"] == row["element_l2_rel_ceil_ppb"] == 165623,
            "Unexpected P2 measurement",
        )
        rows[mode] = {
            "id": rid,
            "jobs": len(ids),
            "edges": edges,
            "tasks": len(mapping),
            "slurm": mapping,
            "sha256": summary["rows"]["2"]["sha256"],
            "observations": observed,
            "ceiling_ppb": row["l2_rel_ceil_ppb"],
            "relative_residual": row["relative_residual"],
        }
    controller(root / "session", jobs)
    return data, g, plan, rows


def audit(root, project, native):
    """Recheck the saved runs, ReFrame decisions and Lean conclusion without new records."""
    data, g, plan, rows = inspect(root, project, native)
    engine = data["engine"]
    toolchain = Path(data["prefix"]) / "lean/lean-4.37.0-linux"
    checks = parse((root / "checks.json").read_bytes())
    for mode, row in rows.items():
        sample = performance.sample(g.store, plan.report(row["id"]))
        rid_check = checks[mode]
        decision = performance.inspect_check(g.store, rid_check)
        require(
            g[rid_check]["samples"] == performance.links([sample])
            and g[rid_check]["passed"] == decision["eligible"] == (mode == "fresh"),
            "Unexpected ReFrame eligibility or producer",
        )
        row["reframe"] = rid_check
    saved = parse((root / "report.json").read_bytes())
    pin, target = saved["snapshot"], saved["conclusion"]
    require(saved["runs"] == rows and saved["plan"] == plan.id, "Changed study summary")
    replay = g.replay(target, toolchain=toolchain, snapshot=pin)
    trace = g.trace(target, snapshot=pin)
    require(
        replay["ok"]
        and replay["live"]["supported"]
        and all(row["id"] in trace["records"] for row in rows.values()),
        "Failed measurement replay or provenance check",
    )
    report = {
        "engine": engine,
        "scheduler": MODES.get(engine, "loopback-v1"),
        "plan": plan.id,
        "runs": rows,
        "snapshot": pin,
        "conclusion": target,
    }
    require(report == saved, "Inconsistent verification result")
    print(
        engine, report["scheduler"], sum(row["jobs"] for row in rows.values()), "jobs", target, pin
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Saved trial directory with launch.json")
    parser.add_argument("--project", type=Path, required=True, help="Poisson worktree used")
    parser.add_argument("--native", type=Path, required=True, help="Reference native/summary.json")
    args = parser.parse_args()
    project = args.project.resolve()
    sys.path[1:1] = [str(project / "python"), str(project / "scripts/praxic_trial")]
    audit(args.root.resolve(), project, args.native)


if __name__ == "__main__":
    main()

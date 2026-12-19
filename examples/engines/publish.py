"""Build the portable, path-free comparison data from the private field-trial audit.

The audit that produced ``results.json`` reopened receipts from six retired
managers. It and the Slurm task check live in Praxic revision d50d0d5.
"""

import argparse
import itertools
import json
from pathlib import Path
from statistics import median

from praxic_evidence.graph import View
from praxic_evidence.records import require
from praxic_evidence.science import Science
from praxic_evidence.store import Store, digest

# Managers in the saved comparison.
MANAGERS = ("poisson", "parsl", "snakemake", "redun", "nextflow", "aiida")
TOOLS = ("adiak", "hwloc", "reframe", "spack")


def read(path):
    return json.loads(path.read_bytes())


def profiles():
    for k in range(len(TOOLS) + 1):
        for names in itertools.combinations(TOOLS, k):
            yield "+".join(names) or "bare", set(names)


# Order of the saved timing, parallel and grouped campaigns.
ENGINES = (*MANAGERS, "local", "native")


def select(row, *fields):
    return {key: row[key] for key in fields}


def seconds(samples):
    require(all(type(x) is int and x > 0 for x in samples), "Invalid duration")
    return {"median_s": median(samples) / 1e9, "rounds_ns": samples}


def serial(series):
    result = {}
    for manager in ENGINES:
        rows = series[manager]["samples"]
        require(len(rows) == len(ENGINES), "Missing timing round")
        entry = {k: seconds([row[k + "_ns"] for row in rows]) for k in ("cold", "warm")}
        if manager != "native":
            entry["serial_commands"] = seconds([sum(r["command_ns"].values()) for r in rows])
        result[manager] = entry
    return result


def paired(series):
    result = {}
    for manager in ENGINES:
        pair = {}
        for jobs in ("1", "4"):
            group = series[manager][jobs]
            rows = group["samples"]
            require(len(rows) == len(ENGINES), "Missing paired experiment")
            pair[jobs] = seconds([row["wall_ns"] for row in rows])
            if "solver_peak" in rows[0]:
                for field in ("solver_peak", "command_peak", "effective_jobs"):
                    pair[jobs][field] = [row[field] for row in rows]
            elif jobs == "4":
                pair[jobs]["native_solver_cpus"] = [
                    row.get("native", row)["solver_cpus"] for row in rows
                ]
        pair["median_paired_ratio"] = median(
            x / y for x, y in zip(pair["1"]["rounds_ns"], pair["4"]["rounds_ns"], strict=True)
        )
        result[manager] = pair
    return result


def matrix(rows):
    expected = {(m, name) for m in MANAGERS for name, _ in profiles()}
    require(
        len(rows) == len(expected) and {(r["engine"], r["profile"]) for r in rows} == expected,
        "Expected all tool combinations",
    )
    versions = {r["engine"]: r["version"] for r in rows}
    require(
        all(len(r["command_ns"]) == 14 for r in rows)
        and len({r[k] for r in rows for k in ("cold_id", "warm_id")}) == 2 * len(rows),
        "Missing stages or duplicated results",
    )
    require(all(r["version"] == versions[r["engine"]] for r in rows), "Mixed engine versions")
    matches = [item for row in rows for item in row["common_libraries"]]
    require(matches and all(d == matches[0] for d in matches), "Inconsistent library overlap")
    checks = sum("reframe" in row["profile"].split("+") for row in rows)
    return {
        "versions": versions,
        "pairs": len(rows),
        "fresh_stages": sum(len(r["command_ns"]) for r in rows),
        "reused_stages": sum(len(r["command_ns"]) for r in rows),
        "rejected_cross_degree_inputs": 5 * len(rows),
        "reframe_fresh_pass": checks,
        "reframe_cached_ineligible": checks,
        "adiak_with_spack": {"solves": len(matches), **matches[0]},
        "submissions": [select(r, "engine", "profile", "cold_id", "warm_id") for r in rows],
    }


def science(root, audit):
    before = audit["handoff"]
    change = read(root / "revised/report.json")
    key = before["conclusion"]
    require(
        key == change["conclusion"] and change["previous_snapshot"] == before["snapshot"],
        "Unrelated review",
    )
    data = {
        "conclusion": key,
        "threshold": change["threshold"],
        "original_snapshot": before["snapshot"],
        "corrected_snapshot": change["snapshot"],
        "status": change["status"],
        "old_upper": change["old_upper"],
        "premise": change["premise"],
        "proof": change["proof"],
        "measurements": [
            {
                **select(r, "h_max", "n_nodes", "n_elements", "l2_rel", "manager_run"),
                **select(
                    d,
                    "case_id",
                    "solution",
                    "reported_ppb",
                    "lower_1e15",
                    "upper_1e15",
                    "upper_ceil_ppb",
                    "difference_ppb",
                ),
            }
            for r, d in zip(before["rows"], change["rows"], strict=True)
        ],
    }
    for name in ("revised", "corroborated"):
        place = root / name
        if name == "corroborated" and not place.exists():
            continue
        report = read(place / "report.json")
        store = Store(place / "handoff")
        view = View(store)
        view.require_complete()
        graph = Science(store)
        trace = graph.trace(key, snapshot=report["snapshot"], files=True)
        stored = read(place / "replay.json")
        replay = stored if name == "corroborated" else stored["conclusion"]
        live = [r for r in replay["proofs"] if r["current"]]
        require(
            report["conclusion"] == replay["target"] == key
            and replay["snapshot"] == report["snapshot"] == view.snapshot
            and replay["pinned"]
            and replay["ok"]
            and replay["live"]["supported"]
            and not trace["missing"]
            and not trace["missing_blobs"],
            "Unexpected support or incomplete handoff",
        )
        data[name] = {
            "snapshot": view.snapshot,
            "records": len(view.inventory),
            "trace_records": len(trace["records"]),
            "toolchain": replay["toolchain"],
            "accepted": len(replay["proofs"]),
            "live": len(live),
            "threshold_proofs": graph.status(change["threshold"])["supports"],
            "workers": len(view.by_kind["worker"]),
            "steps": len(view.by_kind["scheduled_step"]),
        }
        if name == "corroborated":
            require(report["previous_snapshot"] == change["snapshot"], "Different moment study")
            data[name].update(select(report, "external", "withdrawals"))
        else:
            require(
                stored["comparison"]["ok"]
                and stored["comparison"]["live"]["supported"]
                and stored["false_threshold"]["ok"]
                and not stored["false_threshold"]["live"]["supported"],
                "Unexpected comparison or negative control",
            )
            data[name].update(select(report, "comparison", "false_threshold"))
    return data


def build(root, raw):
    audit = json.loads(raw)
    campaigns = {}
    for name, item in audit["campaigns"].items():
        revisions = set(item["poisson"].values())
        require(len(revisions) == 1, "Mixed Poisson revisions")
        campaigns[name] = {
            "praxic": item["praxic"],
            "poisson": revisions.pop(),
            "cpus": item["settings"]["cpus"],
            "started_ns": item["started_ns"],
        }
    for name in ("timing", "parallel", "grouped"):
        actual = audit["campaigns"][name]["settings"]
        require(
            tuple(actual["engines"]) == ENGINES
            and actual["controls"]
            and actual["rounds"] == len(ENGINES)
            and actual["mode"] == name,
            "Order-balanced controls missing",
        )
    result = {
        "audit_sha256": digest(raw),
        "campaigns": campaigns,
        "baseline": select(audit["native"], "limit_ppm", "cold", "warm"),
        "matrix": matrix(audit["matrix"]),
        "numerical": select(
            audit["numerical"], "counts", "libraries", "max_relative_residual", "runs"
        ),
        "serial": serial(audit["timing"]),
        "parallel": paired(audit["parallel"]),
        "grouped": paired(audit["grouped"]),
        "switch": audit["switch"],
        "overlap": {k: select(v, "affinity", "overlap_ns") for k, v in audit["overlap"].items()},
        "acceptance": {
            k: select(
                v,
                "l2_rel",
                "changed_files",
                "fresh_after_analysis",
                "fresh_after_binary",
                "solver_attempts",
                "refined_ppb",
                "cpu_match",
                "cpu_vary",
                "instrumentation",
            )
            for k, v in audit["acceptance"].items()
        },
        "batch": audit["batch"],
        "science": science(root, audit),
    }
    if "cost" in audit:
        rows = audit["cost"]["pairs"]
        result["cost"] = {
            "cpus": audit["cost"]["cpus"],
            "pairs": rows,
            "medians_s": {
                field.removesuffix("_ns"): median(r[field] for r in rows) / 1e9
                for field in rows[0]
                if field.endswith("_ns")
            },
            "median_paired_difference_s": median(row["adiak_ns"] - row["plain_ns"] for row in rows)
            / 1e9,
        }
    # Keep the distribution independent of private log names and local paths.
    require("/home/" not in json.dumps(result), "Unexpected local path in public data")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = build(args.study, (args.study / "results.json").read_bytes())
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print("Comparison", digest(args.output.read_bytes()))
    print("Revised inventory", result["science"]["corrected_snapshot"])


if __name__ == "__main__":
    main()

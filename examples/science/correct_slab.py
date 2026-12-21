"""Revisit the upper-bound premise on an independent copy of the five-mesh study."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from examples.science import handoff, slab_integral
from praxic_evidence import dispatch, poisson_check, tables
from praxic_evidence.graph import View
from praxic_evidence.policy import Policy
from praxic_evidence.records import require
from praxic_evidence.science import Science, quantity, readout
from praxic_evidence.store import Store, canonical, digest, parse


def inputs(report):
    return {
        label: report["nodes"][node]["outputs"]["out.h5"]
        for label, node in (("mesh.h5", "import_mesh"), ("solution.h5", "p2_build_solution"))
    }


def integrate(store, original, cpu):
    """Submit one independent, fresh analysis of each original pair of artifacts."""
    results = []
    for row in original:
        run = dispatch.inspect_run(store, row["manager_run"])
        poisson_check.check(store, run, 2, hdf5=True)
        stage = dispatch.Stage(
            "integrate",
            {
                "name": "integrate",
                "argv": [sys.executable, "-I", "-B", "slab_integral.py"],
                "code": ["slab_integral.py"],
                "inputs": inputs(run),
                "outputs": ["bounds.json"],
            },
        )
        submission = dispatch.prepare(
            store,
            "slab-integrals",
            row["case_id"],
            [stage],
            cwd=HERE,
            policy=Policy(placement={"cpus": [cpu]}),
            parents=[run["id"]],
        )
        saved = submission.run()
        require(saved["nodes"]["integrate"]["fresh"], "Expected a new independent analysis")
        results.append(saved["id"])
    return results


def rounded(result):
    return f"(({readout(result)} + 999999) / 1000000)"


def register(science, prior, original, bounds, experiment, toolchain):
    target = prior["statement"]
    downstream = prior["downstream"]
    scope = science[target]["scope"]
    upper = prior["assumptions"]["upper"]
    require(science.status(upper)["usable"], "Original premise is unavailable")
    require(len(bounds) == len(original) == len(prior["cases"]) == 5, "Expected five meshes")
    low, high, old, comparisons, rows = [], [], [], [], []
    for base, row, case in zip(original, bounds, prior["cases"], strict=True):
        mesh = base["case_id"]
        measurement = science[case["error_result"]]
        require(
            row["case_id"] == case["case_id"] == measurement["case_id"] == mesh
            and measurement["metric"] == "l2_rel_ceil_ppb"
            and measurement["experiment"] == prior["experiment"]
            and row["solution"] == base["sha256"]["solution"],
            "Mismatched original and independent measurements",
        )
        old.append(measurement["id"])
        low.append(science.result(experiment, mesh, "lower_1e15"))
        high.append(science.result(experiment, mesh, "upper_1e15"))
        k = row["upper_ceil_ppb"]
        require(k == row["lower_ceil_ppb"], "The interval straddles a ppb boundary")
        delta = k - measurement["value"]
        op = "<" if delta > 0 else "=" if delta == 0 else ">"
        comparisons.append(
            f"({rounded(low[-1])} = {k} ∧ {rounded(high[-1])} = {k} ∧ {readout(old[-1])} {op} {k})"
        )
        rows.append(
            {
                **row,
                "reported_ppb": measurement["value"],
                "difference_ppb": delta,
                "reported_result": old[-1],
                "lower_result": low[-1],
                "upper_result": high[-1],
            }
        )
    require(any(row["difference_ppb"] > 0 for row in rows), "No ceiling underestimate to correct")

    def decide(text, statement, premises):
        claim = science.hypothesis(text, statement, scope=scope)
        rewrites = ", ".join(f"h{i}" for i in range(len(premises)))
        proof = science.prove(
            claim, f"by rw [{rewrites}] <;> decide", using=premises, toolchain=toolchain
        )
        require(proof["status"] == "accepted", f"Arithmetic proof failed at {proof['id']}")
        return claim

    comparison = decide(
        "Both outward endpoints give the same integer ceiling on each mesh. "
        "Compare each quadrature reading with that ceiling.",
        " ∧ ".join(comparisons),
        [*low, *high, *old],
    )
    gate = decide(
        "All rounded upper endpoints are strictly below the requested ppb threshold.",
        " ∧ ".join(f"{rounded(r)} < {prior['limit_ppb']}" for r in high),
        high,
    )
    premise = science.assume(
        "The integral enclosures apply to the intended P2 fields and analytic slab reference.",
        " ∧ ".join(
            f"{quantity(key)} ≤ {rounded(bound)}" for key, bound in zip(old, high, strict=True)
        ),
        scope=scope,
        source=HERE / "slab_integral.py",
        locator="Module docstring, Scope of the premise",
        explanation="Assume the saved mesh, P2 representation, mathematical model, integer "
        "integration and outward bounds have their documented meaning. The numerical checker "
        "recomputes the intervals. Lean verifies the deductions from this correspondence.",
    )
    science.accept(premise, reasoning="Use the documented interval interpretation for this correction.")

    def status():
        return {
            key: science.status(value)["status"]
            for key, value in (("threshold", target), ("downstream", downstream))
        }

    before = status()
    correction = science.retract(
        upper,
        replacement=premise,
        reason="The original quadrature ceilings fall below independently integrated ceilings. "
        "Replace the interpretation, preserving the original readings.",
    )
    after = status()
    require(
        set(before.values()) == {"supported"} and set(after.values()) == {"unsupported"},
        "Withdrawal did not remove both old applications",
    )
    proof = science.prove(
        target,
        """by
  rcases h0 with ⟨a,b,c,d,e⟩
  rcases h1 with ⟨k,l,m,n,o⟩
  exact ⟨Int.lt_of_le_of_lt a k, Int.lt_of_le_of_lt b l, Int.lt_of_le_of_lt c m,
         Int.lt_of_le_of_lt d n, Int.lt_of_le_of_lt e o⟩""",
        using=[premise, gate],
        toolchain=toolchain,
    )
    require(proof["status"] == "accepted", f"Replacement proof failed at {proof['id']}")
    restored = status()
    final = science.status(downstream)
    require(
        before == restored and final["supports"] == [prior["proofs"]["downstream"]["id"]],
        "The original downstream proof did not recover",
    )
    note = science.note(
        "The discrete quadrature estimates remain valid observations. They are unsafe as "
        "upper bounds on integrated error. The correction adds five analyses of the saved "
        "fields. No solver was rerun.",
        about=[comparison, correction, experiment, target, downstream],
    )
    return {
        "conclusion": downstream,
        "threshold": target,
        "note": note,
        "correction": correction,
        "old_upper": upper,
        "premise": premise,
        "proof": proof["id"],
        "gate": gate,
        "comparison": comparison,
        "false_threshold": prior["false_threshold"],
        "previous_snapshot": prior["trace"]["snapshot"],
        "snapshot": science.status(downstream)["snapshot"],
        "original_table": prior["table"],
        "new_table": science[experiment]["table"],
        "status": {"before": before, "withdrawn": after, "restored": restored},
        "rows": rows,
    }


def correct(source, destination, toolchain, cpu):
    prior = parse((source / "evidence/report.json").read_bytes())
    require(prior["limit_ppb"] == 1_000_000, "This review covers the 0.1% slab study")
    key = (source / "handoff/conclusion.id").read_text().strip()
    pin = (source / "evidence/inventory.sha256").read_text().strip()
    require(key == prior["downstream"] and pin == prior["trace"]["snapshot"], "Wrong source study")
    destination.mkdir(parents=True, exist_ok=False)
    project = destination / "project"
    handoff.export(source / "handoff", key, project, snapshot=pin)
    store = Store(project)
    store.init()
    science = Science(store, study="slab-review")
    original = tables.read(store, prior["table"])["metrics"]
    runs = integrate(store, original, cpu)
    experiment = science.from_runs(
        runs,
        node="integrate",
        output="bounds.json",
        text="Outward bounds from polynomial moments on the five saved P2 fields",
        scope=science[key]["scope"],
    )
    bounds = science.manifest(experiment)["metrics"]
    data = register(science, prior, original, bounds, experiment, toolchain)
    handoff.export(project, key, destination / "handoff", snapshot=data["snapshot"])
    (destination / "report.json").write_text(json.dumps(data, indent=2) + "\n")
    (destination / "inventory.sha256").write_text(data["snapshot"] + "\n")
    return data


def review_links(view, data):
    """Derive the sidecar's references and arithmetic targets from the pinned study."""
    earlier = [
        key
        for key in view.inventory
        if view.get(key).get("study", "").split("/")[0] not in {"slab-review", "slab-integrals"}
    ]
    require(digest(canonical(earlier)) == data["previous_snapshot"], "Different original inventory")
    require(
        data["status"]
        == {
            step: dict.fromkeys(("threshold", "downstream"), status)
            for step, status in (
                ("before", "supported"),
                ("withdrawn", "unsupported"),
                ("restored", "supported"),
            )
        },
        "Different withdrawal history",
    )
    correction = view.get(data["correction"])
    require(
        correction["kind"] == "science_change"
        and correction["target"] == data["old_upper"]
        and correction["replacement"] == data["premise"],
        "Different premise correction",
    )
    rows = data["rows"]
    require(len(rows) == 5, "Expected exactly five cases")
    old = [row["reported_result"] for row in rows]
    low = [row["lower_result"] for row in rows]
    high = [row["upper_result"] for row in rows]
    experiments = {view.get(key)["experiment"] for key in [*low, *high]}
    note = view.get(data["note"])
    require(
        len(experiments) == 1
        and note["kind"] == "note"
        and set(note["parents"])
        == {data[k] for k in ("comparison", "correction", "threshold", "conclusion")} | experiments,
        "Different scientific note",
    )
    comparisons = []
    for row in rows:
        k = row["upper_ceil_ppb"]
        op = "<" if row["reported_ppb"] < k else "=" if row["reported_ppb"] == k else ">"
        comparisons.append(
            f"({rounded(row['lower_result'])} = {k} ∧ {rounded(row['upper_result'])} = {k} "
            f"∧ {readout(row['reported_result'])} {op} {k})"
        )
    largest = max(row["reported_ppb"] for row in rows)
    targets = {
        "threshold": [f"{quantity(key)} < 1000000" for key in old],
        "false_threshold": [f"{quantity(key)} < {largest}" for key in old],
        "old_upper": [f"{quantity(key)} ≤ {readout(key)}" for key in old],
        "gate": [f"{rounded(key)} < 1000000" for key in high],
        "premise": [f"{quantity(k)} ≤ {rounded(v)}" for k, v in zip(old, high, strict=True)],
        "comparison": comparisons,
    }
    for name, clauses in targets.items():
        require(view.get(data[name])["proposition"] == " ∧ ".join(clauses), f"Different {name}")
    degrees = []
    for row in rows:
        expected = view.get(row["reported_result"])
        matches = [
            item["id"]
            for item in view.by_kind["result"]
            if item["experiment"] == expected["experiment"]
            and item["metric"] == "degree"
            and item["case_id"] == expected["case_id"]
        ]
        require(len(matches) == 1, "Missing or ambiguous polynomial degree")
        degrees.append(matches[0])
    require(
        view.get(data["conclusion"])["proposition"]
        == "("
        + " ∧ ".join(targets["threshold"])
        + ") ∧ ("
        + " ∧ ".join(f"{readout(k)} = 2" for k in degrees)
        + ")",
        "Different downstream target",
    )


def verify(project, data, pin, toolchain):
    """Reread the sources, integrate independently at another order, then replay Lean."""
    store = Store(project)
    view = View(store)
    view.require_complete()
    require(view.snapshot == pin == data["snapshot"], "Different record inventory")
    key = (project / "conclusion.id").read_text().strip()
    require(key == data["conclusion"], "Different handoff conclusion")
    review_links(view, data)
    originals = tables.read(view, data["original_table"])["metrics"]
    bounds = tables.read(view, data["new_table"])
    sources = bounds["provenance"]["sources"]
    require(
        len(sources) == 5 and len(view.by_kind["manager_run"]) == 10, "Unexpected run inventory"
    )
    for base, row, new, declared in zip(
        originals, bounds["metrics"], sources, data["rows"], strict=True
    ):
        previous = dispatch.inspect_run(view, base["manager_run"])
        poisson_check.check(view, previous, 2, hdf5=True)
        current = dispatch.inspect_run(view, new["manager_run"])
        setup = view.get(current["submission"])
        require(
            setup["parents"] == [previous["id"]]
            and current["nodes"].keys() == {"integrate"}
            and current["nodes"]["integrate"]["fresh"]
            and setup["stages"]["integrate"]["step"]["inputs"] == inputs(previous),
            "The independent calculation is not linked to the saved mesh and solution",
        )
        files = [view.blob(base["sha256"][name]) for name in ("mesh", "solution")]
        recreated = slab_integral.measure(*(io.BytesIO(b) for b in files))
        recalculated = slab_integral.measure(*(io.BytesIO(b) for b in files), order=29)
        for field, column, table in (
            ("reported_result", "l2_rel_ceil_ppb", data["original_table"]),
            ("lower_result", "lower_1e15", data["new_table"]),
            ("upper_result", "upper_1e15", data["new_table"]),
        ):
            result = view.get(declared[field])
            require(
                result["case_id"] == base["case_id"]
                and result["metric"] == column
                and view.get(result["experiment"])["table"] == table,
                "The sidecar maps a measurement to a different case or table",
            )
        require(
            row["case_id"] == base["sha256"]["mesh"]
            and row["solution"] == base["sha256"]["solution"]
            and canonical(row)
            == canonical(
                {**recreated, "case_id": base["case_id"], "solution": base["sha256"]["solution"]}
            )
            and canonical({k: declared[k] for k in row}) == canonical(row)
            and base["l2_rel_ceil_ppb"] == declared["reported_ppb"]
            and declared["difference_ppb"] == row["upper_ceil_ppb"] - declared["reported_ppb"]
            and row["lower_ceil_ppb"]
            == row["upper_ceil_ppb"]
            == recalculated["lower_ceil_ppb"]
            == recalculated["upper_ceil_ppb"]
            and max(row["lower_1e15"], recalculated["lower_1e15"])
            <= min(row["upper_1e15"], recalculated["upper_1e15"]),
            "Recomputed integral or case differs",
        )
    science = Science(store)
    require(
        science.status(data["old_upper"])["status"] == "superseded"
        and science.status(data["premise"])["status"] == "accepted",
        "Review premise status changed",
    )
    result = {}
    for name in ("conclusion", "comparison", "false_threshold"):
        replay = science.replay(data[name], snapshot=pin, toolchain=toolchain)
        require(
            replay["ok"] and replay["live"]["supported"] == (name != "false_threshold"),
            "Fresh Lean replay disagrees",
        )
        outcomes = [r["outcome"] for r in replay["proofs"]]
        if name == "conclusion":
            live = {p["target"]: p for p in replay["proofs"] if p["current"]}
            require(
                outcomes == ["confirmed_accepted"] * 5
                and sum(p["current"] for p in replay["proofs"]) == 3
                and set(live) == {key, data["threshold"], data["gate"]}
                and live[data["threshold"]]["id"] == data["proof"]
                # Lean reports premises sorted by ID, with results the target names.
                and set(live[data["threshold"]]["using"]) >= {data["premise"], data["gate"]}
                and set(live[data["gate"]]["using"]) >= {r["upper_result"] for r in data["rows"]}
                and data["threshold"] in live[key]["using"],
                "Expected the original downstream proof and two new live deductions",
            )
        else:
            # A rejected term is a diagnostic attempt, so the control has no proof.
            require(
                outcomes == (["confirmed_accepted"] if name == "comparison" else []),
                "Wrong independent comparison or negative control",
            )
        result[name] = replay
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "study", type=Path, help="Directory holding the initial evidence and handoff"
    )
    parser.add_argument("--toolchain", type=Path, required=True)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path, help="Create the revised study in a new directory")
    group.add_argument("--verify", metavar="SNAPSHOT", help="Review a revised study with this pin")
    args = parser.parse_args()
    if args.output:
        data = correct(args.study, args.output, args.toolchain, args.cpu)
        print(json.dumps(data, indent=2))
    else:
        data = parse((args.study / "report.json").read_bytes())
        replay = verify(args.study / "handoff", data, args.verify, args.toolchain)
        print(canonical(replay).decode())


if __name__ == "__main__":
    main()

"""Extend the pinned accuracy conclusion with two fresh whole-field checks."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from praxic_evidence.dispatch import Stage
from praxic_evidence.policy import Policy
from praxic_evidence.records import require
from praxic_evidence.science import Science, quantity, readout
from praxic_evidence.store import parse

from . import handoff

HERE = Path(__file__).resolve().parent
SELECTION = {"node": "range", "output": "reading.json"}
MATCH = ["affinity", "code_digest", "inputs_digest", "executable_digest", "environment"]


def source_files(g, prior):
    """Use only the five typed producer pairs in the prior claim's own trace."""
    trace = g.trace(prior)
    experiments = [
        key
        for key, item in trace["objects"].items()
        if "table" in item and g[item["table"]]["projection"] == "poisson-p2-v1"
    ]
    require(len(experiments) == 1, "Expected one five-mesh Poisson measurement table")
    rows = g.manifest(experiments[0])["metrics"]
    inputs = {}
    for i, row in enumerate(rows):
        for label, node in (("mesh", "import_mesh"), ("solution", "p2_build_solution")):
            key = g.file_result(
                text=f"P2 {label} on mesh {row['case_id']}",
                scope=g[prior]["scope"],
                run=row["manager_run"],
                node=node,
                output="out.h5",
            )
            require(g[key]["sha256"] == row["sha256"][label], "Unexpected solver artifact")
            inputs[f"{label}{i}.h5"] = key
    return inputs


def collect(g, prior, directory, cpu):
    scope = g[prior]["scope"]
    inputs = source_files(g, prior)
    stage = Stage(
        "range",
        {
            "name": "coefficients",
            "argv": [sys.executable, "-I", "-B", "field_range.py"],
            "code": ["field_range.py", "slab_integral.py"],
            "inputs": inputs,
            "outputs": ["reading.json"],
        },
    )
    policy = Policy(
        placement={"cpus": [cpu]},
        reuse={"*": {"mode": "fresh"}},
        comparison={"repetitions": 2, "match": MATCH, "fresh": True},
    )
    path = directory / "policy.json"
    policy.save(path)
    plan = g.plan(
        "Bound the stored P2 fields by their Bernstein coefficients.",
        scope=scope,
        stages=[stage],
        cwd=HERE,
        policy=Policy.load(path),
    )
    first = plan.run("first")
    second = g.open_experiment(plan.id).run("second")
    again = plan.run("first")
    require(plan.report(again)["nodes"]["range"]["duplicate"], "Expected recovery")
    files = [
        plan.file(run, **SELECTION, text=f"Coefficient inventory from run {index}")
        for index, run in enumerate((first, second), 1)
    ]
    require(g.read_file(files[0]) == g.read_file(files[1]), "Independent analyses differ")
    data = parse(g.read_file(files[0]))
    for i, row in enumerate(data["rows"]):
        for label in ("mesh", "solution"):
            require(row[label] == g[inputs[f"{label}{i}.h5"]]["sha256"], "Different input field")
    return {
        "runs": [first, second],
        "plan": plan.id,
        "policy": policy.digest,
        "resumed": again,
        "files": files,
        "inputs": inputs,
        "reading": data,
    }


def compare(g, data, scope):
    plan = g.open_experiment(data["plan"])
    policy = Policy(**plan.record["policy"])
    require(policy.digest == data["policy"], "Changed comparison policy")

    def decision(runs, title, expected):
        exp = g.compare_runs(runs, node="range", policy=policy, text=title, scope=scope)
        key = g.result(exp, "comparison", "eligible")
        verdict = g.manifest(exp)["provenance"]["decision"]
        require(
            g[key]["value"] == int(expected) and verdict["eligible"] is expected,
            f"Unexpected policy decision {verdict}",
        )
        return key

    data["refusal"] = decision(
        [data["resumed"], data["runs"][1]], "Recovered attempt control", False
    )
    data["eligible"] = decision(data["runs"], "Two fresh local readings", True)
    result = []
    for run in data["runs"]:
        result.append(
            {
                name: plan.result(run, **SELECTION, metric=name)
                for name in ("outside", "meshes", "coefficients")
            }
        )
    data["results"] = result


def prove(g, prior, data, toolchain):
    """Keep the observed arithmetic separate from its mathematical interpretation."""
    scope = g[prior]["scope"]
    left, right = data["results"]
    observed = [
        left["outside"],
        data["eligible"],
        right["outside"],
        left["meshes"],
        right["meshes"],
        left["coefficients"],
        right["coefficients"],
    ]
    values = [0, 1, 0, 5, 5, data["reading"]["coefficients"], data["reading"]["coefficients"]]
    require(values[-1] > 0, "No coefficients")
    checks = " ∧ ".join(f"{readout(k)} = {n}" for k, n in zip(observed, values, strict=True))
    evidence = g.hypothesis(
        "Two eligible analyses report zero violations and the same coefficient count on five meshes.",
        checks,
        scope=scope,
    )
    rewrites = ", ".join(f"h{i}" for i in range(len(observed)))
    checked = g.prove(
        evidence, f"by rw [{rewrites}] <;> decide", using=observed, toolchain=toolchain
    )
    require(checked["status"] == "accepted", f"Rejected evidence check {checked.get('code')}")
    x = quantity(left["outside"])
    assumption = g.assume(
        "The 0/1 indicator of a field leaving [0,1] is bounded by the reported violation count.",
        f"0 ≤ {x} ∧ {x} ≤ {readout(left['outside'])}",
        scope=scope,
        source=HERE / "field_range.py",
        locator="coefficients and analyze",
        explanation="Assume the HDF5 fields have the stated P2 numbering and the reader and "
        "integer tests count all outside Bernstein coefficients correctly. On each tetrahedron "
        "the Bernstein weights are nonnegative and sum to one.",
    )
    g.accept(assumption, reasoning="Trust the stated field numbering and reader.")
    require(
        g[data["plan"]]["materials"]["range"]["code"][0]["blob"]
        == g[assumption]["citation"]["sha256"],
        "Cited reader differs from the executed code",
    )
    claim = g.hypothesis(
        "The five P2 fields meet the earlier error threshold and each stays in [0,1]. "
        "The two range checks meet the comparison policy.",
        f"({g[prior]['proposition']}) ∧ {x} = 0 ∧ {readout(data['eligible'])} = 1",
        scope=scope,
    )
    proof = g.prove(
        claim,
        "by\n  refine ⟨h0, Int.le_antisymm ?_ h2.1, h1.2.1⟩\n  "
        "have h := h2.2\n  rw [h1.1] at h\n  exact h",
        using=[prior, evidence, assumption],
        toolchain=toolchain,
    )
    require(proof["status"] == "accepted", f"Rejected combined check {proof.get('code')}")
    g.note(
        "The interpretation of coefficients is conditional. This is a sufficient range "
        "test limited to the five saved fields. The recovered attempt was excluded.",
        about=[claim, assumption, data["refusal"], *data["files"]],
    )
    return {
        "conclusion": claim,
        "prior": prior,
        "assumption": assumption,
        "check": evidence,
        "proof": proof["id"],
    }


def demonstrate(source, destination, snapshot, cpu, toolchain):
    prior = (source / "conclusion.id").read_text().strip()
    destination.mkdir(parents=True, exist_ok=False)
    project = destination / "project"
    handoff.export(source, prior, project, snapshot=snapshot)
    (project / "conclusion.id").rename(project / "prior.id")
    g = Science(project, study="field-range")
    g.store.init()
    data = collect(g, prior, destination, cpu)
    compare(g, data, g[prior]["scope"])
    data.update(prove(g, prior, data, toolchain))
    key = data["conclusion"]
    snap = g.status(key)["snapshot"]
    final = destination / "handoff"
    handoff.export(project, key, final, snapshot=snap)
    reviewer = Science(final)
    trace = reviewer.trace(key, snapshot=snap, files=True)
    require(
        {data["plan"], *data["runs"], *data["inputs"].values()} <= set(trace["records"]),
        "Missing saved evidence in the conclusion trace",
    )
    replay = reviewer.replay(key, snapshot=snap, toolchain=toolchain)
    require(replay["ok"] and replay["live"]["supported"], "Fresh Lean replay failed")
    with tempfile.TemporaryDirectory(dir=destination) as folder:
        tmp = Path(folder) / "withdrawal"
        handoff.export(final, key, tmp, snapshot=snap)
        review = Science(tmp)
        review.store.init()
        review.retract(data["inputs"]["solution0.h5"], reason="What if this input is withdrawn?")
        states = {k: review.status(data[k])["status"] for k in ("prior", "check", "conclusion")}
        require(
            states == {"prior": "supported", "check": "unsupported", "conclusion": "unsupported"},
            f"Unexpected withdrawal effects {states}",
        )
    data.update(
        snapshot=snap, previous_snapshot=snapshot, withdrawal=states, records=len(trace["records"])
    )
    for label, doc in (("report", data), ("trace", trace), ("replay", replay)):
        (destination / f"{label}.json").write_text(json.dumps(doc, indent=2) + "\n")
    (destination / "inventory.sha256").write_text(snap + "\n")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--cpu", type=int, required=True)
    parser.add_argument("--toolchain", required=True, type=Path)
    args = parser.parse_args()
    data = demonstrate(**vars(args))
    print(data["conclusion"], data["snapshot"])


if __name__ == "__main__":
    main()

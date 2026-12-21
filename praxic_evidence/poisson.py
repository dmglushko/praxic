"""A worked conditional deduction over one five-case Poisson workflow manifest."""

import json
import re
from decimal import Decimal

from .records import require, typed
from .science import Science, quantity, readout
from .store import parse

_METRIC = "l2_rel_ceil_ppb"
_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,3})?")


def ceil_ppb(text: str) -> int:
    """Ceiling of the reported decimal times 10⁹, independent of float or Decimal rounding."""
    require(
        isinstance(text, str) and len(text) <= 128 and _DECIMAL.fullmatch(text),
        "Expected a finite nonnegative decimal l2_rel string",
    )
    numerator, denominator = Decimal(text).as_integer_ratio()
    return (numerator * 10**9 + denominator - 1) // denominator


def screened_slab(store, report, *, branch=""):
    """Rebuild the P2 row from the recorded mesh, solver and analysis, without Poisson."""
    from .poisson_check import check

    verified = check(store, report, 2, branch=branch)
    nodes = report["nodes"]

    def output(node, path="out.h5"):
        return typed(store, nodes[branch + node]["outputs"][path], "artifact")

    def request(node):
        return typed(store, nodes[branch + node]["producer"], "request")

    mesh, stats = "import_mesh", "mesh_stats"
    assembly, solve = "p2_assemble_native", "p2_solve_native"
    solution, diff = "p2_build_solution", "p2_diff_solution"
    metric = output("p2_assess", "metrics.json")
    metrics = parse(store.blob(metric["blob"]))
    gmsh = request("gmsh")["argv"]
    meta_artifact = output(solve, "solver-meta.json")
    meta = parse(store.blob(meta_artifact["blob"]))
    run = nodes[branch + solve]
    argv = request(solve)["argv"]
    executable = argv[argv.index("--in") - 1]
    code = {item["path"]: item["blob"] for item in request(solve)["code"]}
    require(
        run["fresh"]
        and meta["executable_digest"] == code[executable]
        and meta["affinity"] == run["facts"]["affinity"]
        and type(meta["elapsed_ns"]) is int
        and meta["elapsed_ns"] > 0,
        "Expected a new solve with the recorded executable and CPU binding",
    )
    hashes = {
        key: output(node)["blob"]
        for key, node in {
            "mesh": mesh,
            "problem": assembly,
            "solver_result": solve,
            "solution": solution,
            "diff": diff,
            "stats": stats,
        }.items()
    }
    return {
        **metrics,
        "sha256": hashes,
        "case_id": hashes["mesh"],
        "manager_run": report["id"],
        "submission": report["submission"],
        "metrics_artifact": metric["id"],
        _METRIC: verified[_METRIC],
        "solver_meta": meta_artifact["id"],
        "execution": run["execution"],
        "solver_elapsed_ns": meta["elapsed_ns"],
        "fresh": True,
        "h_max": gmsh[gmsh.index("h_max") + 1],
    }


def _cases(rows):
    require(len(rows) == 5, "Select exactly five distinct Poisson cases")
    for row in rows:
        expected = ceil_ppb(row.get("l2_rel"))
        require(
            type(row.get(_METRIC)) is int and row[_METRIC] == expected,
            f"Incorrect {_METRIC} for {row['case_id']}",
            "metric_mismatch",
        )
        require(type(row.get("degree")) is int and row["degree"] == 2, "Select P2 cases")


_EXACT = """by
  rcases h0 with ⟨a, b, c, d, e⟩
  rw [a, b, c, d, e, h1, h2, h3, h4, h5] <;> decide"""
_DEGREE = """by
  refine ⟨h0, ?_⟩
  rw [h1, h2, h3, h4, h5] <;> decide"""
_UPPER = """by
  rcases h0 with ⟨a, b, c, d, e⟩
  exact ⟨Int.lt_of_le_of_lt a (by rw [h1]; decide),
         Int.lt_of_le_of_lt b (by rw [h2]; decide),
         Int.lt_of_le_of_lt c (by rw [h3]; decide),
         Int.lt_of_le_of_lt d (by rw [h4]; decide),
         Int.lt_of_le_of_lt e (by rw [h5]; decide)⟩"""


def poisson_trial(
    project, manifest_path=None, *, toolchain, table=None, limit_ppb=1_000_000, study="poisson"
):
    """Run a what-if review including a withdrawal, alternate proof and negative control."""
    require(type(limit_ppb) is int and limit_ppb > 0, "Supply a positive integer limit in ppb")
    graph = Science(project, study=study)
    scope = {"study": study, "error_metric": "ceil(relative L2 * 10^9)", "cases": "manifest rows"}
    require(
        (manifest_path is None) != (table is None), "Choose a measurement table or an external file"
    )
    if table is not None:
        require(graph[table].get("projection") == "poisson-p2-v1", "Expected a Poisson P2 table")
        experiment = graph.from_table(table, text="Five recorded Poisson runs", scope=scope)
    else:
        experiment = graph.experiment(
            manifest_path, text="Five imported Poisson cases", scope=scope
        )
    rows = graph.manifest(experiment)["metrics"]
    _cases(rows)
    require(
        table is not None or all("manager_run" not in row for row in rows),
        "A manager-backed report needs its original store and table ID",
    )
    errors = [graph.result(experiment, row["case_id"], _METRIC) for row in rows]
    degrees = [graph.result(experiment, row["case_id"], "degree") for row in rows]

    def threshold(limit):
        return " ∧ ".join(f"{quantity(key)} < {limit}" for key in errors)

    def correspondence(relation):
        return " ∧ ".join(f"{quantity(key)} {relation} {readout(key)}" for key in errors)

    def prove(target, proof, using, expected="accepted"):
        result = graph.prove(target, proof, using=using, toolchain=toolchain)
        require(
            result["status"] == expected,
            f"Unexpected proof outcome at {result['id']}: {result.get('code', result['status'])}",
            "unexpected_proof",
        )
        if expected == "rejected":
            # A broken build or changed interface is not a negative control.
            output = graph[result["id"]]["message"] + json.dumps(result["diagnostics"])
            require(
                result["code"] == "lean_import"
                and "Tactic `decide` proved that the proposition" in output
                and "is false" in output,
                f"Lean did not identify a false arithmetic obligation at {result['id']}",
                "inconclusive_control",
            )
        return {key: result[key] for key in ("id", "status", "target")}

    exact = graph.assume(
        "Each reported ceiling equals the intended scaled error ceiling for its case.",
        correspondence("="),
        scope=scope,
    )
    graph.accept(exact, reasoning="Assume exact correspondence for this demonstration.")
    statement = graph.hypothesis(
        f"The intended error ceiling is strictly below {limit_ppb} ppb in every selected case.",
        threshold(limit_ppb),
        scope=scope,
    )
    note = graph.note(
        "The interpretation of these measurements is assumed. The solver and the "
        "reference were not verified in Lean. The withdrawal below is a what-if review.",
        about=[experiment, statement],
    )
    proposed = graph.status(statement)
    first = prove(statement, _EXACT, [exact, *errors])
    degree_test = " ∧ ".join(f"{readout(key)} = 2" for key in degrees)
    downstream = graph.hypothesis(
        "The accuracy threshold holds and all five recorded degrees equal two.",
        f"({threshold(limit_ppb)}) ∧ ({degree_test})",
        scope=scope,
    )
    second = prove(downstream, _DEGREE, [statement, *degrees])

    def stage():
        return {
            name: graph.status(key)["status"]
            for name, key in (("statement", statement), ("downstream", downstream))
        }

    before = stage()
    false_limit = max(row[_METRIC] for row in rows)
    control = graph.hypothesis(
        "Negative control at the strict maximum of the five reported ceilings.",
        threshold(false_limit),
        scope=scope,
    )
    rejected = prove(control, _EXACT, [exact, *errors], expected="rejected")
    upper = graph.assume(
        "Each reported ceiling is an upper bound on the intended ceiling for that case.",
        correspondence("≤"),
        scope=scope,
    )
    graph.accept(upper, reasoning="Use the weaker upper bound for the second deduction.")
    change = graph.retract(
        exact, replacement=upper, reason="What if the measurements only give upper bounds?"
    )
    withdrawn = stage()
    alternative = prove(statement, _UPPER, [upper, *errors])
    return {
        "experiment": experiment,
        "table": table,
        "manifest_sha256": graph[experiment]["manifest"],
        "cases": [
            {
                "case_id": row["case_id"],
                "l2_rel": row["l2_rel"],
                _METRIC: row[_METRIC],
                "error_result": error,
                "degree_result": degree,
            }
            for row, error, degree in zip(rows, errors, degrees, strict=True)
        ],
        "statement": statement,
        "downstream": downstream,
        "false_threshold": control,
        "limit_ppb": limit_ppb,
        "false_limit_ppb": false_limit,
        "assumptions": {"exact": exact, "upper": upper},
        "change": change,
        "note": note,
        "proofs": {
            "first": first,
            "downstream": second,
            "false_threshold": rejected,
            "alternative": alternative,
        },
        "stages": {
            "proposed": proposed["role"],
            "checked": before,
            "withdrawn": withdrawn,
            "restored": stage(),
            "false_threshold": graph.status(control)["role"],
        },
        "trace": graph.trace(downstream),
    }

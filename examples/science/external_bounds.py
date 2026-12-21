"""Add an independent interval dataset as a second live support for the same claim."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from praxic_evidence import tables
from praxic_evidence.graph import View
from praxic_evidence.records import require
from praxic_evidence.science import Science, quantity, readout
from praxic_evidence.store import Store, canonical, digest, parse

from . import handoff
from .correct_slab import review_links

WITNESS = Path(__file__).with_name("independent-integrals.json")
SHA256 = "e311925613ba95befc8ac83c6478dd47a3edcc1bc032871f4200f79420518521"
SCALE = 10**18
METRICS = ("numerator_low", "numerator_high", "denominator_low", "denominator_high")


def convert(witness, original, revised):
    """Match external intervals by field identity, then cross-check both methods."""
    require(witness["common_denominator"] == SCALE, "Unexpected integration units")
    rows = []
    for w, src, r in zip(witness["rows"], original, revised, strict=True):
        a, b = w["A"]
        c, d = w["C"]
        n = w["n"]
        require(
            all(type(value) is int for value in (a, b, c, d, n))
            and 0 < a <= b
            and 0 < c <= d
            and w["mesh"] == r["case_id"] == src["sha256"]["mesh"]
            and w["solution"] == r["solution"] == src["sha256"]["solution"]
            and w["h_max"] == src["h_max"]
            and w["archived"] == r["reported_ppb"] == src["l2_rel_ceil_ppb"]
            and 0 < n == r["upper_ceil_ppb"] == r["lower_ceil_ppb"]
            and (n - 1) ** 2 * d < SCALE * a
            and SCALE * b <= n**2 * c
            and r["lower_1e15"] ** 2 * c <= 10**30 * b
            and r["upper_1e15"] ** 2 * d >= 10**30 * a,
            "The field, squared bounds or ceiling differs from the independent evidence",
        )
        rows.append(
            {
                "case_id": w["mesh"],
                "solution": w["solution"],
                **dict(zip(METRICS, (a, b, c, d), strict=True)),
            }
        )
    require(len(rows) == 5, "The reference uses five meshes")
    return {
        "metrics": rows,
        "provenance": {
            "method": "Hermite divided differences, outward intervals at 416 and 512 bits",
            "source_sha256": SHA256,
            "common_denominator": SCALE,
            "source_snapshot": witness["snapshot"],
            "source_conclusion": witness["conclusion"],
        },
    }


def propositions(rows, ids):
    """Keep the meaning of the interval tests separate from their integer evaluation."""
    relations, checks, exact, terms = [], [], [], []
    for row, readings, h, k in zip(rows, ids, "abcde", "fghij", strict=True):
        a, b, c, d = map(readout, readings)
        q = quantity(row["reported_result"])
        n = row["upper_ceil_ppb"]
        relations.append(
            f"((∀ (x : Int), 0 ≤ x → x*x*{d} < {SCALE}*{a} → x < {q}) ∧ "
            f"(∀ (x : Int), 0 ≤ x → {SCALE}*{b} ≤ x*x*{c} → {q} ≤ x))"
        )
        checks.append(f"({n - 1}*{n - 1}*{d} < {SCALE}*{a} ∧ {SCALE}*{b} ≤ {n}*{n}*{c})")
        exact.append(f"{q} = {n}")
        terms.append(
            f"Int.le_antisymm ({h}.2 {n} (by decide) {k}.2) "
            f"(Int.add_one_le_of_lt ({h}.1 {n - 1} (by decide) {k}.1))"
        )
    proof = (
        "by\n  rcases h0 with ⟨a,b,c,d,e⟩\n  rcases h1 with ⟨f,g,h,i,j⟩\n  exact ⟨"
        + ",\n         ".join(terms)
        + "⟩"
    )
    return [" ∧ ".join(cs) for cs in (relations, checks, exact)], proof


def alternate(project, prior, manifest, toolchain):
    graph = Science(project, study="external-integrals")
    target = prior["threshold"]
    scope = graph[target]["scope"]
    file = project / "integrals.json"
    file.write_bytes(canonical(manifest))
    experiment = graph.experiment(file, text="Independent squared integral intervals", scope=scope)
    ids = [[graph.result(experiment, row["case_id"], m) for m in METRICS] for row in prior["rows"]]
    (relation, checks, exact), term = propositions(prior["rows"], ids)
    assumption = graph.assume(
        "The divided-difference intervals give valid tests for these intended error ceilings.",
        relation,
        scope=scope,
        source=WITNESS,
        locator="Five rows, columns A and C",
        explanation="Assume these independent intervals enclose the squared error and reference "
        "norm of the matching stored fields. For nonnegative integer x, strict lower and "
        "weak upper comparisons of the squared ratio give the stated ppb ceiling tests.",
    )
    graph.accept(assumption, reasoning="Trust the independent interval calculation for this mesh.")
    require(graph[assumption]["citation"]["sha256"] == SHA256, "Cited source changed")

    def prove(key, proof, using):
        result = graph.prove(key, proof, using=using, toolchain=toolchain)
        require(
            result["status"] == "accepted", f"Lean rejected {result['id']}: {result.get('code')}"
        )
        return result["id"]

    arithmetic = graph.hypothesis("The two integer tests hold on every row.", checks, scope=scope)
    readings = [ident for group in ids for ident in group]
    rewrites = ", ".join(f"h{i}" for i in range(len(readings)))
    prove(arithmetic, f"by rw [{rewrites}] <;> decide", readings)
    ceilings = graph.hypothesis(
        "Five exact integer ceilings from the external intervals.", exact, scope=scope
    )
    prove(ceilings, term, [assumption, arithmetic])
    added = prove(
        target, "by\n  rcases h0 with ⟨a,b,c,d,e⟩\n  rw [a,b,c,d,e] <;> decide", [ceilings]
    )
    require(
        set(graph.status(target)["supports"]) == {prior["proof"], added},
        "Both independent arguments must remain available",
    )
    return {
        "experiment": experiment,
        "assumption": assumption,
        "arithmetic": arithmetic,
        "ceilings": ceilings,
        "proof": added,
    }


def withdrawals(source, prior, added, pin):
    """Exercise each order in a separate disposable copy, leaving both supports in place."""
    key, target = prior["conclusion"], prior["threshold"]
    paths = [(prior["premise"], prior["proof"]), (added["assumption"], added["proof"])]
    result = []
    for first, last in [paths, paths[::-1]]:
        with tempfile.TemporaryDirectory() as work:
            copy = Path(work) / "copy"
            handoff.export(source, key, copy, snapshot=pin)
            Store(copy).init()
            graph = Science(copy, study="sensitivity")
            graph.retract(first[0], reason="Test the loss of one independent source")
            after = graph.status(key)
            require(
                graph.status(target)["supports"] == [last[1]] and after["status"] == "supported",
                "The remaining proof did not protect the downstream finding",
            )
            graph.retract(last[0], reason="Test loss of both independent sources")
            require(
                graph.status(target)["status"] == graph.status(key)["status"] == "unsupported",
                "The downstream finding outlived all current proofs",
            )
            result.append(
                {
                    "withdrawn": first[0],
                    "remaining_proof": last[1],
                    "after_one": after["status"],
                    "after_both": "unsupported",
                }
            )
    return result


def demonstrate(revised, output, pin, toolchain):
    source = revised / "handoff"
    view = View(Store(source))
    view.require_complete()
    prior = parse((revised / "report.json").read_bytes())
    require(view.snapshot == prior["snapshot"] == pin, "Different revised inventory")
    key = (source / "conclusion.id").read_text().strip()
    require(key == prior["conclusion"], "Different conclusion")
    review_links(view, prior)
    raw = WITNESS.read_bytes()
    require(digest(raw) == SHA256, "Different independent dataset")
    original = tables.read(view, prior["original_table"])["metrics"]
    manifest = convert(parse(raw), original, prior["rows"])
    output.mkdir(parents=True, exist_ok=False)
    project = output / "project"
    handoff.export(source, key, project, snapshot=pin)
    added = alternate(project, prior, manifest, toolchain)
    snapshot = View(Store(project)).snapshot
    saved = output / "handoff"
    inventory = handoff.export(project, key, saved, snapshot=snapshot)
    graph = Science(saved)
    replay = graph.replay(key, snapshot=snapshot, toolchain=toolchain)
    live = {p["id"]: p for p in replay["proofs"] if p["current"]}
    require(
        replay["ok"]
        and replay["live"]["supported"]
        and len(live) == 6
        # Lean reports premises sorted by ID, with results the target names.
        and added["ceilings"] in live[added["proof"]]["using"]
        and set(live[prior["proof"]]["using"]) >= {prior["premise"], prior["gate"]}
        and graph.status(added["assumption"])["status"] == "accepted",
        "Replay did not establish both deductions",
    )
    result = {
        **inventory,
        "previous_snapshot": pin,
        "threshold": prior["threshold"],
        "external": added,
        "moments": {"proof": prior["proof"], "assumption": prior["premise"]},
        "withdrawals": withdrawals(saved, prior, added, snapshot),
    }
    (output / "replay.json").write_bytes(canonical(replay))
    (output / "inventory.sha256").write_text(snapshot + "\n")
    (output / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revised", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--toolchain", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(demonstrate(args.revised, args.output, args.snapshot, args.toolchain), indent=2)
    )


if __name__ == "__main__":
    main()

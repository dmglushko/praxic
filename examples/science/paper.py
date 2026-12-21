"""Replace a cited premise with a checked proof while preserving its historical use."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from praxic_evidence.records import require
from praxic_evidence.science import Science
from praxic_evidence.store import digest

SHA256 = "78106171ebfa8e1fca85a9bf33e3b123f7ac5c4f9945e7a669e9fba3409adea5"
SCOPE = "Integer error components in one common unit"
TRIANGLE = "∀ (x y : Int), Int.natAbs (x + y) ≤ Int.natAbs x + Int.natAbs y"


def example(project, paper, toolchain):
    graph = Science(project, study="cited-bound")
    require(digest(paper.read_bytes()) == SHA256, "Expected the recorded arXiv v1 PDF")
    reference = graph.file_result(
        source=paper, text="Ivanisvili and Mooney, version 1", scope=SCOPE
    )
    source = graph.assume(
        "An integer specialization of the triangle inequality.",
        TRIANGLE,
        source_result=reference,
        locator="Ivanisvili and Mooney, arXiv:1902.02329v1, page 1, equation (1)",
        explanation="Set p = 1 on a one-point space of unit mass. Use integer-valued constants.",
        scope=SCOPE,
    )
    graph.accept(source, reasoning="Use the cited specialization pending a local proof.")
    require(graph[source]["citation"]["sha256"] == SHA256, "Source changed while reading")
    lemma = graph.hypothesis("A bound on the magnitude of an integer sum.", TRIANGLE, scope=SCOPE)
    bound = graph.hypothesis(
        "Components bounded by 10 and 50 give a total magnitude at most 60.",
        "∀ (x y : Int), Int.natAbs x ≤ 10 → Int.natAbs y ≤ 50 → Int.natAbs (x + y) ≤ 60",
        scope=SCOPE,
    )

    def prove(target, proof, using):
        result = graph.prove(target, proof, using=using, toolchain=toolchain)
        require(result["status"] == "accepted", f"Lean rejected the proof: {result.get('code')}")
        return result["id"]

    conditional = prove(lemma, "h0", [source])
    downstream = prove(
        bound, "by intro x y a b; exact Nat.le_trans (h0 x y) (Nat.add_le_add a b)", [lemma]
    )
    before = graph.status(lemma)
    require(
        before["supports"] == [conditional] and graph.status(source)["status"] == "accepted",
        "The cited path must remain conditional",
    )
    local = prove(lemma, "Int.natAbs_add_le", [])
    both = graph.status(lemma)
    require(set(both["supports"]) == {local, conditional}, "Expected two independent proofs")
    withdrawal = graph.retract(
        source, reason="Use only locally checked arithmetic for this result."
    )
    after = graph.status(lemma)
    require(
        after["supports"] == [local]
        and graph.status(bound)["supports"] == [downstream]
        and bound in graph.impact(source)["records"],
        "Lost independent support or history",
    )
    return {
        "paper": reference,
        "citation": graph[source]["citation"],
        "assumption": source,
        "lemma": lemma,
        "downstream": bound,
        "downstream_proof": downstream,
        "withdrawal": withdrawal,
        "supported_paths": {
            "cited": before["supports"],
            "both": both["supports"],
            "after_withdrawal": after["supports"],
        },
        "final": graph.status(bound),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("paper", type=Path)
    parser.add_argument("--toolchain", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(example(args.project, args.paper, args.toolchain), indent=2, ensure_ascii=False)
    )

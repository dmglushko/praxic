"""Declare a small heat-equation study as a persistent logical graph.

Nothing is compiled, solved or proved here. The digests stand for values that
some runner would produce. Run from the repository root:

    python3 -m examples.logical_graph.heat [new-graph.db]
"""

import argparse
import hashlib
import tempfile
from pathlib import Path

from praxic_evidence.logical import EdgeKind, Input, LogicalGraph, Output


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def declare(graph):
    """Code is data: the binary leaves one Execute and enters three others."""
    with graph.transaction():
        graph.add("compiler", version="15.2", description="C++ compiler executable")
        graph.add("solver source", content=digest("u_t = u_xx, implicit Euler"))
        graph.add("build flags", content=digest("-O2"))
        graph.add("libm", version="2.41", description="C math library")
        graph.add("coarse mesh", content=digest("mesh data"))
        # Equal bytes, but a different logical datum with its own future.
        graph.add("fine mesh", content=digest("mesh data"))
        graph.add("parameters", content=digest("dt=0.01 end=1"))
        graph.add("metric script")
        graph.add("exact solution")
        graph.add("checker")
        graph.add("specification", description="The step is stable for every dt > 0")
        graph.add("proof")

        graph.execute(
            "compile",
            [Input("compiler", "program"), Input("solver source", "source"), "build flags"],
            [Output("solver", "binary"), Output("build log", "stderr")],
        )
        for mesh in ("coarse", "fine"):
            graph.execute(
                f"solve {mesh}",
                [
                    Input("solver", "program"),
                    Input(f"{mesh} mesh", "mesh"),
                    Input("parameters", "parameters"),
                    Input("libm", "library", assumption="rounding is far below the mesh error"),
                ],
                [f"{mesh} solution"],
            )
        graph.execute(
            "compare",
            [
                Input("metric script", "program"),
                Input("coarse solution", "approximation"),
                Input("fine solution", "approximation"),
                Input("exact solution", "reference"),
            ],
            ["error"],
        )
        # The proof is an input here only. The numerical results never use it.
        graph.execute(
            "verify",
            [
                Input("checker", "program"),
                Input("solver", "subject"),
                Input("specification", "claim"),
                Input("proof", "proof"),
            ],
            ["verification result"],
        )


def show(title, names):
    print(f"{title}: {', '.join(names) or 'nothing'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("graph", nargs="?", type=Path, help="new file, default temporary")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        path = options.graph or Path(scratch) / "heat.db"
        if path.exists():
            parser.error(f"{path} already exists")
        with LogicalGraph(path, create=True) as graph:
            declare(graph)

        with LogicalGraph(path) as graph:  # Everything below reads the reopened file.
            print("Inputs of 'solve coarse':")
            for edge in graph.incoming("solve coarse"):
                note = f" ({edge.assumption})" if edge.kind is EdgeKind.IGNORES else ""
                print(f"  {edge.position} {edge.role}: {edge.source} [{edge.kind}]{note}")
            show("Data behind the error", graph.upstream("error"))
            route = graph.path("solver source", "error")
            print("One route:", " -> ".join(["solver source", *(edge.target for edge in route)]))

            # Questioning the binary reaches both the numbers and the check.
            show("Affected by the binary", graph.affected("solver"))

            # A new libm keeps its identity. The assumption stops the change.
            impact = graph.impact("libm")
            show("Affected by libm", impact.affected)
            show("Spared by assumption", impact.spared)
            show("Pending after the libm upgrade", graph.update("libm", version="2.42"))

            # Without the assumption for the fine mesh, only that use propagates.
            graph.follow_changes("solve fine", 3)
            show("Pending without one assumption", graph.pending())

            # Someone outside the graph redoes the work and reports back in order.
            for name in graph.pending():
                graph.settle(name, content=digest(f"new {name}"))
            show("Pending after settling", graph.pending())

            print("Data with the coarse mesh bytes:", graph.data(content=digest("mesh data")))
            show("Removing 'verify' takes", graph.remove("verify", cascade=True))
            show("Integrity problems", graph.check())


if __name__ == "__main__":
    main()

"""Run a cooling simulation and print the IDs needed to check the result."""

import argparse
import json
import sys
from pathlib import Path

from praxic_evidence import measurements, records, workflow
from praxic_evidence.store import Store


def simulate(root, run_id):
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root)
    store.init()
    study = "cooling"
    flow = workflow.Workflow(
        store, study, run_id, cwd=Path(__file__).parent, max_steps=4, wall_seconds=30
    )
    levels = []
    half_lives = 1
    sources = {"files": ["state.json"]}
    for level in range(1, 5):
        name = f"level-{level}"
        step = flow.step(
            name,
            [sys.executable, "-B", "cool.py", str(half_lives)],
            code=["cool.py"],
            outputs=["next.json"],
            cache="use",
            **sources,
        )
        if step["status"] != "succeeded":
            raise SystemExit(f"{name}: {step['status']}")
        artifact = step["outputs"]["next.json"]
        reading = measurements.measure(
            store,
            study,
            subject="temperature above ambient",
            case=name,
            unit="mK",
            date="2026-03-01",  # Fixed simulated date keeps decision inputs stable on resume.
            artifact=artifact,
            pointer="/excess",
        )
        excess = reading["value"]
        levels.append(
            {
                "execution": step["execution"],
                "artifact": artifact,
                "measurement": reading["id"],
                "excess": excess,
                "cached": step["cached"],
            }
        )
        if excess <= 2:
            claim = records.equals(store, study, reading["id"], 2)
            stop = records.note(store, study, "Stop at or below 2 mK.", about=[reading["id"]])
            return {"run_id": run_id, "levels": levels, "stop": stop["id"], "claim": claim["id"]}

        half_lives = 2 if excess > 8 else 1
        sources = {
            "inputs": {"state.json": artifact},
            "about": [reading["id"]],
            "reason": f"Observed {excess} mK. Advance two half-lives above 8 mK, one otherwise.",
        }
    raise SystemExit("Still above 2 mK after four levels")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--run-id", default="adaptive")
    args = parser.parse_args()
    print(json.dumps(simulate(args.directory.resolve(), args.run_id), indent=2))

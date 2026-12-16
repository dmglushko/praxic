"""Build a solver comparison in a new directory and print its record IDs."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def build(root):
    root.mkdir(parents=True)
    ids = {"study": "solver"}

    def cli(*args):
        return json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "praxic_evidence",
                    "--root",
                    root,
                    "--study",
                    ids["study"],
                    "--json",
                    *args,
                ]
            )
        )

    def record(*args):
        return cli(*args)["id"]

    cli("init")
    script = str(shutil.copyfile(Path(__file__).with_name("solver.py"), root / "solver.py"))
    methods = ("baseline", "candidate")
    originals = {}
    previous = None
    for name, cases, repetitions in (
        ("clean", ["easy"], 10),
        ("cached", ["easy"], 1),
        ("broken", ["easy", "hard"], 1),
    ):
        plan = {
            "cases": {
                case: {
                    method: {
                        "argv": [sys.executable, "-B", "-S", script, case, method],
                        "code": [script],
                    }
                    for method in methods
                }
                for case in cases
            },
            "repetitions": repetitions,
            "factor": 2,
            "conditions": {"host": "local", "workload": "synthetic"},
        }
        path = root / f"{name}.json"
        path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        revision = ["--supersedes", previous] if previous else []
        target = record("target", path, *revision)
        previous = ids[name + "_target"] = target
        approval = record("approve", target, "--reason", f"Run the {name} example")
        ids[name + "_approval"] = approval

        # The driver logs receipts separately. It never asks the store which runs exist.
        receipts = {"target": target, "attempts": [], "reuses": []}
        for rep in range(1, repetitions + 1):
            for method in methods:
                # Intentionally omit the hard case in the expanded target.
                slot = [
                    target,
                    "--approval",
                    approval,
                    "--case",
                    "easy",
                    "--method",
                    method,
                    "--rep",
                    str(rep),
                ]
                if name == "clean":
                    args = ["trial", *slot, "--token", f"easy-{method}-{rep}"]
                    result = cli(*args)
                    receipts["attempts"].append(result["attempt"])
                    if rep == 1:
                        originals[method] = result["stdout"]
                        if method == "candidate":
                            duplicate = cli(*args)
                            if (
                                not duplicate["duplicate"]
                                or duplicate["attempt"] != result["attempt"]
                            ):
                                raise RuntimeError("Resubmission created another attempt")
                            ids["duplicate_attempt"] = duplicate["attempt"]
                else:
                    reuse = record(
                        "reuse",
                        *slot,
                        "--artifact",
                        originals[method],
                        "--reason",
                        "Replay the first easy case",
                    )
                    receipts["reuses"].append(reuse)

        log = root / f"{name}-receipts.json"
        log.write_text(json.dumps(receipts, indent=2), encoding="utf-8")
        inventory = record("inventory", target, log, "--source", "Demo driver receipts")
        ids[name + "_inventory"] = inventory
        comparison = ["compare", target, "--approval", approval, "--inventory", inventory]
        ids[name] = record(*comparison, "--scope", "fresh")
        if name == "cached":
            ids["recorded"] = record(*comparison, "--scope", "recorded")

    ids["stdout"] = originals["candidate"]
    ids["measurement"] = record(
        "measure",
        "--subject",
        "candidate",
        "--case",
        "easy",
        "--unit",
        "paths",
        "--date",
        "2026-03-01",
        "--artifact",
        ids["stdout"],
        "--pointer",
        "/paths",
    )
    ids["content"] = record("equals", ids["measurement"], "70")
    (root / "ids.json").write_text(json.dumps(ids, indent=2) + "\n", encoding="utf-8")
    return ids


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.directory.resolve()), indent=2))
    except FileExistsError:
        parser.error(f"Choose a new directory. {args.directory} exists.")

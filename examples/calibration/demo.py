"""Build a calibration project in a new directory and print its record IDs."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def build(root, alternate_first):
    root.mkdir(parents=True)

    def cli(*args, study="observations"):
        command = [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            root,
            "--study",
            study,
            "--json",
            *args,
        ]
        return json.loads(subprocess.check_output(command))

    def record(*args, **kwargs):
        return cli(*args, **kwargs)["id"]

    def measure(subject, case, artifact, unit="u", study="observations"):
        return record(
            "measure",
            "--subject",
            subject,
            "--case",
            case,
            "--unit",
            unit,
            "--date",
            "2026-03-01",
            "--artifact",
            artifact,
            "--pointer",
            "/" + case,
            study=study,
        )

    def reference(subject, values):
        path = root / (subject + ".json")
        path.write_text(json.dumps(values), encoding="utf-8")
        artifact = record("import", path)
        assumption = record(
            "assume",
            "--subject",
            subject,
            "--unit",
            "u",
            "--bound",
            "1",
            "--reason",
            "Simulated certificate",
        )
        return artifact, assumption

    cli("init")
    script = shutil.copyfile(Path(__file__).with_name("generator.py"), root / "generator.py")
    run = cli("run", "--code", script, "--", sys.executable, "-B", script)
    ids = {key: run[key] for key in ("request", "execution", "stdout")}
    primary, ids["assumption"] = reference("primary", {"A": 100, "B": 200})
    for case in ("A", "B"):
        ids["estimate_" + case] = measure("estimate", case, run["stdout"])
        ids["reference_" + case] = measure("primary", case, primary)
        ids[case] = record("claim", ids["estimate_" + case], "--limit", "3", study="decision")
        ids["argument_" + case] = record(
            "justify",
            ids[case],
            "--reference",
            ids["reference_" + case],
            "--assumption",
            ids["assumption"],
            study="decision",
        )
    ids["decision"] = record("all", ids["A"], ids["B"], study="decision")
    rows = measure("inventory", "rows", run["stdout"], unit="rows", study="inventory")
    ids["count"] = record("equals", rows, "2", study="inventory")

    def add_alternate():
        artifact, assumption = reference("secondary", {"A": 101})
        ids["alternate_artifact"] = artifact
        ids["alternate_assumption"] = assumption
        ids["alternate"] = measure("secondary", "A", artifact)
        ids["second_argument"] = record(
            "justify",
            ids["A"],
            "--reference",
            ids["alternate"],
            "--assumption",
            assumption,
            study="decision",
        )

    def audit(bound, reason):
        # No link to a claim or certificate. The checker must find the affected cases.
        return record(
            "audit",
            "--subject",
            "primary",
            "--case",
            "A",
            "--unit",
            "u",
            "--bound",
            bound,
            "--reason",
            reason,
            study="review",
        )

    def correct():
        ids["correction"] = audit("2", "Revised certificate for A")

    def save():
        return record("save", ids["decision"], study="decision")

    first, second = (add_alternate, correct) if alternate_first else (correct, add_alternate)
    ids["original"] = save()
    first()
    ids["intermediate"] = save()
    second()
    ids["both"] = save()
    ids["challenge"] = audit("3", "Further uncertainty for A")
    ids["final"] = save()
    return ids


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--alternate-first",
        action="store_true",
        help="Add the second reference before revising the certificate.",
    )
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.directory.resolve(), args.alternate_first), indent=2))
    except FileExistsError:
        parser.error(f"Choose a new directory. {args.directory} exists.")

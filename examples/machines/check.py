"""Preview or exercise an installed machine in a new disposable study."""

import argparse
import json
import time
from pathlib import Path

from praxic import open_study


def check(machine, path, *, run):
    path.mkdir()  # Never open an existing study for this trial.
    with open_study(path, create=True) as study:
        study.template("copy", "cp {x:path} {out}", outputs=["out"])
        study.value("input", "first")
        study.use("copy", name="probe", inputs={"x": "input"})
        options = dict(machine=machine, minutes=2, idle_seconds=30)
        preview = study.submit("probe.out", dry_run=True, **options)
        print(json.dumps(preview["requests"], indent=2))
        if not run:
            return

        submitted = study.submit("probe.out", **options)
        pool = submitted["pool"]
        print(f"Pool {pool} in {path} requested {submitted['jobs']}", flush=True)
        study.value("next", "second")
        study.use("copy", name="addition", inputs={"x": "next"})
        study.add(pool, "addition.out")
        study.close_pool(pool)
        deadline = time.monotonic() + 120
        while (report := study.collect(pool)[pool])["running"]:
            if time.monotonic() >= deadline:
                raise SystemExit(f"Still waiting. Keep {path} and run praxic collect {pool} there")
            time.sleep(0.2)
        if not report["succeeded"] or [study.read(f"{op}.out") for op in ("probe", "addition")] != [b"first", b"second"]:
            raise SystemExit(f"Check the results and logs in {path / report['archive']}")
        print(f"Both results match. Inspect {path / report['archive']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("machine")
    parser.add_argument("path", type=Path, help="a new directory on the worker filesystem")
    parser.add_argument("--run", action="store_true", help="actually submit one job")
    args = parser.parse_args()
    check(args.machine, args.path, run=args.run)

"""Optional Poisson dynamic pool worker entrypoint and CLI shortcut."""

import json
import os
import sys
from pathlib import Path


def pipeline(ctx):
    from poisson_runner import Stage, compare

    probes = int(os.environ.get("TRIAL_PROBES", "16"))
    delay = int(os.environ.get("TRIAL_DELAY", "30"))
    work = Stage.from_cli(
        "work",
        binary=Path.cwd() / "work.py",
        input_flags={"source": "--parent"},
        setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
        output_specs={"out": ".bin"},
    )
    i = compare("case", list(range(probes)))
    shared = ctx.run_stage(work, settings={"name": "mesh", "seed": "0", "delay": delay})
    probe = ctx.run_stage(
        work, inputs={"source": shared}, settings={"name": f"probe{i}", "seed": "0", "delay": delay}
    )
    count = 2 + probe.path.read_bytes()[0] % 4
    j = compare("child", list(range(count)))
    output = ctx.run_stage(
        work, inputs={"source": probe}, settings={"name": f"task{i}_{j}", "seed": "0", "delay": delay}
    )
    return {"value": output.path.read_bytes().hex()}


def evaluate(probes=16, jobs=8, delay=30):
    from .adapters import PoissonAdapter
    from .suite import evaluate_dynamic

    return evaluate_dynamic(PoissonAdapter(), probes=probes, jobs=jobs, delay=delay)


if __name__ == "__main__":
    if __package__:
        print(json.dumps(evaluate()))
    else:
        from poisson_runner import experiment_main

        if "TRIAL_CPU" in os.environ:
            os.sched_setaffinity(0, {int(os.environ["TRIAL_CPU"])})
        sys.exit(experiment_main(pipeline))

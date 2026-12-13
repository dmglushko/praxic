"""Compose two researcher modules in a Praxic experiment and compare smoothing choices.

    python examples/modules/pipeline.py

Each module call is a cached stage, so a second run is all cache hits. Edit
smooth/series.py or bump a module's version and only the affected calls run again.
"""

from pathlib import Path

from praxic import compare, run_experiment
from praxic.modules import check_connection, load_module

HERE = Path(__file__).resolve().parent
smooth = load_module(HERE / "smooth")
score = load_module(HERE / "score")
check_connection(smooth, "smoothed", score, "estimate")  # types must match; categories do not matter


def pipeline(run):
    noisy = run.raw_file(HERE / "data" / "signal.csv", name="signal")
    clean = run.raw_file(HERE / "data" / "clean.csv", name="clean")
    window = compare("window", [1, 5, 9])
    method = compare("method", ["mean", "median"])
    smoothed = smooth.run(run, inputs={"signal": noisy}, settings={"window": window, "method": method})
    errors = score.run(run, inputs={"estimate": smoothed["smoothed"], "reference": clean})
    return {"rmse": errors["errors"].info["rmse"]}


if __name__ == "__main__":
    report = run_experiment(pipeline)
    for branch in report.branches:
        print(f"{branch.choices}  rmse={branch.outputs['rmse']:.4f}")
    print(f"cache hits: {report.cache_hits}, stages run: {report.cache_misses}")

"""Create a local study, a checked observation and a selected, cache-only rerun."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic import (
    Cache, add_study_entry, check_citation, check_figure, cite_result, create_study, export_figure,
    export_table, pack_project, pack_study, restore_project, run_workflow, study_status, write_review_html,
)


def create(root: Path) -> None:
    source = Path(__file__).resolve().parent / "modules"
    with TemporaryDirectory() as tmp:
        package = Path(tmp) / "smoothing.praxic"
        pack_project(source, package, include_inputs=True, protocol=source / "workflow-review.json")
        restore_project(package, root)

    book = root / "study.json"
    create_study(book, "Smoothing a noisy signal")
    add_study_entry(book, "study", "question", "Which filter gives smaller errors for this signal?",
                    files=[("code", "workflow.json"), ("protocol", "review.json")])
    add_study_entry(book, "peak", "hypothesis", "At five samples the median filter will have a smaller "
                    "peak error than the moving average.", depends_on=["study"])

    cache = Cache(root / ".praxic_cache")
    run = root / "runs/first"
    report = run_workflow(root, out=run, cache=cache, record_impact=True)
    review = write_review_html(run, root / "review.json", root / "review.html")
    if review["status"] != "comparable":
        raise RuntimeError("The study did not meet the comparison protocol.")
    columns = {key: key for key in ("series", "method", "window", "rmse", "max_error")}
    if export_table(run, root / "table", columns=columns)["status"] != "exported":
        raise RuntimeError("Missing or incomplete table evidence.")
    export_figure(run, root / "table", root / "figure", x="window", y="rmse", series="method", style="line",
                  title="Smoothing a noisy signal", x_label="Window", x_unit="samples",
                  y_label="Root mean square error", y_unit="signal units")
    if check_figure(run, root / "table", root / "figure")["status"] != "verified":
        raise RuntimeError("The figure did not verify.")

    # Use the saved branch identities rather than a row number in a sorted table.
    points = {b.choices["method"]: b for b in report.branches if b.choices["window"] == 5}
    mean, median = points["mean"], points["median"]
    ref = cite_result(run, branch=median.index, output="rmse")
    with (root / "median-5.json").open("x", encoding="utf-8") as file:
        json.dump(ref, file, indent=2)
    if check_citation(run, root / "median-5.json")["status"] != "verified":
        raise RuntimeError("The saved citation did not verify.")

    rerun = run_workflow(root, cache=cache, out=root / "runs/point", select=ref["choices"],
                         expected_snapshot=report.workflow_evidence["snapshot_id"], require_cached=True)
    if rerun.branches[0].outputs["rmse"] != ref["result"]["value"]:
        raise RuntimeError("The selected point no longer agrees with the original.")

    evidence = [("run", "runs/first/report.json"), ("dataset", "data/signal.csv"), ("dataset", "data/clean.csv")]
    for name, branch, title in (("average-5", mean, "moving average"), ("median-5", median, "median filter")):
        files = evidence + ([("other", "median-5.json")] if branch is median else [])
        peak = branch.outputs["max_error"]
        relation = {}
        if branch is median:
            relation["supports" if peak < mean.outputs["max_error"] else "contradicts"] = ["peak"]
        add_study_entry(book, name, "observation",
                        f"At five samples, the {title} gives an RMSE of {branch.outputs['rmse']:.5f} "
                        f"and a peak error of {peak:.5f}.",
                        files=files, depends_on=["average-5"] if branch is median else ["study"], **relation)

    delta = median.outputs["max_error"] - mean.outputs["max_error"]
    add_study_entry(book, "filter", "claim", f"At five samples the change in peak error from mean to median "
                    f"is {delta:+.5f} for this signal.", depends_on=["average-5", "median-5"],
                    files=[("other", "table/table.csv"), ("other", "table/provenance.json"),
                           ("figure", "figure/figure.svg"), ("other", "figure/provenance.json")])
    if study_status(book)["status"] != "current":
        raise RuntimeError("One of the referenced files has changed.")
    pack_study(book, root / "notes.pack", include=["median-5.json"])
    print(f"Saved {book} and a pack with the citation. The report and datasets stay local.")
    print(f"Reused branch {median.index} with {rerun.cache_hits} cache hits.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Name of a new directory")
    create(parser.parse_args().destination)

"""Smoke test the standalone review installation using only the standard library."""

from hashlib import sha256
from importlib.metadata import requires
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from praxic_review import (
    check_citation, check_figure, check_table, cite_result, compare_reproduction, compare_runs, export_table,
    paired_uncertainty, preset_catalog, review_methods,
)

SEEDS = range(1, 6)
REVIEW = {
    "match": ["case", "seed"], "method": "method", "baseline": "a", "candidate": "b",
    "progress": "step", "quality": "error", "better": "lower", "cost": "calls", "target": 0.1,
}
PROTOCOL = {
    "format": "praxic-review-protocol", "version": 1, "name": "paired", "review": REVIEW,
    "units": {"quality": "absolute error", "cost": "calls"},
    "cases": [{"match": {"case": "sample", "seed": seed}} for seed in SEEDS],
}


def save(run):
    branches = []
    for seed in SEEDS:
        for method, cost in (("a", 10), ("b", 6)):
            values = {"seed": seed, "method": method}
            branches.append({
                "index": len(branches), "choices": {"seed": str(seed), "method": method},
                "choice_values": values, "wall_time_s": 0.0, "error": None, "stages": [],
                "outputs": {**values, "case": "sample", "step": 1, "error": 0.05, "calls": cost + seed},
            })
    report = {
        "saved_run": True, "format_version": 2, "dry_run": False, "total_wall_time_s": 0.0,
        "cache_hits": 0, "reused": 0, "cache_misses": 0, "cache_root": None, "warnings": [],
        "branch_count": len(branches), "branches": branches,
    }
    run.mkdir()
    raw = json.dumps(report, indent=2).replace("\n", "\r\n").encode()
    (run / "report.json").write_bytes(raw)
    return raw


def check_excerpt(root):
    def study(*args):
        return json.loads(subprocess.check_output(["praxic-review", "study", *args, "--json"], cwd=root))

    study("create", "notes.json", "--title", "Filters")
    study("add", "notes.json", "peak", "hypothesis", "Smaller error")
    study("add", "notes.json", "median", "observation", "Larger error", "--contradicts", "peak")
    preview = study("pack", "notes.json", "--id", "peak", "--dry-run")
    assert preview["notebook"]["scope"] == "excerpt"
    assert study("pack", "notes.json", "notes.pack", "--id", "peak") == preview
    assert study("inspect-pack", "notes.pack") == study("restore", "notes.pack", "received") == preview
    status = study("status", "received/study.json")
    assert status["status"] == "current" and status["scope"] == "excerpt"
    assert study("pack", "received/study.json", "again.pack")["notebook"]["scope"] == "excerpt"


def check(root):
    if os.name == "posix":
        check_excerpt(root)
    run, table = root / "run", root / "table"
    raw = save(run)
    citation = cite_result(run, branch=1, output="calls")
    assert citation["result"]["value"] == 7 and citation["report_sha256"] == sha256(raw).hexdigest()
    assert check_citation(run, citation)["status"] == "verified"
    subprocess.run(["praxic-review", "cite", "create", "run", "--branch", "1",
                    "--output", "calls", "--out", "point.json"], cwd=root, check=True)
    subprocess.run(["praxic-review", "cite", "check", "run", "point.json"], cwd=root, check=True)
    columns = {key: key for key in ("case", "seed", "method", "step", "error", "calls")}
    result = export_table(run, table, columns=columns)
    assert result["status"] == "exported", result
    assert result["source_sha256"] == sha256(raw).hexdigest()
    csv = table / "table.csv"
    assert csv.read_bytes().startswith(b"case,seed,method,step,error,calls\r\nsample,1,a,1,0.05,11\r\n")
    assert result["table_sha256"] == sha256(csv.read_bytes()).hexdigest()
    assert check_table(run, table, columns=columns)["status"] == "verified"
    subprocess.run(["praxic-review", "figure", "export", "run", "table", "figure", "--x", "seed",
                    "--y", "calls", "--series", "method", "--style", "line"], cwd=root, check=True)
    assert check_figure(run, table, root / "figure")["status"] == "verified"
    subprocess.run(["praxic-review", "figure", "check", "run", "table", "figure"], cwd=root, check=True)

    if os.name == "nt":
        # A competing empty directory must survive both rename and failure cleanup.
        rename = os.rename
        target = root / "competing"

        def race(src, dst):
            assert not target.exists()
            target.mkdir()
            rename(src, dst)

        with patch("os.rename", race):
            try:
                export_table(run, target, columns=columns)
            except FileExistsError:
                assert target.is_dir() and not list(target.iterdir())
            else:
                raise AssertionError("Replaced competing destination")

    other = root / "copy"
    save(other)
    comparison = compare_runs(run, other, metric="calls", match=["method", "seed"], better="lower")
    assert comparison["status"] == "comparable" and len(comparison["pairs"]) == 10
    assert compare_reproduction(run, other)["status"] == "match"
    review = review_methods(run, **REVIEW)
    assert review["status"] == "comparable" and [p["delta"] for p in review["pairs"]] == [-4] * 5
    uncertainty = paired_uncertainty(run, PROTOCOL, replicate="seed")
    assert uncertainty["status"] == "complete" and uncertainty["groups"][0]["summary"]["mean"] == -4

    protocol = root / "protocol.json"
    protocol.write_text(json.dumps(PROTOCOL), encoding="utf-8")
    output = subprocess.check_output(["praxic-review", "review", run, "--protocol", protocol, "--json"], cwd=root)
    assert json.loads(output)["status"] == "comparable"
    catalog = preset_catalog()
    assert len(catalog) == 7
    for slug in catalog:
        example = root / slug
        subprocess.run(["praxic-review", "preset", "init", slug, example], cwd=root, check=True)
        subprocess.run(["praxic-review", "review", example / "observations.csv", "--protocol",
                        example / "review.json", "--html", example / "review.html"], cwd=root, check=True)
        assert b"color-scheme:only dark" in (example / "review.html").read_bytes()


if __name__ == "__main__":
    assert all("extra ==" in dep for dep in requires("praxic-review") or [])
    for name in ("praxic", "praxic_cache", "mcp", "blake3", "pandas"):
        assert find_spec(name) is None, name
    with TemporaryDirectory() as directory:
        check(Path(directory))

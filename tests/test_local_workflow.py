"""Small commands, local experiment summaries and their saved evidence."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from praxic import Cache, CacheMissError, Stage, compare, experiment_main, run_experiment
from praxic.cli import main


@pytest.fixture
def command(tmp_path):
    path = tmp_path / "transform"
    path.write_text(f"#!{sys.executable}\n" + """
import argparse
import os
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--source", type=Path)
parser.add_argument("--prefix", default="")
parser.add_argument("--out", type=Path)
parser.add_argument("--length", type=Path)
args = parser.parse_args()
text = args.prefix + args.source.read_text() + os.getenv("EXAMPLE_SUFFIX", "")
args.out.write_text(text)
if args.length:
    args.length.write_text(str(len(text)))
""")
    path.chmod(0o755)
    return path


def test_cache_command_shares_requests_with_experiments(tmp_path, command):
    source = tmp_path / "source.txt"
    source.write_text("blue")
    options = dict(inputs={"source": source}, settings={"prefix": "a "}, env={"EXAMPLE_SUFFIX": " bird"})
    cache = Cache(tmp_path / "cache")
    with pytest.raises(CacheMissError):
        cache.run(command, require_cached=True, **options)
    first = cache.run(command, **options)
    assert not first.cached and first.path.read_text() == "a blue bird"
    stage = Stage.from_cli(command.name, binary=command, input_flags={"source": "--source"},
                           setting_flags={"prefix": "--prefix"})

    def pipeline(run):
        return {"result": run.run_stage(stage, **options)}

    report = run_experiment(pipeline, cache=cache, require_cached=True)
    assert report.cache_hits == 1
    assert report.branches[0].outputs["result"].request_key == first.request_key
    source.write_text("red")
    with pytest.raises(CacheMissError):
        cache.run(stage, require_cached=True, **options)
    assert run_experiment(pipeline, cache=cache).cache_misses == 1
    assert cache.run(command, require_cached=True, **options).path.read_text() == "a red bird"
    assert not cache.run(command, **{**options, "env": {"EXAMPLE_SUFFIX": " fox"}}).cached
    assert not cache.run(command, **options, mode="refresh").cached


def test_cache_command_multiple_outputs_and_validation(tmp_path, command):
    source = tmp_path / "source"
    source.write_text("abc")
    cache = Cache(tmp_path / "cache")
    options = dict(inputs={"source": source}, outputs={"out": ".txt", "length": ".n"})
    first = cache.run(command, **options)
    assert {k: a.path.read_text() for k, a in first.items()} == {"out": "abc", "length": "3"}
    assert all(a.cached for a in cache.run(command, **options).values())
    assert cache.run(command, inputs={"source": first["length"]}).path.read_text() == "3"
    with pytest.raises(ValueError, match="distinct"):
        cache.run(command, inputs={"out": source})
    with pytest.raises(ValueError, match="declares"):
        cache.run(Stage.from_cli("test", binary=command), **options)
    with pytest.raises(ValueError, match="repeats"):
        cache.run(command, repeats=0, **options)


def test_cli_exec(tmp_path, capsys):
    source = tmp_path / "fruit.txt"
    source.write_text("pear\napple\n")
    args = ["exec", "sort", "--positional", str(source), "--output", "output=.txt",
            "--env", "LC_ALL=C", "--json", "--cache-dir", str(tmp_path / "cache")]
    assert main([*args, "--require-cached"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    assert not (tmp_path / "cache").exists()
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "MISS"
    assert Path(first["outputs"]["output"]["path"]).read_text() == "apple\npear\n"
    assert main([*args, "--require-cached"]) == 0
    assert json.loads(capsys.readouterr().out) == {**first, "status": "HIT"}
    assert main([*args, "--output", "output=.txt"]) == 2
    assert "distinct" in json.loads(capsys.readouterr().out)["error"]


def test_json_plan_run_and_inspection(tmp_path, capsys, command, monkeypatch):
    monkeypatch.delenv("PRAXIC_PLAN_JSON", raising=False)
    source = tmp_path / "source"
    source.write_text("abc")
    stage = Stage.from_cli("transform", binary=command, input_flags={"source": "--source"})
    cache = Cache(tmp_path / "cache")

    def pipeline(run):
        print("diagnostic text")
        label = compare("case", ["a", "b"])
        return {"label": label, "file": run.run_stage(stage, inputs={"source": source})}

    def execute(*args):
        assert experiment_main(pipeline, argv=["--json", *args], cache=cache) == 0
        captured = capsys.readouterr()
        assert "diagnostic text" in captured.err
        return json.loads(captured.out)

    plan = execute("--count", "--max-branches", "1")
    assert plan["partial"] and plan["new"] == 1
    saved = str(tmp_path / "saved")
    run = execute("--out", saved)
    assert run["status"] == "complete"
    assert (run["branches"], run["executed"], run["cached"]) == (2, 1, 1)
    assert Path(run["report"]) == tmp_path / "saved" / "report.json"
    assert main(["inspect", saved, "--stage", "transform", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["trace"]["stage"] == "transform"
    second = str(tmp_path / "second")
    assert execute("--out", second)["cached"] == 2
    assert main(["measurements", saved, second, "--json"]) == 0
    audit = json.loads(capsys.readouterr().out)
    assert audit["counts"]["fresh"] == 1
    assert audit["requests"][0]["independent_observations"] == 1
    short = execute("--max-branches", "1", "--out", str(tmp_path / "short"))
    assert short["status"] == "partial" and short["branch_limit"] == 1
    assert main(["measurements", short["report"], "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "incomplete"
    assert experiment_main(pipeline, argv=["--max-branches", "0"], cache=cache) == 2


def test_cli_review_protocol(tmp_path, capsys):
    protocol = Path(__file__).resolve().parents[1] / "examples" / "quadrature-review.json"
    source = tmp_path / "runs.csv"
    source.write_text("case,method,panels,absolute_error,evaluations\n"
                      "exp,midpoint,16,0.0003,16\nexp,simpson,4,0.00004,5\n"
                      "x4,midpoint,16,0.0006,16\nx4,simpson,4,0.0005,5\n")
    args = ["review", str(source), "--protocol", str(protocol), "--json"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "comparable"
    assert main([*args, "--budget", "10"]) == 2
    assert "overridden" in json.loads(capsys.readouterr().out)["error"]


def test_lightweight_imports_do_not_load_the_scheduler():
    subprocess.run([sys.executable, "-c", """
import sys
from praxic import Cache, Stage, inspect_run, review_protocol, audit_measurements
assert not set(sys.modules).intersection({"praxic.engine", "praxic.driver", "praxic.pool",
                                          "praxic.report", "praxic.experiment_cli", "mcp", "pandas"})
"""], check=True)


def test_json_run_failure_does_not_report_success(tmp_path, capsys):
    def fail(run):
        print("starting")
        raise RuntimeError("invalid input")

    assert experiment_main(fail, cache=Cache(tmp_path / "cache"), argv=["--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error" and "invalid input" in result["error"]

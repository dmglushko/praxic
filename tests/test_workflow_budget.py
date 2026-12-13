"""Workflow CLI reservations count starts across branches and repeated invocations."""

import json
import os
from pathlib import Path

import pytest

from praxic import _launch_control, load_run, new_config, save_config
from praxic.cli import main

LIMIT = "--max-new-stage-executions"


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("PRAXIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    module = Path("number")
    module.mkdir()
    (module / "module.json").write_text(json.dumps({
        "praxic_module": 1, "name": "number", "version": "1.0.0",
        "runtime": "python", "entry": "number.py",
        "outputs": {"result": {"type": "file", "ext": ".txt"}},
        "settings": {"value": {"type": "int", "default": 0}},
    }))
    (module / "number.py").write_text(f"""
import sys
from pathlib import Path
value = sys.argv[sys.argv.index('--value') + 1]
with open({str(tmp_path / 'calls')!r}, 'a') as log:
    print(value, file=log)
Path(sys.argv[sys.argv.index('--result') + 1]).write_text(value)
""")
    Path("workflow.json").write_text(json.dumps({
        "praxic_workflow": 1, "sweeps": {"n": [1, 2, 3]},
        "nodes": {"shared": {"module": "number"},
                  "vary": {"module": "number", "settings": {"value": {"sweep": "n"}}}},
        "artifacts": {"fixed": "shared.result", "number": "vary.result"},
    }))

    def invoke(*args, out="run", code=0):
        before = _launch_control.active
        result = main(["workflow", "run", ".", "--out", out, "--json", *map(str, args)])
        assert _launch_control.active is before
        data = json.loads(capsys.readouterr().out)
        assert result == code, data
        return data

    return invoke


def test_cold_partial_warm_and_unbounded(run):
    refused = run(LIMIT, 0, code=1)
    assert refused["status"] == "budget_exceeded" and "shared" in refused["message"]
    assert refused["max_new_stage_executions"] == refused["new_stage_executions"] == 0
    assert not Path("calls").exists() and not Path("run").exists()
    limited = run(LIMIT, 2, code=1)
    assert limited["status"] == "budget_exceeded" and limited["new_stage_executions"] == 2
    assert Path("calls").read_text().splitlines() == ["0", "1"]
    full = run()
    assert full["max_new_stage_executions"] is None and full["new_stage_executions"] == 2
    assert len(full["rows"]) == 3
    warm = run(LIMIT, 0, "--summary-only", out="warm")
    assert warm["status"] == "ok" and warm["new_stage_executions"] == 0
    assert "rows" not in warm and len(load_run("warm")) == 3
    assert len(Path("calls").read_text().splitlines()) == 4


def test_config_parallel_dedup_and_repeats(run):
    save_config(Path("praxic.json"), {**new_config(), "launch": {"max_new_stage_executions": 0},
                                     "execution": {"cores": 2, "repeats": 2, "warmup": 1}})
    assert run(code=1)["status"] == "budget_exceeded"
    result = run(LIMIT, 4)
    assert result["new_stage_executions"] == result["max_new_stage_executions"] == 4
    assert result["cache_hits"] + result["reused"] == 2
    assert sorted(Path("calls").read_text().splitlines()) == sorted(list("0123") * 3)
    assert load_run("run").report.configuration["execution"]["cores"] == 2


@pytest.mark.parametrize("lazy", [False, True])
def test_parallel_refusal(run, lazy):
    save_config(Path("praxic.json"), {**new_config(), "execution": {"lazy": lazy, "continue_on_error": True}})
    result = run(LIMIT, 2, "--cores", 3, code=1)
    assert result["status"] == "budget_exceeded" and result["new_stage_executions"] == 2
    assert not Path("run").exists()
    if Path("calls").exists():
        assert len(Path("calls").read_text().splitlines()) <= 2


@pytest.mark.parametrize("kind", ["directory", "file", "symlink", "cache", "default", "nested", "negative"])
def test_preflight(run, kind):
    out = Path("run")
    if kind == "directory":
        out.mkdir()
    elif kind == "file":
        out.write_text("existing")
    elif kind == "symlink":
        out.symlink_to("missing")
    options = {"cache": ["--cache-dir", "run"], "nested": ["--cache-dir", "run/cache"],
               "negative": [LIMIT, -1]}
    assert run(*options.get(kind, []), out=".praxic_cache" if kind == "default" else "run",
               code=2)["status"] == "error"
    assert not Path("calls").exists() and not Path(".praxic_cache").exists()


def test_preserve_saved_run(run):
    run()
    saved = Path("run/report.json").read_bytes()
    assert run("--cache-dir", "cold", code=2)["status"] == "error"
    assert Path("run/report.json").read_bytes() == saved and not Path("cold").exists()


def test_enclosing_launch_control(run, tmp_path, monkeypatch):
    outer = _launch_control.Control(tmp_path, 4, None, False)
    monkeypatch.setattr(_launch_control, "active", outer)
    assert run(LIMIT, 1, code=1)["status"] == "budget_exceeded"
    assert outer.used == 1 and not Path("refused").exists()
    assert run(LIMIT, 3)["new_stage_executions"] == 3
    assert outer.used == 4


def test_snapshot_is_optional_and_compact(run):
    result = run("--record-impact", "--summary-only")
    raw = json.loads(Path("run/workflow-snapshot.json").read_bytes())
    assert result["status"] == "ok" and result["snapshot_id"] == raw["id"]
    assert "rows" not in result
    assert "snapshot_id" not in run(out="plain")
    assert not Path("plain/workflow-snapshot.json").exists()


def test_no_snapshot_for_mid_run_file_drift(run):
    entry = Path("number/number.py")
    with entry.open("a") as file:
        file.write('Path("workflow.json").write_text(Path("workflow.json").read_text().replace("[1, 2, 3]", "[1, 2, 4]"))\n')
    result = run("--record-impact", code=1)
    assert result["status"] == "changed" and "changed" in result["error"]
    assert Path("run/report.json").exists()
    assert not Path("run/workflow-snapshot.json").exists()

"""End-to-end tests with real script processes and both local execution paths."""

import json
from pathlib import Path

import pytest

from praxic.launch import plan_script, run_script
from praxic.launch_cli import main

SCRIPT = r'''
import sys
from pathlib import Path
from praxic import Stage, compare, experiment_main, load_value, python_stage

print("module diagnostic")
log = Path(__file__).with_name("calls")

@python_stage
def seed(inputs):
    with log.open("a") as f:
        f.write("seed\n")
    return 2

def command(call):
    return [sys.executable, "-c",
        "import sys; open(sys.argv[1], 'a').write('command\\n'); open(sys.argv[2], 'w').write('ok')",
        str(log), str(call.outputs["out"])]

stage = Stage("write", command, version="1")

def experiment(run):
    n = load_value(seed(run))
    x = compare("x", list(range(n)))
    return run.run_stage(stage, settings={"x": x})

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment, continue_on_error=True))
'''


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "test ; sweep.py"
    path.write_text(SCRIPT)
    return path


@pytest.mark.parametrize("cores", [1, 2])
def test_adaptive_budget(script, tmp_path, cores):
    opts = dict(cache=tmp_path / "cache")
    plan = plan_script(script, **opts)
    assert plan["ok"] and plan["partial"] and plan["new"] == 1
    assert not (tmp_path / "calls").exists()
    limited = run_script(script, out=tmp_path / "limited", cores=cores, max_new_stage_executions=1, **opts)
    assert limited["status"] == "budget_exceeded"
    assert limited["new_stage_executions"] == 1
    assert (tmp_path / "calls").read_text().splitlines() == ["seed"]
    success = run_script(script, out=tmp_path / "full", cores=cores, max_new_stage_executions=2, **opts)
    assert success["ok"] and success["branches"] == 2 and success["executed"] == 2
    assert Path(success["report"]).is_file()
    cached = run_script(script, out=tmp_path / "cached", cores=cores, max_new_stage_executions=0, **opts)
    assert cached["ok"] and cached["new_stage_executions"] == 0
    assert (tmp_path / "calls").read_text().splitlines() == ["seed", "command", "command"]


@pytest.mark.parametrize("cores", [1, 2])
def test_shared_and_repeated_python(script, tmp_path, cores):
    script.write_text(SCRIPT.replace("n = load_value(seed(run))", 'compare("choice", [1, 2])')
                      .replace('x = compare("x", list(range(n)))', "return seed(run)")
                      .replace("continue_on_error=True", f"cores={cores}, repeats=2, warmup=1"))
    opts = dict(cache=tmp_path / "cache")
    blocked = run_script(script, out=tmp_path / "blocked", max_new_stage_executions=0, **opts)
    assert blocked["status"] == "budget_exceeded"
    assert not (tmp_path / "calls").exists()
    result = run_script(script, out=tmp_path / "shared", max_new_stage_executions=1, **opts)
    assert result["ok"] and result["new_stage_executions"] == 1
    assert result["branches"] == 2 and result["reused"] + result["cached"] == 1
    assert (tmp_path / "calls").read_text().splitlines() == ["seed"] * 3


def test_parallel_command_limit(script, tmp_path):
    script.write_text(SCRIPT.replace("n = load_value(seed(run))", "n = 10"))
    result = run_script(script, out=tmp_path / "out", cache=tmp_path / "cache",
                        cores=4, max_new_stage_executions=2)
    assert result["status"] == "budget_exceeded" and result["new_stage_executions"] == 2
    log = tmp_path / "calls"
    assert not log.exists() or len(log.read_text().splitlines()) <= 2


def test_cli_selection_and_output(script, tmp_path, capsys, monkeypatch):
    script.write_text(SCRIPT.replace("n = load_value(seed(run))", "n = 4"))
    args = [str(script), "--cache", str(tmp_path / "cache"), "--json", "--select", "x=1",
            "--select", "x=2", "--max-branches", "1"]
    marker = tmp_path / "keep"
    marker.write_text("unchanged")
    monkeypatch.setenv("PRAXIC_PLAN_JSON", str(marker))
    assert main(["plan", *args]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["partial"] and plan["branches"] == 1
    assert marker.read_text() == "unchanged"
    args.extend(["--out", str(tmp_path / "out")])
    assert main(["run", *args]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "partial"
    assert main(["run", *args]) != 0
    assert "new directory" in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize("cores", [1, 2])
def test_timeout_stops_stage_group(script, tmp_path, cores):
    script.write_text(SCRIPT.replace('f.write("seed\\n")', '''
        import os, signal, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        f.write(str(os.getpid()))
        f.flush()
        time.sleep(60)'''))
    result = run_script(script, out=tmp_path / "out", cache=tmp_path / "cache", cores=cores, timeout=2)
    assert result["status"] == "timeout"
    pid = int((tmp_path / "calls").read_text())
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        assert stat.read_text().split()[2] in ("Z", "X")


def test_invalid_and_unsupported(script, tmp_path):
    for options in ({"cores": 0}, {"max_new_stage_executions": -1}, {"timeout": float("nan")},
                    {"select": ["no-label"]}, {"max_branches": False}):
        with pytest.raises(ValueError):
            run_script(script, out=tmp_path / "out", **options)
    script.write_text(SCRIPT.replace("continue_on_error=True", "executor=object()"))
    result = run_script(script, out=tmp_path / "out", cache=tmp_path / "cache", max_new_stage_executions=1)
    assert not result["ok"] and "standard local executor" in result["error"]
    script.write_text("print('no experiment_main here')")
    assert not plan_script(script)["ok"]


def test_script_failure_is_not_retried(script, tmp_path):
    script.write_text(SCRIPT.replace("    return 2", '    raise RuntimeError("seed failed")')
                      .replace("continue_on_error=True", "continue_on_error=False"))
    result = run_script(script, out=tmp_path / "out", cache=tmp_path / "cache",
                        cores=2, max_new_stage_executions=4)
    assert not result["ok"] and "seed failed" in result["error"]
    assert result["new_stage_executions"] == 1
    assert (tmp_path / "calls").read_text().splitlines() == ["seed"]


def test_plan_rejects_ignored_argv(script, tmp_path):
    script.write_text(SCRIPT.replace("continue_on_error=True", "argv=[]"))
    result = plan_script(script, cache=tmp_path / "cache")
    assert not result["ok"] and "--count" in result["error"]
    assert not (tmp_path / "calls").exists()

"""Inspect typed sweep points while preserving the original study identities."""

import json
import os
from pathlib import Path

import pytest

from praxic import Cache, load_run, read_config, review_protocol, save_config
from praxic.cli import main
from praxic.measurements import audit_measurements
from praxic.starters import create_project
from praxic.verification import verify
from praxic.workflow import WorkflowError, load_workflow, plan_workflow, run_workflow

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("PRAXIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def cli(capsys):
    def invoke(command, *args, path=EXAMPLE, code=0):
        result = main(["workflow", command, str(path), "--json", *args])
        data = json.loads(capsys.readouterr().out)
        assert result == code, data
        return data

    return invoke


def test_selected_probe_and_original_identities():
    w = load_workflow(EXAMPLE)
    full = plan_workflow(w)
    assert plan_workflow(w, select={}) == full
    assert "selection" not in full and "total_branches" not in full
    select = {"method": "median"}
    plan = plan_workflow(w, select=select)
    assert plan["branches"] == 3 and plan["total_branches"] == full["branches"] == 6
    assert plan["selection"] == select and plan["sweeps"] == full["sweeps"]
    assert not Path(".praxic_cache").exists()

    cache = Cache("cache")
    original = run_workflow(w, cache=cache).to_dict()["branches"]
    probe = plan_workflow(w, select=select, probe_cache=True, cache=cache)["cache"]
    assert probe["partial"] and probe["requests"] == probe["cached"] == 6
    report = run_workflow(EXAMPLE, select=select, out="selected", cache=cache, require_cached=True, cores=2)
    assert report.cache_hits == 6
    saved = json.loads(Path("selected/report.json").read_bytes())
    assert saved["selection"] == {"method": ["median"]}
    assert [b["index"] for b in saved["branches"]] == [1, 3, 5]
    for branch in saved["branches"]:
        for key in ("choices", "choice_values", "decisions"):
            assert branch[key] == original[branch["index"]][key]


@pytest.mark.parametrize("select", [[], {"other": "1"}, {"window": 5}, {"window": ["5"]}, {"window": "05"}])
def test_bad_api_selection(select):
    with pytest.raises(WorkflowError):
        plan_workflow(EXAMPLE, select=select, probe_cache=True)
    with pytest.raises(WorkflowError):
        run_workflow(EXAMPLE, select=select, out="run", record_impact=True)
    assert not Path("run").exists() and not Path(".praxic_cache").exists()


@pytest.mark.parametrize("pairs", [
    ["window"], ["=5"], ["window="], ["unknown=5"], ["window=05"],
    ["window=5", "window=5"], ["method=mean", "method=median"],
])
def test_bad_cli_preflight(cli, pairs):
    args = [arg for pair in pairs for arg in ("--select", pair)]
    for command, options in (("plan", ["--probe-cache"]), ("run", ["--out", "run"])):
        error = cli(command, *args, *options, "--cache-dir", "new/cache", code=2)
        assert error["status"] == "error" and "select" in error["error"]
        assert not Path("run").exists() and not Path("new").exists()


def test_evidence_and_budget(cli):
    args = ("--select", "window=5", "--select", "method=median")
    plan = cli("plan", *args, "--probe-cache")
    assert plan["branches"] == 1 and plan["total_branches"] == 6
    assert plan["selection"] == {"window": "5", "method": "median"}
    assert plan["cache"]["requests"] == plan["cache"]["new"] == 2
    args += ("--expect-settings", plan["settings_sha256"], "--max-new-stage-executions")
    assert cli("run", *args, "0", "--out", "run", code=1)["status"] == "budget_exceeded"
    assert not Path("run").exists()
    cold = cli("run", *args, "2", "--out", "run", "--record-impact")
    assert cold["status"] == "partial" and cold["new_stage_executions"] == 2
    assert cold["selection"] == plan["selection"] and cold["rows"][0]["window"] == 5
    assert cold["snapshot_id"] == json.loads(Path("run/workflow-snapshot.json").read_bytes())["id"]
    warm = cli("run", *args, "0", "--out", "warm", "--summary-only")
    assert warm["status"] == "partial" and "rows" not in warm
    assert warm["new_stage_executions"] == 0 and warm["cache_hits"] == 2

    assert review_protocol("run", EXAMPLE / "workflow-review.json")["status"] == "incomplete"
    Path("checks.json").write_text(json.dumps({
        "format": "praxic-verification-protocol", "version": 1, "name": "smoothing",
        "checks": [{"name": "finite_error", "output": "rmse", "op": ">=", "value": 0}],
    }))
    evidence = verify("run", "checks.json")
    assert evidence["status"] == "incomplete" and "select=" in str(evidence["reasons"])
    audit = audit_measurements("run")
    assert audit["status"] == "incomplete" and audit["reports"][0]["partial"]


def test_starter_settings_guard_limit_and_cache_off(cli, monkeypatch):
    create_project(Path("starter"))
    monkeypatch.chdir("starter")
    args = ("--select", "method=median")
    plan = cli("plan", *args, path=".")
    assert plan["branches"] == 2 and plan["total_branches"] == 4
    config, revision = read_config("praxic.json")
    save_config(Path("praxic.json"), {**config, "cache": {"mode": "off"},
                                     "execution": {"max_branches": 1}}, expected_sha256=revision)
    error = cli("run", *args, "--expect-settings", plan["settings_sha256"], "--out", "run", path=".", code=2)
    assert error["status"] == "error" and "settings changed" in error["error"]
    assert not Path("run").exists() and not Path(".praxic_cache").exists()
    probe = cli("plan", *args, "--probe-cache", path=".")
    assert probe["branches"] == 2 and probe["cache"]["branches"] == 1
    for out in ("run", "again"):
        result = cli("run", *args, "--out", out, path=".")
        assert result["status"] == "partial" and result["branches"] == result["cache_misses"] == 1
        assert result["rows"][0]["method"] == "median"
        saved = load_run(out)
        assert saved.report.configuration["cache"]["mode"] == "off"
        assert next(iter(saved))["result"].path.is_file()
        raw = json.loads((Path(out) / "report.json").read_bytes())
        assert raw["branch_limit"] == 1 and raw["selection"] == {"method": ["median"]}


def test_selection_covering_every_branch_stays_partial(cli, monkeypatch):
    create_project(Path("starter"))
    monkeypatch.chdir("starter")
    path = Path("workflow.json")
    data = json.loads(path.read_bytes())
    data["sweeps"]["step"] = [5]
    path.write_text(json.dumps(data))
    result = cli("run", "--select", "step=5", "--out", "selected", path=".")
    assert result["branches"] == result["total_branches"] == 2
    assert result["status"] == "partial"
    assert audit_measurements("selected")["reports"][0]["partial"]
    full = cli("run", "--out", "full", path=".")
    assert full["status"] == "ok" and full["cache_hits"] == 2
    assert "selection" not in full and "total_branches" not in full

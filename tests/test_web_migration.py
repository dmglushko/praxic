"""Public launch compatibility, draft editing and review actions after retiring Qt."""

import json
from pathlib import Path
import shutil

import pytest

from praxic import cli, studio, web_studio
from praxic.web_studio import Project


@pytest.mark.parametrize("flag,target,view,name", [
    ("--workflow", "flow.json", "experiment", "flow.json"),
    ("--blank", ".", "experiment", ""),
    ("--workspace", ".", "workspace", ""),
    ("--study", "notes.json", "study", "notes.json"),
    ("--module", "module.json", "modules", "."),
    ("--new-module", "filter", "modules", "filter"),
    ("--queue", "queue.json", "queue", "queue.json"),
    ("--new-queue", "new.json", "queue", "new.json"),
    ("--monitor", "batch", "queue", "batch"),
    ("--scope", "machine", "settings", ""),
])
def test_legacy_launchers_route_to_web(tmp_path, monkeypatch, flag, target, view, name):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    seen = []

    def serve(project, port, no_browser):
        assert project.root == tmp_path
        assert port == 8777 and no_browser
        assert project.options["view"] == view
        assert project.options["target"] == name
        assert project.options["create"] == flag.startswith("--new-")
        assert project.options["monitor"] == (flag == "--monitor")
        if flag == "--scope":
            assert project.options["scope"] == "machine"
        seen.append(view)
        return 0

    monkeypatch.setattr(web_studio, "serve", serve)
    args = [flag, target, "--no-browser", "--port", "8777"]
    assert cli.main(["configure", *args]) == 0
    assert studio.main(args) == 0
    assert seen == [view, view]


@pytest.fixture
def example(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return Project(shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "study"))


def test_rebuild_workflow_in_steps_then_plan_and_save(example):
    path = example.workflow
    data = json.loads(path.read_text())
    path.unlink()
    partial = {"nodes": {"smooth": {"module": "smooth"}}, "inputs": data["inputs"]}
    draft = example.request("flow-edit", {"workflow": partial})
    assert "inputs.signal" in draft["modules"]["smooth"]["sources"]["signal"]
    assert not path.exists()
    graph = example.request("flow-edit", {"workflow": data})
    assert example.request("flow-plan", graph)["branches"] == 6
    saved = example.request("save", graph)
    assert saved["workflow"] == data
    with pytest.raises(ValueError, match="changed"):
        example.request("save", graph)


def test_open_nested_workflow_does_not_redirect_other_tabs(example):
    workspace = Project(example.root.parent)
    assert workspace.request("state", {"_directory": "study"})["workflow"]
    assert "workflow" not in workspace.request("state", {})
    with pytest.raises(ValueError):
        workspace.request("state", {"_directory": ".."})


def test_results_revision_pins_citations_points_plots_and_html(example):
    run = example.request("run", {"revision": example.state()["revision"]})["out"]
    result = example.request("report", {"name": run})
    args = dict(name=run, sha256=result["sha256"], branch=1, output="rmse")
    assert example.request("flow-cite", args)["report_sha256"] == args["sha256"]
    assert example.request("flow-point", args)["select"] == {"method": "median", "window": "1"}
    assert example.request("flow-plot", dict(args, x="window", y="rmse", series="method",
                           style="line", x_scale="linear", y_scale="linear", out="plot"))["points"] == 6
    example.request("flow-html", dict(args, protocol="workflow-review.json", out="review.html"))
    assert (example.root / "review.html").is_file()
    with pytest.raises(ValueError, match="changed"):
        example.request("flow-cite", dict(args, sha256="stale"))

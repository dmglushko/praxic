"""Check workspace actions with real local documents and no desktop dependencies."""

import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from praxic import Cache, cite_result, export_figure, export_table, run_workflow
from praxic.web_workspace import request


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", root / "example")

    def call(action, **body):
        return request(SimpleNamespace(root=root), "workspace-" + action, body)

    return root, call


def test_scan_and_revision_guard(workspace):
    root, call = workspace
    item = next(i for i in call("scan")["items"] if i["kind"] == "workflow")
    assert json.loads(call("read", item=item)["text"])["praxic_workflow"] == 1
    (root / item["path"]).write_text("{}")
    with pytest.raises(ValueError, match="Refresh"):
        call("read", item=item)
    with pytest.raises(ValueError):
        call("read", item=dict(item, path="../outside.json"))


def test_handoff_preview_restore_and_paths(workspace):
    root, call = workspace
    item = next(i for i in call("scan")["items"] if i["kind"] == "workflow")
    expected = call("preview", item=item)
    assert sum(not f["included"] for f in expected["files"]) == 2
    params = dict(item=item, archive="copy.praxic", expected=expected)
    with pytest.raises(ValueError, match="changed"):
        call("pack", include_inputs=True, **params)
    call("pack", **params)
    assert call("inspect", archive="copy.praxic") == expected
    (root / "link").symlink_to(root.parent, target_is_directory=True)
    inputs = {f["input"]: "example/" + f["path"] for f in expected["files"] if not f["included"]}
    for path in ("../escape", "/tmp/escape", "link/escape"):
        with pytest.raises(ValueError):
            call("restore", destination=path, inputs=inputs, **params)
    call("restore", destination="copy", inputs=inputs, **params)
    assert (root / "copy/data/clean.csv").read_bytes() == (root / "example/data/clean.csv").read_bytes()


def test_check_evidence_and_follow_changes(workspace):
    root, call = workspace
    run = root / "saved"
    run_workflow(root / "example", cache=Cache(root / ".cache"), out=run, record_impact=True)
    (root / "cite.json").write_text(json.dumps(cite_result(run, branch=0, output="rmse")))
    export_table(run, root / "table", columns={"samples": "window", "score": "rmse", "variant": "method"})
    export_figure(run, root / "table", root / "plot", x="samples", y="score", series="variant")
    index = {i["kind"]: i for i in call("scan")["items"]}
    for kind in ("citation", "table-provenance", "figure-provenance"):
        result = call("check", item=index[kind])
        assert result["result"]["status"] == "verified"
        assert result["sources"]["run"] == "saved/report.json"
    figure = call("check", item=index["figure-provenance"])["record"]
    assert figure["coincident"] and len(figure["points"]) == 6
    point = figure["points"][0]
    branch = call("branch", item=index["run"], branch=point["branch"])
    assert branch["outputs"]["rmse"] == point["y"]["value"]
    (root / "plot/figure.svg").write_text("<svg/>")
    assert "record" not in call("check", item=index["figure-provenance"])
    (root / "table/table.csv").write_text("different")
    assert "record" not in call("check", item=index["table-provenance"])
    (root / "example/data/clean.csv").write_text("changed")
    changes = call("compare", item=index["run"], workflow=index["workflow"], snapshot=index["impact-snapshot"])
    assert changes["changed"] and changes["affected"]["nodes"] == ["score"]
    assert any(row["path"] == "cite.json" for row in changes["workspace"]["review"])

import hashlib
import json

import pytest

from praxic import study, study_exchange
from praxic.study_merge import merge_studies, preview_study_merge


@pytest.fixture
def projects(tmp_path):
    left, right = (tmp_path / side / "notes.json" for side in ("left", "right"))
    for path in (left, right):
        path.parent.mkdir()
        study.create_study(path, "Cooling trials")
        study.add_study_entry(path, "h", "hypothesis", "All trials pass")
        (path.parent / "data").mkdir()
    (left.parent / "data/trial").write_bytes(b"7")
    (right.parent / "data/trial").write_bytes(b"12")
    study.add_study_entry(left, "a", "observation", "Passed", supports=["h"],
                          files=[("dataset", "data/trial")])
    study.add_study_entry(right, "b", "observation", "Failed", contradicts=["h"],
                          files=[("dataset", "data/trial")])
    study.add_study_entry(right, "decision", "claim", "Repeat", depends_on=["b"])
    return left, right, left.parent / "merged.json"


def test_preview_only_opens_notebooks(projects, monkeypatch):
    left, right, out = projects
    original = study_exchange._read

    def notebooks_only(root, name):
        assert name == "notes.json"
        return original(root, name)

    for module in (study_exchange, study):
        monkeypatch.setattr(module, "_read", notebooks_only)
    preview = preview_study_merge(left, right)
    assert preview["status"] == "ready"
    assert preview["left_only"] == ["a"]
    assert preview["right_only"] == ["b", "decision"]
    assert preview["identical"] == ["h"]
    assert preview["entry_count"] == 4
    for side, source in [("left", left), ("right", right)]:
        assert preview[side + "_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert json.loads(json.dumps(preview)) == preview_study_merge(left, right)
    assert not out.exists()


def test_preserves_snapshots_links_and_order(projects, tmp_path):
    left, right, out = projects
    before = [p.read_bytes() for p in (left, right)]
    token = preview_study_merge(left, right)["token"]
    result = merge_studies(left, right, out, expected=token)
    assert result["status"] == "merged" and result["evidence_status"] == "stale"
    assert result["changes"] == [{"entry_id": "b", "path": "data/trial", "reason": "changed"}]
    assert json.loads(json.dumps(result)) == result
    assert [p.read_bytes() for p in (left, right)] == before
    assert (left.parent / "data/trial").read_bytes() == b"7"
    entries = json.loads(out.read_bytes())["entries"]
    originals = {e["id"]: e for raw in before for e in json.loads(raw)["entries"]}
    assert entries == [originals[k] for k in sorted(originals)]
    status = {e["id"]: e for e in study.study_status(out)["entries"]}
    assert status["h"]["incoming"] == {"supports": ["a"], "contradicts": ["b"], "depends_on": []}
    assert status["decision"]["stale_dependencies"] == ["b"]
    reverse = tmp_path / "reverse.json"
    assert merge_studies(right, left, reverse)["evidence_status"] == "stale"
    assert out.read_bytes() == reverse.read_bytes()
    again = tmp_path / "again.json"
    assert merge_studies(out, right, again)["identical"] == ["b", "decision", "h"]
    assert again.read_bytes() == out.read_bytes()


def test_restored_subset_missing_and_relocated(projects, tmp_path):
    left, right, out = projects
    archive = tmp_path / "handoff"
    study_exchange.pack_study(right, archive, entry_ids=["b"])
    restored = tmp_path / "restored"
    study_exchange.restore_study(archive, restored)
    (left.parent / "data/trial").unlink()
    result = merge_studies(left, restored / "study.json", out)
    assert result["right_only"] == ["b"]
    assert [c["reason"] for c in result["changes"]] == ["missing", "missing"]
    assert not (left.parent / "data/trial").exists()
    assert study_exchange.study_inventory(out)["source_status"]["b"]["status"] == "stale"
    (left.parent / "data/trial").write_bytes(b"12")
    assert study_exchange.study_inventory(out)["source_status"]["b"]["status"] == "current"
    assert study_exchange.study_inventory(out)["source_status"]["a"]["status"] == "stale"


@pytest.mark.parametrize("field,value", [
    ("text", "Different"), ("kind", "question"), ("supports", []),
    ("files", [{"kind": "dataset", "path": "data/trial", "sha256": "0" * 64}]),
])
def test_id_collision(projects, field, value):
    left, right, out = projects
    book = json.loads(left.read_bytes())
    book["entries"][1][field] = value
    right.write_text(json.dumps(book))
    preview = preview_study_merge(left, right)
    assert preview["status"] == "conflict"
    assert preview["conflicts"] == [f"Conflicting entry ID a: {field}"]
    with pytest.raises(ValueError, match="Conflicting entry ID a"):
        merge_studies(left, right, out)
    assert not out.exists()


@pytest.mark.parametrize("change,reason", [
    (lambda b: b.update(title="Other"), "titles"),
    (lambda b: b["entries"][1].update(supports=["h"]), "both supports and contradicts"),
    (lambda b: b["entries"][1]["files"][0].update(path="DATA/trial"), "Conflicting evidence"),
])
def test_incompatible(projects, change, reason):
    left, right, out = projects
    book = json.loads(right.read_bytes())
    change(book)
    right.write_text(json.dumps(book))
    assert preview_study_merge(left, right)["status"] == "conflict"
    with pytest.raises(ValueError, match=reason):
        merge_studies(left, right, out)
    assert not out.exists()


@pytest.mark.parametrize("change", [
    lambda b: b.update(extra=True),
    lambda b: b["entries"].append(b["entries"][0]),
    lambda b: b["entries"][1].update(contradicts=["a"]),
    lambda b: b["entries"][1].update(depends_on=["decision"]),
    lambda b: b["entries"][1]["files"][0].update(path="../escape"),
    lambda b: b["entries"][1]["files"][0].update(sha256="invalid"),
])
def test_reject_invalid_source_before_union(projects, change):
    left, right, out = projects
    book = json.loads(right.read_bytes())
    change(book)
    right.write_text(json.dumps(book))
    with pytest.raises(ValueError, match="Invalid right study"):
        preview_study_merge(left, right)
    with pytest.raises(ValueError):
        merge_studies(left, right, out)
    assert not out.exists()


def test_token_and_no_clobber(projects):
    left, right, out = projects
    token = preview_study_merge(left, right)["token"]
    right.write_bytes(right.read_bytes() + b" ")
    with pytest.raises(ValueError, match="Stale"):
        merge_studies(left, right, out, expected=token)
    assert not out.exists()
    for path in (left, right, out):
        if path == out:
            out.write_bytes(b"existing")
        original = path.read_bytes()
        with pytest.raises(FileExistsError):
            merge_studies(left, right, path)
        assert path.read_bytes() == original
    assert not list(out.parent.glob(".study-*"))


def test_unsafe_paths(projects, tmp_path):
    left, right, out = projects
    alias = tmp_path / "alias"
    alias.symlink_to(right)
    with pytest.raises(ValueError):
        preview_study_merge(left, alias)
    out.symlink_to(tmp_path / "absent")
    with pytest.raises(FileExistsError):
        merge_studies(left, right, out)
    assert out.is_symlink() and not out.exists()
    with pytest.raises(ValueError, match="Destination conflicts"):
        merge_studies(left, right, tmp_path / "data")
    (left.parent / "data/trial").unlink()
    (left.parent / "data/trial").symlink_to(right)
    result = merge_studies(left, right, left.parent / "safe.json")
    assert result["evidence_status"] == "unavailable"


def test_identical_current(projects):
    left, _, out = projects
    result = merge_studies(left, left, out)
    assert result["identical"] == ["a", "h"]
    assert result["evidence_status"] == "current"
    assert result["changes"] == []


def test_malformed_and_aliased_notebook(projects, tmp_path):
    left, right, out = projects
    alias = tmp_path / "linked.json"
    alias.hardlink_to(right)
    with pytest.raises(ValueError, match="hard links"):
        merge_studies(left, alias, out)
    alias.unlink()
    right.write_bytes(b'{"title":"duplicate",' + right.read_bytes()[1:])
    with pytest.raises(ValueError, match="duplicate JSON key"):
        preview_study_merge(left, right)
    assert not out.exists()


def test_source_key_order_does_not_change_output(projects):
    left, right, out = projects
    right.write_text(json.dumps(json.loads(left.read_bytes()), sort_keys=True))
    other = right.parent / out.name
    assert merge_studies(left, right, out)["identical"] == ["a", "h"]
    merge_studies(right, left, other)
    assert out.read_bytes() == other.read_bytes()


def test_review_cli_merged_but_stale(projects, capsys):
    from praxic import review_cli

    left, right, out = projects
    args = ["study", "merge", str(left), str(right), "--json"]
    assert review_cli.main([*args, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not out.exists() and preview == preview_study_merge(left, right)
    assert review_cli.main([*args, "--out", str(out), "--expect-preview", preview["token"]]) == 3
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "merged" and summary["evidence_status"] == "stale"
    assert out.exists()


def test_cli_conflict_and_stale_preview(projects, capsys):
    from praxic import cli

    left, right, out = projects
    args = ["study", "merge", str(left), str(right)]
    token = preview_study_merge(left, right)["token"]
    study.add_study_entry(right, "a", "claim", "Other observation")
    assert cli.main([*args, "--dry-run"]) == 1
    assert "Conflicting entry ID a" in capsys.readouterr().out
    assert cli.main([*args, "--out", str(out), "--expect-preview", token, "--json"]) == 2
    assert "Stale" in json.loads(capsys.readouterr().out)["error"]
    assert not out.exists()


def test_web_routes_are_not_local_home_paths(projects):
    left, right, out = projects
    study.add_study_entry(left, "url", "observation", "See https://lab.example.org/users/protocols/smoothing.")
    assert study_exchange.study_inventory(left)["notebook"]["entries"][-1]["id"] == "url"
    assert merge_studies(left, right, out)["status"] == "merged"


@pytest.mark.parametrize("home", ["~/trials", "/home/example/data", r"C:\Users\example\trial"])
def test_local_notes_can_merge_but_home_paths_do_not_travel(projects, home):
    left, right, out = projects
    study.add_study_entry(left, "local", "observation", "Read https://lab.example.org/users/test then " + home)
    result = merge_studies(left, right, out)
    assert result["status"] == "merged" and result["evidence_status"] == "stale"
    with pytest.raises(ValueError, match="Home path in study text"):
        study_exchange.study_inventory(out)


def test_excerpt_survives_union_with_original(projects, tmp_path):
    left, _, out = projects
    archive = tmp_path / "excerpt"
    study_exchange.pack_study(left, archive, entry_ids=["h"])
    folder = tmp_path / "received"
    study_exchange.restore_study(archive, folder)
    copy = folder / "study.json"
    assert preview_study_merge(left, copy)["scope"] == "excerpt"
    assert merge_studies(left, copy, out)["scope"] == "excerpt"
    reverse = out.with_name("reverse.json")
    merge_studies(copy, left, reverse)
    assert out.read_bytes() == reverse.read_bytes()
    assert study.study_status(out)["scope"] == "excerpt"

import argparse
import hashlib
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxic import study_cli
from praxic.study import add_study_entry, create_study, inspect_study, study_status


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "study.json"
    create_study(path, "Does cooling help?")
    return path


def test_transfer_and_staleness(book, tmp_path):
    evidence = tmp_path / "raw"
    evidence.mkdir()
    data = evidence / "data.csv"
    data.write_bytes(b"t\r\n6\r\n")
    code = tmp_path / "measure.py"
    code.write_text("raise SystemExit(1)")
    add_study_entry(book, "q", "question", "Does cooling help?")
    add_study_entry(book, "h", "hypothesis", "Cooling lowers t", depends_on=["q"])
    add_study_entry(book, "o1", "observation", "Lower in A", supports=["h"],
                    files=[("code", "measure.py"), ("dataset", "raw/data.csv")])
    add_study_entry(book, "o2", "observation", "Higher in B", contradicts=["h"])
    add_study_entry(book, "a", "claim", "Lower in A only", depends_on=["o1", "o2"])
    add_study_entry(book, "b", "claim", "Scope limited", depends_on=["a", "o1"])
    notes = inspect_study(book, entry_id="h")["entries"]
    assert notes[0]["incoming"] == {"supports": ["o1"], "contradicts": ["o2"], "depends_on": []}
    assert [e["id"] for e in inspect_study(book, kind="observation")["entries"]] == ["o1", "o2"]
    assert str(tmp_path) not in book.read_text()
    project = tmp_path / "copy"
    project.mkdir()
    shutil.copytree(evidence, project / "raw")
    shutil.copy(code, project)
    copy = shutil.copy(book, project)
    assert study_status(copy)["status"] == "current"

    digest = hashlib.sha256(data.read_bytes()).hexdigest()
    data.write_bytes(b"t\n6\n")
    code.rename(tmp_path / "moved.py")
    add_study_entry(book, "o3", "observation", "Reformatted", files=[("dataset", "raw/data.csv")])
    before = book.read_bytes()
    result = study_status(book)
    assert [e["id"] for e in result["entries"] if e["status"] == "stale"] == ["o1", "a", "b"]
    assert result["changes"] == [
        dict(entry_id="o1", kind="code", path="measure.py", reason="missing",
             sha256=hashlib.sha256(b"raise SystemExit(1)").hexdigest(), actual_sha256=None),
        dict(entry_id="o1", kind="dataset", path="raw/data.csv", reason="changed",
             sha256=digest, actual_sha256=hashlib.sha256(data.read_bytes()).hexdigest()),
    ]
    filtered = study_status(book, entry_id="b")
    assert filtered["changes"] == result["changes"]
    assert filtered["entries"][0]["changes"] == [0, 1]
    assert filtered["entries"][0]["stale_dependencies"] == ["a", "o1"]
    assert study_status(book, entry_id="h")["status"] == "current"
    assert study_status(copy)["status"] == "current"
    assert book.read_bytes() == before


def test_corrupt_run(book, tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"saved_run":true,"format_version":2,"branch_count":1,"branches":[{"index":0}]}')
    add_study_entry(book, "x", "observation", "Run recorded", files=[("run", report.name)])
    report.write_text('{"saved_run":true,"saved_run":true,"format_version":2,"branch_count":1,"branches":[{"index":0}]}')
    change, = study_status(book)["changes"]
    assert "Invalid saved run" in change["reason"]
    assert change["actual_sha256"] == hashlib.sha256(report.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="Invalid saved run"):
        add_study_entry(book, "y", "claim", "Invalid", files=[("run", report.name)])


@pytest.mark.parametrize("bad", [
    b'{"title":"t","title":"t","format_version":1,"entries":[]}',
    b'{"title":"t","format_version":true,"entries":[]}',
    b'{"title":"t","format_version":1,"entries":[],"extra":1}',
    b'{"title":"\\ud800","format_version":1,"entries":[]}',
    b'{"title":"t","format_version":1,"entries":[NaN]}',
    b'{"title":"t","format_version":1,"entries":[1e999]}',
    b'{"title":"t","format_version":1,"entries":[[]]}', b"\xff", b"[" * 2000, b"{",
])
def test_bad_json(book, bad):
    book.write_bytes(bad)
    with pytest.raises(ValueError):
        study_status(book)
    with pytest.raises(ValueError):
        add_study_entry(book, "a", "question", "Test")
    assert book.read_bytes() == bad


def test_invalid_graph(book):
    add_study_entry(book, "a", "claim", "A")
    add_study_entry(book, "b", "claim", "B", depends_on=["a"])
    for args in (dict(depends_on=["c"]), dict(contradicts=["missing"]), dict(supports=["a", "a"])):
        with pytest.raises(ValueError):
            add_study_entry(book, "c", "claim", "C", **args)
    with pytest.raises(ValueError, match="Duplicate"):
        add_study_entry(book, "a", "claim", "Replacement")
    with pytest.raises(ValueError, match="Unknown"):
        study_status(book, entry_id="unknown")
    data = json.loads(book.read_bytes())
    data["entries"][0]["depends_on"] = ["b"]
    book.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="cycle"):
        inspect_study(book)


@pytest.mark.parametrize("path", ["study.json", "", "../outside", "a/../outside", "./x", "/tmp/file",
                                 "a//b", "c:/data", "c:\\data", "x\0", "a/"])
def test_unsafe_path(book, path):
    with pytest.raises(ValueError):
        add_study_entry(book, "x", "claim", "X", files=[("other", path)])


def test_loaded_unsafe_paths_and_hashes(book, tmp_path):
    (tmp_path / "data").write_bytes(b"abc")
    add_study_entry(book, "x", "claim", "X", files=[("other", "data")])
    original = book.read_bytes()
    for field, value in [("path", "../outside"), ("sha256", "z" * 64), ("kind", "invalid")]:
        data = json.loads(original)
        data["entries"][0]["files"][0][field] = value
        book.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            study_status(book)


def test_symlinks_and_special_files(book, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    source = folder / "data"
    source.write_bytes(b"abc")
    add_study_entry(book, "x", "claim", "X", files=[("dataset", "folder/data")])
    folder.rename(tmp_path / "real")
    folder.symlink_to("real")
    assert study_status(book)["changes"][0]["reason"] == "unsafe or unreadable"
    (tmp_path / "alias").symlink_to("real/data")
    os.mkfifo(tmp_path / "pipe")
    for path in ["folder/data", "alias", "pipe", "real", "missing"]:
        with pytest.raises((ValueError, OSError)):
            add_study_entry(book, "y", "claim", "Y", files=[("other", path)])
    alias = tmp_path / "book"
    alias.symlink_to(book)
    original = book.read_bytes()
    with pytest.raises(ValueError):
        inspect_study(alias)
    for path in (alias, folder / "data"):
        with pytest.raises((ValueError, OSError)):
            create_study(path, "No", overwrite=True)
    assert book.read_bytes() == original
    assert source.read_bytes() == b"abc"


def test_atomic_writes(book, monkeypatch, tmp_path):
    with pytest.raises(FileExistsError):
        create_study(book, "Replacement")
    create_study(book, "Replacement", overwrite=True)
    assert inspect_study(book)["title"] == "Replacement"
    original = book.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="interrupted"):
        add_study_entry(book, "x", "question", "X")
    assert book.read_bytes() == original
    assert list(tmp_path.iterdir()) == [book]


def test_concurrent_append(book):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: add_study_entry(book, str(i), "claim", "X"), range(12)))
    assert len(inspect_study(book)["entries"]) == 12


def test_cli(tmp_path, capsys):
    parser = argparse.ArgumentParser()
    study_cli.register(parser.add_subparsers(dest="command"))
    path = str(tmp_path / "study.json")

    def run(action, *args):
        return study_cli.dispatch(parser.parse_args(["study", action, path, *args]))

    assert run("create", "--title", "Trial") == 0
    data = tmp_path / "plot.svg"
    data.write_bytes(b"figure")
    assert run("add", "o", "observation", "Peak", "--file", "figure", data.name) == 0
    assert run("add", "c", "claim", "Has a peak", "--depends-on", "o") == 0
    assert run("inspect", "--id", "o") == 0
    assert "depends_on <- c" in capsys.readouterr().out
    data.unlink()
    assert run("status", "--kind", "claim", "--json") == 1
    assert json.loads(capsys.readouterr().out)["changes"][0]["reason"] == "missing"
    assert run("status") == 1
    assert "plot.svg  missing" in capsys.readouterr().out


def test_selected_run_indices_can_be_cited(book, tmp_path):
    from praxic import Cache, run_experiment

    def pipeline(run):
        return {"value": run.compare("case", [1, 2, 3, 4])}

    result = run_experiment(pipeline, cache=Cache(tmp_path / "cache"), select={"case": ["4"]})
    result.save(tmp_path / "run", allow_partial=True)
    file = tmp_path / "run/report.json"
    doc = json.loads(file.read_bytes())
    assert doc["branches"][0]["index"] == 3
    add_study_entry(book, "observation", "observation", "Selected subset", files=[("run", "run/report.json")])
    assert study_status(book)["status"] == "current"
    doc["branches"][0]["index"] = -1
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        add_study_entry(book, "b", "observation", "Invalid index", files=[("run", "run/report.json")])


def test_reviewed_note_checks_notebook_and_evidence_revisions(book):
    from praxic.study import _open_revision, _study_file

    data = book.parent / "data.csv"
    data.write_bytes(b"observations")
    _, revision = _open_revision(book)
    pins = {"data.csv": _study_file(book, "data.csv", "dataset")}
    options = dict(files=[("dataset", "data.csv")], expected_notebook=revision, expected_files=pins)
    data.write_bytes(b"changed")
    with pytest.raises(ValueError, match="attached file"):
        add_study_entry(book, "a", "observation", "Recorded.", **options)
    assert inspect_study(book)["entries"] == []
    data.write_bytes(b"observations")
    add_study_entry(book, "a", "observation", "Recorded.", **options)
    with pytest.raises(ValueError, match="study changed"):
        add_study_entry(book, "b", "claim", "Other.", **options)
    assert [entry["id"] for entry in inspect_study(book)["entries"]] == ["a"]


def test_changed_pack_inventory_is_rejected_before_publication(book):
    from praxic.study_exchange import pack_study, study_inventory

    data = book.parent / "ref.txt"
    data.write_bytes(b"123")
    add_study_entry(book, "x", "observation", "A reference", files=[("dataset", data.name)])
    old = study_inventory(book, include=[data.name])
    target = book.parent / "send.pack"
    data.write_bytes(b"456")
    with pytest.raises(ValueError, match="inventory changed"):
        pack_study(book, target, include=[data.name], expected=old)
    assert not target.exists()

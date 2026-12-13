import argparse
import hashlib
import json
import subprocess
import sys

import pytest

from praxic import study_cli
from praxic import study_exchange as exchange
from praxic.study import add_study_entry, create_study, inspect_study, study_status


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "notes.json"
    create_study(path, "Cooling trials")
    (tmp_path / "raw").mkdir()
    data = tmp_path / "raw/trial"
    data.write_bytes(b"7\n")
    code = tmp_path / "measure.py"
    code.write_text("from pathlib import Path\nprint(int(Path('raw/trial').read_text()) < 10)\n")
    result = subprocess.check_output([sys.executable, "-I", code.name], cwd=tmp_path)
    assert result.strip() == b"True"
    (tmp_path / "result").write_bytes(result)
    (tmp_path / "report.json").write_text(
        '{"saved_run":true,"format_version":2,"branch_count":1,"branches":[{"index":0}]}')
    add_study_entry(path, "h", "hypothesis", "All trials pass")
    add_study_entry(path, "a", "observation", "Passed", supports=["h"],
                    files=[("code", code.name), ("dataset", "raw/trial"), ("other", "result"),
                           ("run", "report.json")])
    data.write_bytes(b"12\n")
    add_study_entry(path, "b", "observation", "Failed", contradicts=["h"], files=[("dataset", "raw/trial")])
    add_study_entry(path, "decision", "claim", "Repeat trials", depends_on=["a", "b"])
    add_study_entry(path, "private", "question", "Unrelated")
    return path


def test_preview_determinism_and_restore(book, tmp_path):
    archive = tmp_path / "study.pack"
    options = {"entry_ids": ["decision"], "include": ["result", "raw/trial", "report.json"]}
    inventory = exchange.study_inventory(book, **options)
    assert inventory == exchange.pack_study(book, archive, **options)
    assert inventory == exchange.inspect_study_pack(archive)
    assert inventory["source_sha256"] == hashlib.sha256(book.read_bytes()).hexdigest()
    assert inventory["source_status"]["decision"]["stale_dependencies"] == ["a"]
    assert inventory["source_status"]["b"]["status"] == "current"
    assert inventory["source_status"]["a"]["changes"] == [{"path": "raw/trial", "reason": "changed"}]
    second = tmp_path / "second"
    exchange.pack_study(book, second, entry_ids=["decision"], include=reversed(options["include"]))
    raw = archive.read_bytes()
    assert raw == second.read_bytes()
    assert str(tmp_path).encode() not in raw and b"Unrelated" not in raw and b"from pathlib" not in raw
    destination = tmp_path / "restored"
    assert exchange.restore_study(archive, destination) == inventory
    assert (destination / "raw/trial").read_bytes() == b"12\n"
    assert not (destination / "measure.py").exists()
    entries = inspect_study(destination / "study.json")["entries"]
    assert [entry["id"] for entry in entries] == ["h", "a", "b", "decision"]
    assert entries[0]["incoming"] == {"supports": ["a"], "contradicts": ["b"], "depends_on": []}
    status = study_status(destination / "study.json")
    assert [c["reason"] for c in status["changes"]] == ["missing", "changed"]
    with pytest.raises(FileExistsError):
        exchange.restore_study(archive, destination)
    with pytest.raises(FileExistsError):
        exchange.pack_study(book, archive)
    assert archive.read_bytes() == raw


def test_metadata_only_and_missing(book, tmp_path):
    (tmp_path / "result").unlink()
    archive = tmp_path / "pack"
    index = exchange.pack_study(book, archive)
    assert len(index["notebook"]["entries"]) == 5
    assert not any(item["included"] for item in index["files"])
    assert index["source_status"]["a"]["changes"][-1]["reason"] == "missing"
    directory = tmp_path / "copy"
    exchange.restore_study(archive, directory)
    assert list(directory.iterdir()) == [directory / "study.json"]
    assert all(c["reason"] == "missing" for c in study_status(directory / "study.json")["changes"])
    with pytest.raises(ValueError, match="Missing"):
        exchange.study_inventory(book, include=["result"])


def test_no_execution_or_refresh(book, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "measure.py").write_text("open('executed', 'w').close()")
    (tmp_path / "report.json").write_text("invalid")
    index = exchange.pack_study(book, "pack", include=["measure.py", "report.json", "result", "raw/trial"])
    assert index["source_status"]["a"]["changes"][-1]["reason"] == "invalid run"
    exchange.restore_study("pack", "copy")
    assert study_status("copy/study.json") == study_status(book)
    assert not (tmp_path / "executed").exists()
    assert not (tmp_path / "copy/measure.py").stat().st_mode & 0o111


@pytest.mark.parametrize("options", [
    {"entry_ids": ["unknown"]}, {"entry_ids": ["h", "h"]}, {"entry_ids": []},
    {"entry_ids": ["h"], "include": ["result"]}, {"include": ["result", "result"]},
    {"include": ["../outside"]}, {"include": "result"},
])
def test_bad_selection(book, options):
    with pytest.raises(ValueError):
        exchange.study_inventory(book, **options)


def test_links_and_limits(book, tmp_path, monkeypatch):
    archive = tmp_path / "pack"
    exchange.pack_study(book, archive)
    alias = tmp_path / "alias"
    alias.hardlink_to(archive)
    with pytest.raises(ValueError):
        exchange.inspect_study_pack(alias)
    alias.unlink()
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        exchange.restore_study(archive, alias / "new")
    with pytest.raises(OSError):
        exchange.pack_study(book, alias / "new")
    monkeypatch.setattr(exchange, "_EVIDENCE", 1)
    with pytest.raises(ValueError):
        exchange.study_inventory(book)
    with pytest.raises(ValueError):
        exchange.inspect_study_pack(archive)
    monkeypatch.undo()
    result = tmp_path / "result"
    result.unlink()
    result.symlink_to(book)
    with pytest.raises(ValueError):
        exchange.study_inventory(book)
    result.unlink()
    result.hardlink_to(tmp_path / "measure.py")
    with pytest.raises(ValueError):
        exchange.study_inventory(book)


@pytest.mark.parametrize("fault", [
    "magic", "checksum", "payload", "truncate", "extra", "duplicate key", "duplicate entry",
    "duplicate record", "version", "size", "oversize", "omitted overflow", "status", "home", "unreferenced",
    "../escape", "/absolute", "raw//trial", "raw/../trial", "a\\b", "study.json", "RESULT", "result/sub",
])
def test_invalid_archive(book, tmp_path, fault):
    archive = tmp_path / "pack"
    index = exchange.pack_study(book, archive, include=["result"])
    original = archive.read_bytes()
    magic = b"praxic-study-v1\n"
    attacks = {"magic": original[1:], "checksum": magic + bytes(32) + original[len(magic)+32:],
               "truncate": original[:-1], "extra": original + b"x", "payload": original[:-1] + b"x"}
    entries = index["notebook"]["entries"]
    if fault == "duplicate entry":
        entries.append(entries[0])
    elif fault == "duplicate record":
        index["files"][1] = index["files"][0]
    elif fault == "version":
        index["praxic_study"] = True
    elif fault == "size":
        index["files"][0]["size"] = True
    elif fault == "oversize":
        next(f for f in index["files"] if f["included"])["size"] = 1 << 60
    elif fault == "omitted overflow":
        next(f for f in index["files"] if not f["included"])["size"] = 1 << 63
    elif fault == "status":
        index["source_status"]["decision"]["status"] = "current"
    elif fault == "home":
        entries[0]["text"] = "See /home/example/file"
    elif fault == "unreferenced":
        index["files"][0]["path"] = "extra"
    elif fault not in attacks and fault != "duplicate key":
        entries[1]["files"][0]["path"] = index["files"][0]["path"] = fault
        index["files"].sort(key=lambda item: item["path"])
    raw = json.dumps(index, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    if fault == "duplicate key":
        raw = b'{"selected":[],' + raw[1:]
    archive.write_bytes(attacks.get(fault, magic + hashlib.sha256(raw).digest() + raw + b"True\n"))
    with pytest.raises(ValueError):
        exchange.inspect_study_pack(archive)
    with pytest.raises(ValueError):
        exchange.restore_study(archive, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()


def test_cli(book, tmp_path, capsys):
    parser = argparse.ArgumentParser()
    study_cli.register(parser.add_subparsers())

    def run(*argv):
        assert study_cli.dispatch(parser.parse_args(["study", *map(str, argv)])) == 0
        return capsys.readouterr().out

    archive = tmp_path / "pack"
    args = ["pack", book, archive, "--id", "decision", "--include", "result"]
    preview = run(*args, "--dry-run")
    assert "contradicts -> h" in preview and "included result" in preview and "at source stale" in preview
    assert not archive.exists()
    index = json.loads(run(*args, "--json"))
    assert json.loads(run("inspect-pack", archive, "--json")) == index
    assert json.loads(run("restore", archive, tmp_path / "copy", "--json")) == index


def test_omitted_large_dataset_does_not_consume_archive_limit(tmp_path, monkeypatch):
    notebook = tmp_path / "study.json"
    create_study(notebook, "Remote observations")
    data = tmp_path / "observations"
    data.write_bytes(b"0123456789" * 15000)
    add_study_entry(notebook, "one", "observation", "Separate data",
                    files=[("dataset", data.name)])
    monkeypatch.setattr(exchange, "_EVIDENCE", 128)
    archive = tmp_path / "portable.pack"
    summary = exchange.pack_study(notebook, archive)
    assert exchange.inspect_study_pack(archive) == summary
    assert summary["files"][0]["size"] == data.stat().st_size
    assert archive.stat().st_size < data.stat().st_size
    with pytest.raises(ValueError):
        exchange.study_inventory(notebook, include=["observations"])


def test_excerpt_privacy_and_resharing(tmp_path, capsys):
    book = tmp_path / "study.json"
    create_study(book, "Smoothing")
    add_study_entry(book, "study", "question", "Which filter?")
    add_study_entry(book, "peak", "hypothesis", "Smaller error", depends_on=["study"])
    (tmp_path / "secret.csv").write_bytes(b"private data")
    add_study_entry(book, "median-5", "observation", "Larger error", contradicts=["peak"],
                    files=[("dataset", "secret.csv")])
    parser = argparse.ArgumentParser()
    study_cli.register(parser.add_subparsers())

    def run(*argv):
        assert study_cli.dispatch(parser.parse_args(["study", *map(str, argv)])) == 0
        output = capsys.readouterr().out
        assert "Scope: excerpt" in output and "contradictions" in output and "--id" in output
        assert "median-5" not in output and "secret.csv" not in output
        return output

    archive = tmp_path / "pack"
    args = ["pack", book, archive, "--id", "peak"]
    assert run(*args, "--dry-run") == run(*args) == run("inspect-pack", archive)
    raw = archive.read_bytes()
    assert raw.startswith(b"praxic-study-v2\n")
    for secret in (b"secret.csv", b"private data", b"median-5", b"Larger error"):
        assert secret not in raw
    index = exchange.inspect_study_pack(archive)
    assert index["praxic_study"] == 2 and index["selected"] == ["peak"]
    assert index["notebook"].keys() == {"format_version", "title", "scope", "entries"}
    assert [e["id"] for e in index["notebook"]["entries"]] == ["study", "peak"]
    folder = tmp_path / "received"
    run("restore", archive, folder)
    copy = folder / "study.json"
    assert "current" in run("status", copy, "--id", "peak")
    add_study_entry(copy, "note", "claim", "Check", depends_on=["peak"])
    assert inspect_study(copy)["scope"] == study_status(copy)["scope"] == "excerpt"
    forwarded = tmp_path / "forwarded"
    run("pack", copy, forwarded)
    assert exchange.inspect_study_pack(forwarded)["notebook"]["scope"] == "excerpt"
    assert exchange.study_inventory(copy, entry_ids=["study"])["notebook"]["scope"] == "excerpt"


def test_whole_closure_and_legacy_excerpt(book, tmp_path):
    index = exchange.study_inventory(book, entry_ids=["decision", "private"])
    assert index["notebook"] == json.loads(book.read_bytes())
    # Legacy packers wrote the same v1 structure even for a strict subset.
    index = exchange.study_inventory(book, entry_ids=["h"])
    index["praxic_study"] = index["notebook"]["format_version"] = 1
    del index["notebook"]["scope"]
    archive = tmp_path / "legacy"
    raw = exchange._encode(index)
    archive.write_bytes(b"praxic-study-v1\n" + hashlib.sha256(raw).digest() + raw)
    assert exchange.inspect_study_pack(archive) == index
    exchange.restore_study(archive, tmp_path / "legacy-copy")
    assert "scope" not in study_status(tmp_path / "legacy-copy/study.json")


@pytest.mark.parametrize("fault", ["missing", "extra", "boolean", "unknown", "v1", "inventory", "magic"])
def test_invalid_excerpt(book, tmp_path, fault):
    index = exchange.study_inventory(book, entry_ids=["h"])
    notebook = index["notebook"]
    magic = b"praxic-study-v2\n"
    if fault == "missing":
        del notebook["scope"]
    elif fault == "extra":
        notebook["count"] = 3
    elif fault == "boolean":
        notebook["scope"] = True
    elif fault == "unknown":
        notebook["scope"] = "complete"
    elif fault == "v1":
        notebook["format_version"] = 1
    elif fault == "inventory":
        index["praxic_study"] = 1
    elif fault == "magic":
        magic = b"praxic-study-v1\n"
    if fault not in ("inventory", "magic"):
        book.write_bytes(exchange._encode(notebook))
        with pytest.raises(ValueError):
            study_status(book)
    raw = exchange._encode(index)
    archive = tmp_path / "bad"
    archive.write_bytes(magic + hashlib.sha256(raw).digest() + raw)
    with pytest.raises(ValueError):
        exchange.restore_study(archive, tmp_path / "copy")
    assert not (tmp_path / "copy").exists()

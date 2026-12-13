"""Offline catalog, exact restore and drift detection."""

import argparse
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest

from praxic import catalog_cli
from praxic.catalog import (
    add_module,
    list_modules,
    lock_modules,
    restore_modules,
    verify_modules,
)
from praxic.modules import ModuleError, pack_module

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "modules"
BOTH = ["smooth@1.0.0", "score@1.0.0"]


@pytest.fixture
def lab(tmp_path):
    catalog = tmp_path / "catalog"
    for name in ("smooth", "score"):
        add_module(catalog, EXAMPLES / name)
    return catalog, tmp_path / "lab.lock", tmp_path / "installed"


def test_discovery(lab):
    catalog, _, _ = lab
    assert [r["name"] for r in list_modules(catalog)] == ["score", "smooth"]
    result = list_modules(catalog, name="score", category="evaluation", version="1.0.0",
                          input_type="table/csv/series/raw", output_type="report")
    assert len(result) == 1
    assert result[0]["outputs"] == {"errors": "report/json"}
    assert not list_modules(catalog, input_type="table")
    assert not list_modules(catalog, output_type="report/json/sub")
    assert len(list_modules(catalog, output_type="file")) == 2
    assert not list_modules(catalog, name="score", category="filter")
    assert not list_modules(catalog, version="1")


def test_portable_and_deterministic(lab, tmp_path):
    catalog, lock, installed = lab
    data = lock_modules(catalog, BOTH, lock)
    other = tmp_path / "other"
    shutil.copytree(catalog, other)
    shutil.rmtree(catalog)
    copy = tmp_path / "copy.lock"
    assert lock_modules(other, BOTH[::-1], copy) == data
    assert lock.read_bytes() == copy.read_bytes()
    assert str(tmp_path) not in lock.read_text()
    assert restore_modules(other, copy, installed) == data
    shutil.rmtree(other)
    assert verify_modules(copy, installed) == data
    assert sorted(p.name for p in installed.iterdir()) == ["score", "smooth"]


def test_contribute_pack_and_new_version(lab, tmp_path):
    catalog, lock, installed = lab
    src = shutil.copytree(EXAMPLES / "score", tmp_path / "src")
    pack_module(src, tmp_path / "pack.zip")
    assert add_module(catalog, tmp_path / "pack.zip") == add_module(catalog, src)
    entry = src / "score.py"
    entry.write_text("raise RuntimeError('must never run')\n")
    with pytest.raises(ModuleError, match="different bytes"):
        add_module(catalog, src)
    assert add_module(catalog, EXAMPLES / "score")
    manifest = src / "module.json"
    manifest.write_text(manifest.read_text().replace("1.0.0", "2.0.0"))
    add_module(catalog, src)
    assert len(list_modules(catalog, name="score")) == 2
    lock_modules(catalog, ["score@2.0.0"], lock)
    restore_modules(catalog, lock, installed)
    assert verify_modules(lock, installed)
    assert (installed / "score/score.py").read_bytes() == entry.read_bytes()


@pytest.mark.parametrize("selection", [[], ["score"], ["score@*"], ["../score@1"], BOTH * 2, ["score@2"]])
def test_exact(lab, selection):
    catalog, lock, _ = lab
    with pytest.raises((ModuleError, FileNotFoundError)):
        lock_modules(catalog, selection, lock)
    assert not lock.exists()


def test_no_clobber(lab):
    catalog, lock, installed = lab
    lock_modules(catalog, BOTH, lock)
    with pytest.raises(FileExistsError):
        lock_modules(catalog, BOTH[:1], lock)
    installed.mkdir()
    with pytest.raises(ModuleError, match="exists"):
        restore_modules(catalog, lock, installed)
    assert not list(installed.iterdir())


def test_failed_second_pack(lab):
    catalog, lock, installed = lab
    lock_modules(catalog, BOTH, lock)
    with (catalog / "smooth@1.0.0.praxic.zip").open("ab") as out:
        out.write(b"changed")
    with pytest.raises(ModuleError, match="archive SHA-256"):
        restore_modules(catalog, lock, installed)
    assert not installed.exists()


@pytest.mark.parametrize("edit", ["extra", "empty", "removed", "changed", "mode", "link", "hardlink", "manifest"])
def test_verify_drift(lab, edit):
    catalog, lock, installed = lab
    lock_modules(catalog, BOTH, lock)
    restore_modules(catalog, lock, installed)
    path = installed / "smooth/series.py"
    if edit == "extra":
        (installed / "score/other.py").touch()
    elif edit == "empty":
        (installed / "other").mkdir()
    elif edit == "removed":
        path.unlink()
    elif edit == "changed":
        path.write_bytes(b"x" * path.stat().st_size)
    elif edit == "mode":
        path.chmod(path.stat().st_mode ^ 0o100)
    elif edit == "hardlink":
        os.link(path, installed.parent / "other")
    elif edit == "link":
        path.unlink()
        path.symlink_to(EXAMPLES / "smooth/series.py")
    else:
        (installed / "score/module.json").write_text("{}")
    with pytest.raises(ModuleError):
        verify_modules(lock, installed)


@pytest.mark.parametrize("bad", ["true", "1.0", "NaN", "1e999", '1,"praxic_module_lock":1', '1,"extra":1'])
def test_strict_json(lab, bad):
    catalog, lock, installed = lab
    lock_modules(catalog, BOTH, lock)
    lock.write_text(lock.read_text().replace('"praxic_module_lock": 1', f'"praxic_module_lock": {bad}'))
    with pytest.raises(ModuleError):
        restore_modules(catalog, lock, installed)
    assert not installed.exists()


@pytest.mark.parametrize("field,value", [("name", "../escape"), ("name", "score\n"), ("version", "/bad"),
                                         ("manifest_sha256", "0" * 64), ("archive_sha256", "xxx"),
                                         ("path", "../file"), ("size", True), ("sha256", "0" * 64)])
def test_bad_pin(lab, field, value):
    catalog, lock, installed = lab
    data = lock_modules(catalog, BOTH, lock)
    pin = data["modules"][0]
    (pin if field in pin else pin["files"][-1])[field] = value
    lock.write_text(json.dumps(data))
    with pytest.raises(ModuleError):
        restore_modules(catalog, lock, installed)
    assert not installed.exists()


def test_links(lab, tmp_path):
    catalog, lock, installed = lab
    lock_modules(catalog, BOTH, lock)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    with pytest.raises(ModuleError):
        restore_modules(catalog, alias / lock.name, installed)
    archive = next(catalog.iterdir())
    archive.rename(tmp_path / "outside")
    archive.symlink_to(tmp_path / "outside")
    with pytest.raises(ModuleError):
        restore_modules(catalog, lock, installed)
    assert not installed.exists()


def test_unsafe_pack(tmp_path):
    archive = tmp_path / "bad.zip"
    pack_module(EXAMPLES / "score", archive)
    with zipfile.ZipFile(archive, "a") as out:
        out.writestr("../bad", b"")
    with pytest.raises(ModuleError):
        add_module(tmp_path / "store", archive)
    assert not list((tmp_path / "store").iterdir())


def test_cli(tmp_path, capsys):
    parser = argparse.ArgumentParser()
    catalog_cli.register(parser.add_subparsers())

    def call(*args, expected=0):
        ns = parser.parse_args(["catalog", *map(str, args), "--json"])
        assert catalog_cli.dispatch(ns) == expected
        return json.loads(capsys.readouterr().out)

    cat, lock, dest = tmp_path / "cat", tmp_path / "lock", tmp_path / "dest"
    for name in ("smooth", "score"):
        assert call("add", cat, EXAMPLES / name)["status"] == "ok"
    assert len(call("list", cat, "--output-type", "report")["modules"]) == 1
    assert call("lock", cat, *BOTH, "-o", lock)["status"] == "ok"
    assert call("restore", cat, lock, dest)["status"] == "ok"
    assert call("verify", lock, dest)["status"] == "ok"
    (dest / "unexpected").touch()
    assert "unexpected" in call("verify", lock, dest, expected=2)["error"]


@pytest.mark.parametrize("bad", [b'true', b'1.0', b'1, "other": 1', b'1, "other": NaN'])
def test_bad_pack_index(tmp_path, bad):
    good, archive = tmp_path / "good.zip", tmp_path / "bad.zip"
    pack_module(EXAMPLES / "score", good)
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(archive, "w") as out:
        for name in src.namelist():
            data = src.read(name)
            if name == "praxic-pack.json":
                data = data.replace(b'"praxic_module_pack": 1', b'"praxic_module_pack": ' + bad)
            out.writestr(name, data)
    with pytest.raises(ModuleError):
        add_module(tmp_path / "catalog", archive)


def test_wrong_filename(lab):
    catalog, lock, _ = lab
    (catalog / "smooth@1.0.0.praxic.zip").rename(catalog / "smooth@2.praxic.zip")
    with pytest.raises(ModuleError):
        list_modules(catalog)
    with pytest.raises(ModuleError):
        lock_modules(catalog, ["smooth@2"], lock)
    assert not lock.exists()

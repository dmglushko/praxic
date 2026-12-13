"""One-file offline catalog handoff through the CLI and Python API."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from praxic import catalog_exchange
from praxic.catalog import add_module, lock_modules
from praxic.catalog_exchange import inspect_catalog_pack, pack_catalog, unpack_catalog
from praxic.modules import ModuleError

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples/modules"
LOCK = "modules.lock.json"
SMOOTH = "catalog/smooth@1.0.0.praxic.zip"


def cli(cwd, *args, status=0):
    run = subprocess.run(
        [sys.executable, "-m", "praxic", "catalog", *args, "--json"],
        cwd=cwd, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True, text=True,
    )
    assert run.returncode == status, (run.stdout, run.stderr)
    return json.loads(run.stdout)


def test_cli_relocation(tmp_path):
    sender, receiver = tmp_path / "sender", tmp_path / "receiver"
    sender.mkdir()
    receiver.mkdir()
    for module in ("smooth", "score"):
        cli(sender, "add", "lab", EXAMPLES / module)
    pins = cli(sender, "lock", "lab", "smooth@1.0.0", "-o", "study.lock")["modules"]
    (sender / "lab/raw.csv").write_text("unrelated")
    (sender / "lab/invalid.praxic.zip").write_text("unselected")
    lock = sender / "study.lock"
    raw = lock.read_bytes() + b"\n"
    lock.write_bytes(raw)
    report = cli(sender, "pack", "lab", "study.lock", "study.zip")
    archive = receiver / "received.zip"
    shutil.move(sender / "study.zip", archive)
    shutil.rmtree(sender)
    assert report["modules"] == pins
    assert report["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    with zipfile.ZipFile(archive) as pack:
        assert pack.namelist() == [LOCK, SMOOTH]
        assert pack.read(LOCK) == raw
        assert all(i.compress_type == zipfile.ZIP_STORED for i in pack.infolist())
    assert cli(receiver, "inspect-pack", archive) == report
    assert cli(receiver, "unpack", archive, "study", "--sha256", "0" * 64, status=2)["status"] == "error"
    assert not (receiver / "study").exists()
    assert cli(receiver, "unpack", archive, "study", "--sha256", report["sha256"]) == report
    assert (receiver / "study" / LOCK).read_bytes() == raw
    assert cli(receiver, "restore", "study/catalog", f"study/{LOCK}", "installed")["modules"] == pins
    assert cli(receiver, "verify", f"study/{LOCK}", "installed")["modules"] == pins
    assert (receiver / "installed/smooth/smooth.py").read_bytes() == (EXAMPLES / "smooth/smooth.py").read_bytes()


@pytest.fixture
def lab(tmp_path):
    catalog, lock, archive = tmp_path / "catalog", tmp_path / "lock", tmp_path / "study.zip"
    add_module(catalog, EXAMPLES / "smooth")
    lock_modules(catalog, ["smooth@1.0.0"], lock)
    return catalog, lock, archive


def test_reproducible_no_execution(lab, tmp_path):
    catalog, lock, archive = lab
    src = shutil.copytree(EXAMPLES / "score", tmp_path / "src")
    marker = tmp_path / "ran"
    (src / "score.py").write_text(f"open({str(marker)!r}, 'w').close()\nraise RuntimeError()\n")
    add_module(catalog, src)
    both = tmp_path / "both.lock"
    lock_modules(catalog, ["smooth@1.0.0", "score@1.0.0"], both)
    result = pack_catalog(catalog, both, archive)
    copy = tmp_path / "copy.zip"
    os.utime(both, (0, 0))
    assert pack_catalog(catalog, both, copy) == result == inspect_catalog_pack(archive)
    assert archive.read_bytes() == copy.read_bytes()
    assert unpack_catalog(copy, tmp_path / "new", sha256=result["sha256"]) == result
    assert not marker.exists()


def rejected(archive):
    dest = archive.parent / "new"
    with pytest.raises(ModuleError):
        inspect_catalog_pack(archive)
    with pytest.raises(ModuleError):
        unpack_catalog(archive, dest, sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    assert not dest.exists()


@pytest.mark.parametrize("bad", ["../escape", "/abs", "catalog/../escape", "catalog\\bad", "raw.csv",
                                 "CATALOG/smooth@1.0.0.praxic.zip", "catalog/", "catalog/other.praxic.zip"])
def test_unexpected_member(lab, bad):
    pack_catalog(*lab)
    with zipfile.ZipFile(lab[2], "a") as out:
        out.writestr(bad, b"")
    rejected(lab[2])


@pytest.mark.parametrize("edit", ["missing", "duplicate", "link", "compressed", "tampered", "forged",
                                  "wrong_identity", "invalid_lock", "trailing", "crc", "nul", "size"])
def test_untrusted_pack(lab, edit):
    catalog, lock, archive = lab
    raw = lock.read_bytes()
    module = (catalog.parent / SMOOTH).read_bytes()
    if edit == "tampered":
        module += b"changed"
    if edit == "invalid_lock":
        raw = b'{"praxic_module_lock":true}'
    if edit == "forged":
        data = json.loads(raw)
        data["modules"][0]["files"][-1]["size"] += 1
        raw = json.dumps(data).encode()
    if edit == "wrong_identity":
        add_module(catalog, EXAMPLES / "score")
        module = (catalog / "score@1.0.0.praxic.zip").read_bytes()
        data = json.loads(raw)
        data["modules"][0]["archive_sha256"] = hashlib.sha256(module).hexdigest()
        raw = json.dumps(data).encode()
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr(LOCK, raw)
        info = zipfile.ZipInfo(SMOOTH)
        if edit == "link":
            info.external_attr = stat.S_IFLNK << 16
        if edit == "compressed":
            info.compress_type = zipfile.ZIP_DEFLATED
        if edit != "missing":
            out.writestr(info, module)
        if edit == "duplicate":
            with pytest.warns(UserWarning):
                out.writestr(LOCK, raw)
    if edit == "trailing":
        archive.write_bytes(archive.read_bytes() + b"data")
    if edit == "size":
        # Forge the uncompressed size in the first local header only.
        data = bytearray(archive.read_bytes())
        data[22] ^= 1
        archive.write_bytes(data)
    if edit == "crc":
        archive.write_bytes(archive.read_bytes().replace(raw, raw.upper()))
    if edit == "nul":
        archive.write_bytes(archive.read_bytes().replace(SMOOTH.encode(), b"catalog\x00" + SMOOTH[8:].encode()))
    rejected(archive)


def test_oversize(lab, monkeypatch):
    pack_catalog(*lab)
    monkeypatch.setattr(catalog_exchange, "MAX_PACK_BYTES", 100)
    rejected(lab[2])
    with pytest.raises(ModuleError):
        pack_catalog(*lab[:2], lab[2].with_name("other.zip"))


def test_bad_input_no_publication(lab):
    catalog, lock, archive = lab
    data = json.loads(lock.read_bytes())
    data["modules"][0]["files"][-1]["executable"] = True
    lock.write_text(json.dumps(data))
    with pytest.raises(ModuleError, match="disagrees"):
        pack_catalog(*lab)
    assert not archive.exists()


def test_no_overwrites_or_links(lab, tmp_path):
    catalog, lock, archive = lab
    digest = pack_catalog(*lab)["sha256"]
    with pytest.raises(FileExistsError):
        pack_catalog(*lab)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ModuleError):
        unpack_catalog(archive, empty, sha256=digest)
    assert not list(empty.iterdir())
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    with pytest.raises(ModuleError):
        unpack_catalog(archive, alias / "new", sha256=digest)
    with pytest.raises(ModuleError):
        inspect_catalog_pack(alias / archive.name)
    selected = tmp_path / SMOOTH
    selected.rename(tmp_path / "outside")
    selected.symlink_to(tmp_path / "outside")
    with pytest.raises(ModuleError):
        pack_catalog(catalog, lock, tmp_path / "other.zip")
    assert not (tmp_path / "other.zip").exists()


def test_replacement_during_unpack_uses_reviewed_bytes(lab, tmp_path, monkeypatch):
    catalog, lock, archive = lab
    original = pack_catalog(*lab)
    other = tmp_path / "new.zip"
    other_lock = tmp_path / "other.lock"
    add_module(catalog, EXAMPLES / "score")
    lock_modules(catalog, ["score@1.0.0"], other_lock)
    replacement = pack_catalog(catalog, other_lock, other)
    assert replacement["sha256"] != original["sha256"]
    snapshot = catalog_exchange._snapshot_pack

    def sync(path, *args, **kwargs):
        pin = snapshot(path, *args, **kwargs)
        os.replace(other, archive)
        return pin

    monkeypatch.setattr(catalog_exchange, "_snapshot_pack", sync)
    out = tmp_path / "receiver"
    assert unpack_catalog(archive, out, sha256=original["sha256"]) == original
    assert (out / SMOOTH).is_file()
    assert (out / LOCK).read_bytes() == lock.read_bytes()

import json
import os
import stat
from codecs import BOM_UTF8
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from praxic.module_source import ModuleSource
from praxic.modules import ModuleError


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "module"
    folder.mkdir()
    (folder / "lib").mkdir()
    (folder / "lib/Helper.py").write_bytes(b"# helper\n")
    (folder / "main.py").write_bytes(b"raise RuntimeError('never run')\n")
    (folder / "other").write_bytes(b"unrelated")
    (folder / "module.json").write_text(json.dumps({
        "praxic_module": 1, "name": "example", "version": "1", "runtime": "python",
        "entry": "main.py", "code": ["lib/Helper.py"], "inputs": {}, "outputs": {"out": {"type": "file", "ext": ".txt"}},
    }))
    return folder


@pytest.mark.parametrize("bom", [b"", BOM_UTF8])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_round_trip(root, bom, newline):
    path = root / "main.py"
    raw = bom + b"# first" + newline + b"# last"
    path.write_bytes(raw)
    path.chmod(0o751)
    original = path.stat()
    draft = ModuleSource.open(root / "module.json", "main.py")
    assert draft.path == path and draft.text == "# first\n# last"
    assert not draft.dirty and draft.save() == path
    assert path.read_bytes() == raw and path.stat().st_ino == original.st_ino
    draft.text += "\n# café\n\n"
    assert draft.dirty and draft.save() == path and not draft.dirty
    assert path.read_bytes() == raw + newline + "# café".encode() + newline * 2
    assert stat.S_IMODE(path.stat().st_mode) == 0o751
    draft.text = "# done"
    draft.save()
    assert path.read_bytes() == bom + b"# done"


def test_nested(root):
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    draft = ModuleSource.open(root, "lib/Helper.py")
    draft.text = ""
    assert draft.save() == root / "lib/Helper.py"
    before[draft.path] = b""
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name", ["other", "module.json", "lib/helper.py", "./main.py", "../main.py",
                                  "/main.py", "lib//Helper.py", "lib/../main.py", "lib\\Helper.py", None])
def test_exact_name(root, name):
    (root / "lib/helper.py").write_bytes(b"")
    with pytest.raises(ModuleError):
        ModuleSource.open(root, name)


@pytest.mark.parametrize("bad", [b"# \xff", b"# x\x00", b"a\r", b"# a\r\n# b\n", b"# \x0b",
                                 "# \u2028".encode(), "# \u2029".encode(), "# \x85".encode(),
                                 b"#" * (2**21 + 1)])
def test_bad_input(root, bad):
    (root / "main.py").write_bytes(bad)
    with pytest.raises(ModuleError):
        ModuleSource.open(root, "main.py")


@pytest.mark.parametrize("bad", ["\x00", "\r\n", "\u2028", "\u2029", "\ud800", "é" * (2**20 + 1)])
def test_bad_edit(root, bad):
    draft = ModuleSource.open(root, "main.py")
    before = draft.path.read_bytes()
    draft.text = bad
    with pytest.raises(ModuleError):
        draft.save()
    assert draft.dirty and draft.path.read_bytes() == before


@pytest.mark.parametrize("target", ["module.json", "lib/Helper.py"])
@pytest.mark.parametrize("change", ["write", "replace", "mode", "link", "hardlink", "remove"])
def test_conflict(root, target, change):
    draft = ModuleSource.open(root, "lib/Helper.py")
    draft.text = "# mine"
    path = root / target
    if change == "write":
        path.write_bytes(path.read_bytes() + b" ")
    elif change == "replace":
        copy = root / "copy"
        copy.write_bytes(path.read_bytes())
        copy.replace(path)
    elif change == "mode":
        path.chmod(0o700)
    elif change == "hardlink":
        (root / "alias").hardlink_to(path)
    else:
        path.unlink()
        if change == "link":
            path.symlink_to(root / "other")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ModuleError):
        draft.save()
    assert draft.dirty
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("target", ["", "lib", "lib/Helper.py", "module.json"])
def test_symlink(root, target):
    path = root / target
    moved = path.rename(root.parent / "moved")
    path.symlink_to(moved)
    with pytest.raises(ModuleError):
        ModuleSource.open(root, "lib/Helper.py")


@pytest.mark.parametrize("target", ["", "lib"])
def test_new_parent_same_file(root, target):
    draft = ModuleSource.open(root, "lib/Helper.py")
    draft.text = "# mine"
    folder = root / target
    moved = folder.rename(root.parent / "moved")
    folder.mkdir()
    for child in moved.iterdir():
        child.rename(folder / child.name)
    with pytest.raises(ModuleError):
        draft.save()
    assert draft.path.read_bytes() == b"# helper\n"


def test_change_during_save(root, monkeypatch):
    draft = ModuleSource.open(root, "main.py")
    draft.text = "# mine"
    chmod = os.fchmod

    def change(fd, mode):
        chmod(fd, mode)
        draft.path.write_bytes(b"# external")

    monkeypatch.setattr(os, "fchmod", change)
    with pytest.raises(ModuleError):
        draft.save()
    assert draft.path.read_bytes() == b"# external"
    assert not list(root.glob(".*.tmp"))


def test_concurrent(root):
    barrier = Barrier(2)

    def save(text):
        draft = ModuleSource.open(root, "lib/Helper.py")
        draft.text = text
        barrier.wait(timeout=5)
        try:
            draft.save()
        except ModuleError:
            return None
        return text

    with ThreadPoolExecutor(2) as pool:
        winners = list(filter(None, pool.map(save, ["# a", "# b"])))
    assert winners == [(root / "lib/Helper.py").read_text()]


def test_read_only(root):
    path = root / "main.py"
    path.chmod(0o444)
    draft = ModuleSource.open(root, "main.py")
    before = path.read_bytes()
    draft.text = "# mine"
    with pytest.raises(ModuleError):
        draft.save()
    assert path.read_bytes() == before and stat.S_IMODE(path.stat().st_mode) == 0o444


def test_invalid_module(root):
    (root / "lib/Helper.py").unlink()
    with pytest.raises(ModuleError):
        ModuleSource.open(root, "main.py")


def test_clean_save_checks_manifest(root):
    draft = ModuleSource.open(root, "main.py")
    (root / "module.json").write_text("{}")
    with pytest.raises(ModuleError):
        draft.save()


def test_linked_source(root):
    (root / "alias").hardlink_to(root / "main.py")
    with pytest.raises(ModuleError):
        ModuleSource.open(root, "main.py")


def test_swapped_temp_is_left_alone(root, monkeypatch):
    draft = ModuleSource.open(root, "main.py")
    before = draft.path.read_bytes()
    draft.text = "# mine"
    chmod = os.fchmod

    def swap(fd, mode):
        chmod(fd, mode)
        temp, = root.glob(".source-*.tmp")
        temp.unlink()
        (root / "other").rename(temp)

    monkeypatch.setattr(os, "fchmod", swap)
    with pytest.raises(ModuleError):
        draft.save()
    assert draft.path.read_bytes() == before
    temp, = root.glob(".source-*.tmp")
    assert temp.read_bytes() == b"unrelated"

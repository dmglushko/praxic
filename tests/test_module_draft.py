import json
import shutil
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from praxic.module_draft import ModuleDraft
from praxic.modules import ModuleError, init_module, load_module

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "modules"


@pytest.fixture
def smooth(tmp_path):
    return shutil.copytree(EXAMPLES / "smooth", tmp_path / "smooth")


@pytest.mark.parametrize("name", ["smooth", "score"])
def test_round_trip(tmp_path, name):
    root = shutil.copytree(EXAMPLES / name, tmp_path / name)
    path = root / "module.json"
    path.chmod(0o640)
    original = path.read_bytes()
    inode = path.stat().st_ino
    draft = ModuleDraft.open(path)
    assert (draft.root, draft.path) == (root, path)
    assert draft.data == json.loads(original)
    assert not draft.dirty
    assert draft.validate() == load_module(root)
    assert draft.save() == path
    assert path.read_bytes() == original and path.stat().st_ino == inode
    draft.data["description"] = "Updated"
    draft.data["x-editor"] = {"tags": ["test", None]}
    assert draft.dirty
    checked = draft.validate()
    draft.save()
    assert not draft.dirty
    assert checked == load_module(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert json.dumps(json.loads(path.read_bytes())) == json.dumps(draft.data)
    draft.data["version"] = "2"
    draft.save()
    assert load_module(root).version == "2"


def test_types_order_and_omissions(smooth):
    draft = ModuleDraft.open(smooth)
    settings = draft.data["settings"]
    settings["window"].pop("default")
    settings["method"]["default"] = None
    draft.data["inputs"]["extra"] = "file"
    draft.data["x-value"] = 1
    draft.save()
    for value in (True, 1.0):
        draft.data["x-value"] = value
        assert draft.dirty
    draft.data["x-value"] = 1
    assert not draft.dirty
    settings["window"] = settings.pop("window")
    assert draft.dirty
    draft.save()
    reopened = ModuleDraft.open(smooth)
    assert list(reopened.data["settings"]) == ["method", "window"]
    assert reopened.data["inputs"]["extra"] == "file"
    assert "metrics" not in reopened.data
    assert "default" not in reopened.data["settings"]["window"]
    assert reopened.data["settings"]["method"]["default"] is None
    assert reopened.validate().settings["window"].required
    assert not reopened.validate().settings["method"].required


@pytest.mark.parametrize("bad", [[], {"x": (1,)}, {"x": {1: "a"}}, {"x": float("nan")},
                                 {"x": float("inf")}, {"x": object()}])
def test_replace_is_transactional(smooth, bad):
    draft = ModuleDraft.open(smooth)
    with pytest.raises(ModuleError):
        draft.replace(bad)
    assert not draft.dirty
    partial = {"outputs": {}}
    draft.replace(partial)
    partial["outputs"]["a"] = "file"
    assert draft.data == {"outputs": {}}
    with pytest.raises(ModuleError, match="praxic_module"):
        draft.validate()
    with pytest.raises(ModuleError):
        draft.save()


@pytest.mark.parametrize("update,match", [
    ({"settings": {"n": {"type": "int", "min": 3, "default": 2}}}, "default"),
    ({"settings": {"n": {"type": "str", "choices": ["a", "a"]}}}, "duplicates"),
    ({"inputs": {"a": {"type": "file", "contract": {"shape": [False]}}}}, "shape"),
    ({"metrics": {"loss": {"direction": "up"}}}, "direction"),
    ({"entry": "../outside.py"}, "parts"),
    ({"code": ["absent.py"]}, "does not exist"),
])
def test_same_validation_as_loader(smooth, update, match):
    draft = ModuleDraft.open(smooth)
    original = draft.path.read_bytes()
    draft.data.update(update)
    with pytest.raises(ModuleError, match=match) as error:
        draft.validate()
    with pytest.raises(ModuleError, match=match):
        draft.save()
    assert draft.path.read_bytes() == original
    draft.path.write_text(json.dumps(draft.data))
    with pytest.raises(ModuleError) as loader:
        load_module(smooth)
    assert loader.value.problems == error.value.problems


def test_passive_snapshot(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = init_module("starter").root
    marker = tmp_path / "ran"
    (root / "main.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")

    def snapshot():
        return {p: p.stat().st_mtime_ns for p in [tmp_path, *tmp_path.rglob("*")]}

    before = snapshot()
    draft = ModuleDraft.open(root)
    draft.data["inputs"] = {"signal": {"type": "file", "contract": {"shape": [None, 2]}}}
    checked = draft.validate()
    draft.data["inputs"]["signal"]["contract"]["shape"][1] = 3
    assert checked.inputs["signal"].contract["shape"] == [None, 2]
    assert snapshot() == before
    draft.save()
    assert not marker.exists()
    (root / "main.py").write_text("if :")
    with pytest.raises(ModuleError, match="syntax error"):
        draft.validate()


def test_stale_even_when_clean(smooth):
    draft = ModuleDraft.open(smooth)
    changed = draft.path.read_bytes() + b"\n"
    draft.path.write_bytes(changed)
    with pytest.raises(ModuleError, match="changed on disk"):
        draft.save()
    assert draft.path.read_bytes() == changed


def test_concurrent_saves(smooth):
    drafts = [ModuleDraft.open(smooth) for _ in range(2)]
    barrier = Barrier(2)

    def publish(i):
        draft = drafts[i]
        draft.data["description"] = str(i)
        barrier.wait(timeout=5)
        try:
            draft.save()
        except ModuleError as exc:
            assert "changed on disk" in str(exc)
            return None
        return str(i)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(publish, range(2)))
    assert results.count(None) == 1
    assert load_module(smooth).description in results


@pytest.mark.parametrize("target", ["module.json", "series.py", "."])
def test_refuse_symlinks(smooth, target):
    draft = ModuleDraft.open(smooth)
    draft.data["description"] = "new"
    path = smooth / target
    outside = smooth.parent / "outside"
    path.rename(outside)
    path.symlink_to(outside)
    original = draft.path.read_bytes()
    with pytest.raises(ModuleError):
        ModuleDraft.open(smooth)
    with pytest.raises(ModuleError):
        draft.save()
    assert draft.path.read_bytes() == original


def test_failed_publish_preserves_revision_and_cleans_up(smooth, monkeypatch):
    draft = ModuleDraft.open(smooth)
    before = {p: p.read_bytes() for p in smooth.iterdir() if p.is_file()}
    draft.data["description"] = "retry"

    def fail(*args, **kwargs):
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", fail)
        with pytest.raises(ModuleError, match="replace failed"):
            draft.save()
    assert draft.dirty
    assert {p: p.read_bytes() for p in smooth.iterdir() if p.is_file()} == before
    draft.save()
    assert not draft.dirty


def test_direct_non_json_edit_and_deleted_manifest(smooth):
    draft = ModuleDraft.open(smooth)
    draft.data["x-invalid"] = {1: "not a string key"}
    with pytest.raises(ModuleError, match="keys"):
        draft.validate()
    with pytest.raises(ModuleError, match="keys"):
        draft.save()
    del draft.data["x-invalid"]
    draft.path.unlink()
    with pytest.raises(ModuleError, match="removed"):
        draft.save()
    assert not draft.path.exists()

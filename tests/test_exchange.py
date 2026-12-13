"""Portable cache results work without the experiment runner."""

import argparse
import json
import os
from pathlib import Path

import pytest

from praxic import Cache, Stage, exchange_cli
from praxic.exchange import export_exchange, import_exchange, verify_exchange
from praxic.hashing import blake3_json


def test_cache_run_hit_across_directories(tmp_path):
    def command(call):
        return ["/bin/sh", "-c", """cat "$1" > "$2"; echo '{"score":[1,2],"time":3}' > "$3" """,
                "copy", str(call.inputs["src"].path), str(call.outputs["out"]), str(call.info_path)]

    stage = Stage("copy", command, executable=Path("/bin/sh"))
    kwargs = {"settings": {"scale": 2}, "env": {"SECRET": "secret-value"}}
    src = Cache(tmp_path / "source")
    raw = tmp_path / "input"
    raw.write_bytes(b"sample")
    result = src.run(stage, inputs={"src": raw}, **kwargs)
    assert not result.cached
    folder = tmp_path / "exchange"
    summary = export_exchange(src, folder, [result.request_key[:12]])
    assert summary == verify_exchange(folder)
    manifest = (folder / "manifest.json").read_text()
    for secret in (str(tmp_path), "/bin/sh", "secret-value", "hostname", "command", "environment", "wall_time_s"):
        assert secret not in manifest
    moved = tmp_path / "moved"
    raw.rename(moved)
    dest = Cache(tmp_path / "dest")
    assert import_exchange(dest, folder)["imported"] == 1
    assert import_exchange(dest, folder)["reused"] == 1
    hit = dest.run(stage, inputs={"src": moved}, require_cached=True, **kwargs)
    assert hit.cached and hit.request_key == result.request_key
    assert hit.path.parent == dest.objects_dir and hit.path.read_bytes() == b"sample"
    assert hit.info == result.info == {"score": [1, 2], "time": 3}
    assert hit.execution["imported"] and "wall_time_s" not in hit.execution
    assert not hit.path.samefile(folder / "objects" / hit.path.name)
    assert not dest.stage_history("copy")


def store(cache, key, payload=b"data"):
    path = cache.make_temp_path()
    path.write_bytes(payload)
    return cache.store(request_key=key, stage_name="test", code_hash="c" * 64, inputs_spec={},
                       settings={}, temp_outputs={"out": (path, ".txt")}, info={"n": 2},
                       execution={"hostname": "private", "nondeterministic_outputs": ["out"]})["out"]


A = "a" * 64
B = "ab" * 32


@pytest.fixture
def exchange(tmp_path):
    cache = Cache(tmp_path / "source")
    store(cache, A)
    store(cache, B)
    folder = tmp_path / "transfer"
    export_exchange(cache, folder, all_requests=True)
    return folder


def test_selection_and_deduplication(tmp_path, exchange):
    assert verify_exchange(exchange) == {"request_keys": [A, B], "objects": 1, "size_bytes": 4}
    src = tmp_path / "source"
    target = tmp_path / "selected"
    for keys in ([], ["a"], ["0"], ["../"]):
        with pytest.raises(ValueError):
            export_exchange(src, target, keys)
    with pytest.raises(ValueError):
        export_exchange(src, target, [A], all_requests=True)
    assert export_exchange(src, target, ["aa", A])["request_keys"] == [A]
    with pytest.raises(FileExistsError):
        export_exchange(src, target, [B])
    assert verify_exchange(target)["request_keys"] == [A]


@pytest.mark.parametrize("damage", ["size", "hash", "extra", "missing", "symlink", "hardlink", "dirlink",
                                    "manifest_link", "version", "checksum", "fields", "traversal", "boolean", "duplicate"])
def test_verify_before_creating_destination(tmp_path, exchange, damage):
    obj = next((exchange / "objects").iterdir())
    manifest = exchange / "manifest.json"
    if damage in {"size", "hash"}:
        obj.write_bytes(b"BAD!" if damage == "hash" else b"!")
    elif damage == "extra":
        (exchange / "extra").touch()
    elif damage == "missing":
        obj.unlink()
    elif damage in {"symlink", "hardlink", "dirlink", "manifest_link"}:
        path = {"dirlink": obj.parent, "manifest_link": manifest}.get(damage, obj)
        outside = path.rename(tmp_path / "outside")
        if damage == "hardlink":
            os.link(outside, path)
        else:
            path.symlink_to(outside)
    elif damage == "duplicate":
        manifest.write_text('{"version":1,' + manifest.read_text()[1:])
    else:
        data = json.loads(manifest.read_text())
        row = data["requests"][A]
        if damage == "version":
            data["version"] = True
        elif damage == "checksum":
            row["info"]["n"] += 1
        elif damage == "fields":
            row["execution"] = {}
        elif damage == "traversal":
            row["outputs"]["out"]["ext"] = "./../../outside"
        else:
            row["outputs"]["out"]["size_bytes"] = True
        if damage != "checksum":
            data["requests_blake3"] = blake3_json(data["requests"])
        manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        verify_exchange(exchange)
    with pytest.raises(ValueError):
        import_exchange(tmp_path / "dest", exchange)
    assert not (tmp_path / "dest").exists()


@pytest.mark.parametrize("conflict", ["request", "object", "link"])
def test_no_partial_import_on_conflict(tmp_path, exchange, conflict):
    dest = Cache(tmp_path / "dest")
    unrelated = dest.requests_dir / "notes.json"
    unrelated.write_bytes(b"keep")
    obj = next((exchange / "objects").iterdir())
    if conflict == "request":
        store(dest, B, b"other")
    elif conflict == "object":
        (dest.objects_dir / obj.name).write_bytes(b"oops")
    else:
        (dest.requests_dir / f"{B}.json").symlink_to(unrelated)
    before = {p: p.read_bytes() for d in (dest.requests_dir, dest.objects_dir) for p in d.iterdir()}
    with pytest.raises(ValueError):
        import_exchange(dest, exchange)
    assert before == {p: p.read_bytes() for d in (dest.requests_dir, dest.objects_dir) for p in d.iterdir()}


def test_cli_json(tmp_path, capsys):
    parser = argparse.ArgumentParser()
    exchange_cli.register(parser.add_subparsers())
    cache = Cache(tmp_path / "src")
    store(cache, A)
    folder = tmp_path / "exchange"
    for action, options in [("export", ["--cache-dir", str(cache.root), "--key", "aa"]),
                            ("verify", []), ("import", ["--cache-dir", str(tmp_path / "dst")])]:
        args = parser.parse_args(["exchange", action, str(folder), "--json", *options])
        assert exchange_cli.dispatch(args) == 0
        assert json.loads(capsys.readouterr().out)["request_keys"] == [A]
    assert Cache(tmp_path / "dst").lookup(A)["out"].execution["nondeterministic_outputs"] == ["out"]


def test_reject_redirected_destination_and_nested_cache(tmp_path, exchange):
    dest = Cache(tmp_path / "dst")
    outside = tmp_path / "outside"
    dest.objects_dir.rename(outside)
    dest.objects_dir.symlink_to(outside)
    with pytest.raises(ValueError):
        import_exchange(dest, exchange)
    assert not list(outside.iterdir())
    with pytest.raises(ValueError):
        import_exchange(exchange / "nested", exchange)
    assert not (exchange / "nested").exists()


def test_object_and_request_can_have_the_same_filename(tmp_path):
    source = Cache(tmp_path / "source")
    path = source.make_temp_path()
    path.write_bytes(b"{}")
    key = source.hash_file(path)
    source.store(request_key=key, stage_name="json", code_hash=A, inputs_spec={}, settings={},
                 temp_outputs={"out": (path, ".json")}, info={}, execution={})
    folder = tmp_path / "exchange"
    export_exchange(source, folder, [key])
    dest = Cache(tmp_path / "dest")
    import_exchange(dest, folder)
    assert dest.lookup(key)["out"].path.read_bytes() == b"{}"

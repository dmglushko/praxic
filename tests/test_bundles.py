import json

import pytest

from praxic import Cache, bundle_saved_run, run_experiment


def test_save_preserves_unrelated_files(tmp_path):
    run = tmp_path / "run"
    objects = run / "objects"
    objects.mkdir(parents=True)
    names = ["notes.txt", "a" * 64 + ".dat", ".tmp-unrelated"]
    for name in names:
        (objects / name).write_text("keep")
    report = run_experiment(lambda: {"x": 1}, cache=Cache(tmp_path / "cache"))
    report.save(run)
    report.save(run, overwrite=True)
    bundle_saved_run(run)
    assert all((objects / name).read_text() == "keep" for name in names)


def test_save_refuses_wrong_destination(tmp_path):
    cache = Cache(tmp_path / "cache")
    report = run_experiment(lambda: None, cache=cache)
    with pytest.raises(ValueError, match="separate"):
        report.save(cache.root)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    run = tmp_path / "run"
    run.mkdir()
    (run / "objects").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="symlink"):
        report.save(run)
    assert not (run / "report.json").exists()


@pytest.mark.parametrize("name", ["report.csv", "report_long.csv", "report.json"])
def test_save_declines_unrelated_report_files(tmp_path, name):
    report = run_experiment(lambda: {}, cache=Cache(tmp_path / "cache"))
    existing = tmp_path / name
    existing.write_text(json.dumps({"unrelated": True}))
    with pytest.raises((ValueError, FileExistsError)):
        report.save(tmp_path, overwrite=True)
    assert json.loads(existing.read_text()) == {"unrelated": True}


@pytest.fixture
def received(tmp_path, monkeypatch):
    from praxic import Stage

    monkeypatch.chdir(tmp_path)
    source = tmp_path / "reading"
    source.write_bytes(b"value")
    cache = Cache(tmp_path / "sender")
    stage = Stage.from_cli("copy", binary="cp", input_flags={"source": ""}, output_flags={"out": ""})
    report = run_experiment(lambda run: {"r": run.run_stage(stage, inputs={"source": source})}, cache=cache)
    run = report.save(tmp_path / "received", bundle="none")
    obj = report.branches[0]["r"].path
    return run, obj, cache


def test_received_run_uses_only_the_chosen_cache(received, tmp_path, monkeypatch, capsys):
    from praxic import cli, load_run, saved_run_status

    run, obj, sender = received
    local = Cache(tmp_path / "recipient")
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(local.root))
    assert saved_run_status(run).missing_objects == (obj.name,)
    assert saved_run_status(run, cache_dir=local.root).cache_only == 0
    assert load_run(run).one().outputs["r"].path == local.objects_dir / obj.name
    assert load_run(run, cache=sender).one()["r"].path == obj
    assert cli.main(["run", "status", str(run), "--cache-dir", str(local.root)]) == 1
    assert "Missing:" in capsys.readouterr().out
    assert bundle_saved_run(run).missing_objects == (obj.name,)
    assert not (run / "objects" / obj.name).exists()
    assert saved_run_status(run, cache_dir=sender.root, verify=True).cache_only == 1
    assert bundle_saved_run(run, cache_dir=sender.root).linked == 1
    assert saved_run_status(run, cache_dir=local.root, verify=True).bundled == 1
    again = load_run(run).report.save(tmp_path / "another")
    assert (again / "objects" / obj.name).samefile(obj)


def test_report_cannot_choose_an_arbitrary_bundle_source(received, tmp_path):
    from praxic import load_run, saved_run_status

    run, obj, _ = received
    other = tmp_path / "private.csv"
    other.write_bytes(b"other")
    payload = json.loads((run / "report.json").read_bytes())
    desc = payload["branches"][0]["outputs"]["r"]["$artifact"]
    desc["path"] = str(other)
    (run / "report.json").write_text(json.dumps(payload))
    assert saved_run_status(run).missing_objects == (obj.name,)
    assert bundle_saved_run(run).missing == 1
    assert not (run / "objects" / obj.name).exists()
    assert other.stat().st_nlink == 1
    desc["object"] = str(other)
    (run / "report.json").write_text(json.dumps(payload))
    for action in (saved_run_status, bundle_saved_run, load_run):
        with pytest.raises(ValueError, match="object name"):
            action(run)


@pytest.mark.parametrize("damage", ["size", "contents", "symlink", "fifo"])
def test_verify_every_link_and_leave_no_bad_object(received, damage, tmp_path):
    import os
    from praxic import saved_run_status

    run, obj, sender = received
    if damage in ("size", "contents"):
        obj.chmod(0o644)
        obj.write_bytes(b"other" if damage == "contents" else b"too many bytes")
        obj.chmod(0o444)
    elif damage == "symlink":
        obj.symlink_to(obj.rename(tmp_path / "target"))
    else:
        obj.unlink()
        os.mkfifo(obj)
    status = saved_run_status(run, cache_dir=sender.root, verify=True)
    assert status.corrupted == (obj.name,) and not status.cache_only
    with pytest.raises(ValueError):
        bundle_saved_run(run, cache_dir=sender.root)
    assert not (run / "objects").exists() or not list((run / "objects").iterdir())


def test_preexisting_bundle_is_checked_and_never_replaced(received):
    from praxic import saved_run_status

    run, obj, sender = received
    destination = run / "objects" / obj.name
    destination.parent.mkdir(exist_ok=True)
    destination.write_bytes(b"other")
    with pytest.raises(ValueError, match="hash mismatch"):
        bundle_saved_run(run, cache_dir=sender.root)
    assert destination.read_bytes() == b"other"
    assert saved_run_status(run, verify=True).corrupted == (obj.name,)


def test_link_fallback_verifies_a_private_copy(received, monkeypatch):
    import errno
    import os
    from praxic import saved_run_status

    run, obj, sender = received
    link = os.link

    def different_filesystem(src, dst, **kw):
        if src == obj:
            raise OSError(errno.EXDEV, "separate devices")
        return link(src, dst, **kw)

    monkeypatch.setattr(os, "link", different_filesystem)
    assert bundle_saved_run(run, cache_dir=sender.root, mode="link").left_in_cache == 1
    assert bundle_saved_run(run, cache_dir=sender.root).copied == 1
    assert not obj.samefile(run / "objects" / obj.name)
    assert saved_run_status(run, verify=True).bundled == 1


def test_do_not_create_files_through_a_received_lock(received, tmp_path):
    run, _, sender = received
    target = tmp_path / "other"
    lock = run / ".report.lock"
    lock.unlink()
    lock.symlink_to(target)
    with pytest.raises(OSError):
        bundle_saved_run(run, cache_dir=sender.root)
    assert not target.exists()


def test_machine_readable_transfer_reports_all_object_states(received, tmp_path, capsys):
    from praxic import cli

    run, obj, sender = received

    def request(command, cache, *options, code=0):
        assert cli.main(["run", command, str(run), "--cache", str(cache), *options, "--json"]) == code
        captured = capsys.readouterr()
        assert captured.err == ""
        return json.loads(captured.out)

    empty = tmp_path / "empty"
    for command in ("status", "bundle"):
        report = request(command, empty, code=1)
        assert report["status"] == "missing" and report["missing_objects"] == [obj.name]
        assert report["scope"] == "outputs"
    assert not empty.exists()
    before = request("status", sender.root, "--stages", "--verify")
    assert before["status"] == "cache_only" and before["cache_only"] == 1
    assert before["verify"] is True and before["scope"] == "stages"
    assert request("bundle", sender.root)["linked"] == 1
    assert request("bundle", empty)["already_present"] == 1
    after = request("status", empty, "--verify")
    assert after["status"] == "bundled" and after["bundled"] == 1
    bundled = run / "objects" / obj.name
    bundled.unlink()
    bundled.write_bytes(b"wrong")
    assert request("status", empty)["verify"] is False
    damaged = request("status", empty, "--verify", code=1)
    assert damaged["status"] == "corrupted" and damaged["corrupted"] == [obj.name]
    assert request("bundle", empty, code=2)["status"] == "error"


def test_repeated_object_cannot_mask_an_inconsistent_size(received):
    from praxic import saved_run_status

    run, obj, sender = received
    path = run / "report.json"
    payload = json.loads(path.read_bytes())
    outputs = payload["branches"][0]["outputs"]
    desc = outputs["r"]["$artifact"]
    outputs["again"] = {"$artifact": {**desc, "size_bytes": desc["size_bytes"] + 1}}
    path.write_text(json.dumps(payload))
    for fn in (saved_run_status, bundle_saved_run):
        with pytest.raises(ValueError, match="Conflicting artifact sizes"):
            fn(run, cache_dir=sender.root)
    assert not (run / "objects" / obj.name).exists()

"""The same run can seed a cache and supply evidence for a study."""

from pathlib import Path

import pytest

from praxic import (
    Cache, Stage, add_study_entry, create_study, export_exchange, import_exchange,
    pack_study, restore_study, run_experiment, study_inventory, study_status, verify_exchange,
)


@pytest.fixture
def saved(tmp_path):
    source = tmp_path / "input.txt"
    source.write_bytes(b"observation")
    cache = Cache(tmp_path / "cache")
    stage = Stage.from_cli("copy", binary="cp", input_flags={"source": ""}, output_flags={"out": ""})

    def experiment(run):
        return {"result": run.run_stage(stage, inputs={"source": source})}

    report = run_experiment(experiment, cache=cache)
    report.save(tmp_path / "runs" / "first")
    result = report.branches[0]["result"]
    artifact = tmp_path / "runs" / "first" / "objects" / result.path.name
    assert artifact.samefile(result.path)
    study = tmp_path / "notes.json"
    create_study(study, "First run")
    name = artifact.relative_to(tmp_path).as_posix()
    add_study_entry(study, "first", "observation", "One measurement", files=[("dataset", name)])
    return cache, result, artifact, study, name


def test_exchange_after_saving_and_importing_into_linked_cache(tmp_path, saved):
    cache, result, artifact, _, _ = saved
    destination = tmp_path / "exchange"
    summary = export_exchange(cache, destination, all_requests=True)
    assert summary == verify_exchange(destination)
    copy = destination / "objects" / artifact.name
    assert copy.read_bytes() == b"observation" and not copy.samefile(artifact)
    assert import_exchange(cache, destination)["reused"] == 1
    other = Cache(tmp_path / "second")
    assert import_exchange(other, destination)["imported"] == 1
    assert other.lookup(result.request_key)["out"].path.read_bytes() == b"observation"
    assert result.path.samefile(artifact)


def test_study_can_share_one_output_without_the_rest_of_the_run(tmp_path, saved):
    _, _, artifact, study, name = saved
    metadata = study_inventory(study)
    assert metadata["source_status"]["first"]["status"] == "current"
    assert metadata["files"][0]["included"] is False
    archive = tmp_path / "study.pack"
    preview = study_inventory(study, include=[name])
    pack_study(study, archive, include=[name], expected=preview)
    target = tmp_path / "restored"
    assert restore_study(archive, target) == preview
    assert (target / name).read_bytes() == artifact.read_bytes()
    assert (target / name).stat().st_nlink == 1 and not (target / name).samefile(artifact)
    assert not (target / Path(name).parents[1] / "report.json").exists()
    assert study_status(target / "study.json")["changes"] == []


@pytest.mark.parametrize("damage", ["writable", "corrupted"])
def test_only_verified_read_only_objects_may_be_linked(tmp_path, saved, damage):
    cache, _, artifact, study, name = saved
    original = tmp_path / "original"
    export_exchange(cache, original, all_requests=True)
    artifact.chmod(0o644)
    if damage == "corrupted":
        artifact.write_bytes(b"Xbservation")
        artifact.chmod(0o444)
    with pytest.raises(ValueError):
        study_inventory(study)
    with pytest.raises(ValueError):
        pack_study(study, tmp_path / "bad.pack", include=[name])
    with pytest.raises(ValueError):
        export_exchange(cache, tmp_path / "broken", all_requests=True)
    with pytest.raises(ValueError):
        import_exchange(cache, original)
    assert not (tmp_path / "bad.pack").exists()
    assert not (tmp_path / "broken").exists()


def test_linked_requests_and_transport_objects_are_still_rejected(tmp_path, saved):
    cache, result, artifact, _, _ = saved
    directory = tmp_path / "transfer"
    export_exchange(cache, directory, all_requests=True)
    obj = directory / "objects" / artifact.name
    obj.unlink()
    obj.hardlink_to(artifact)
    with pytest.raises(ValueError):
        verify_exchange(directory)
    record = cache.requests_dir / f"{result.request_key}.json"
    record.chmod(0o444)
    (tmp_path / "alias").hardlink_to(record)
    with pytest.raises(ValueError):
        export_exchange(cache, tmp_path / "bad", all_requests=True)

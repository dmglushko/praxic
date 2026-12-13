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

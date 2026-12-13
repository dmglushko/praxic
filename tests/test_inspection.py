import json
import sys
from hashlib import sha256

import pytest

from praxic import Cache, Stage, run_experiment
from praxic.inspection import inspect_run


def call(name, output, inputs=None, status="MISS"):
    return {"stage": name, "status": status, "dry_run": False, "warnings": [],
            "request_identity": {"inputs": inputs or {}, "env": "SECRET"},
            "execution": {"command": "SECRET"}, "content_ids": {"out": output * 64}}


def artifact(letter):
    return {"$artifact": {"content_id": letter * 64, "path": "/SECRET"}}


def report():
    return {
        "saved_run": True, "format_version": 2, "branch_count": 2, "dry_run": False,
        "warnings": ["SECRET"], "cache_root": "/SECRET",
        "branches": [
            {"index": 0, "choices": {"case": "one"}, "error": None,
             "outputs": {"$map": {
                 "$table": {"$record": "SECRET", "data": {"$tuple": [artifact("c")]}},
                 "direct": artifact("a"), "metric": "c" * 64, "other": artifact("f"),
                 "escaped": {"$map": artifact("c")}, "filename": {"$path": "/SECRET"},
             }},
             "stages": [
                 call("before", "f", {"x": "a" * 64}),
                 call("seed", "a", status="HIT"),
                 call("join", "b", {"x": ["f" * 64, "a" * 64]}, "REUSED"),
                 call("join", "c", {"x": "b" * 64}),
                 call("seed", "d"),
             ]},
            {"index": 1, "choices": {"case": "two"}, "error": None,
             "outputs": {"file": artifact("e")},
             "stages": [dict(call("other", "e", {"x": "a" * 64}), warnings=["SECRET"])]},
        ],
    }


def inspect(tmp_path, data, stage="seed"):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(data))
    result = inspect_run(path, stage=stage)
    serialized = json.dumps(result, allow_nan=False)
    assert "SECRET" not in serialized
    assert json.loads(serialized) == result
    assert result["report_sha256"] == sha256(path.read_bytes()).hexdigest()
    return result


def test_forward_trace_with_lists_repeats_records_and_escaped_maps(tmp_path):
    result = inspect(tmp_path, report())
    assert result["status"] == "complete"
    assert result["counts"] == {"fresh": 4, "hit": 1, "reused": 1}
    assert result["warning_count"] == 1
    assert result["stages"] == ["before", "join", "other", "seed"]
    assert result["branches"][1] == {"index": 1, "choices": {"case": "two"}, "outputs": ["file"]}
    assert result["trace"]["branches"] == [{
        "index": 0, "sources": [1, 4], "downstream": [
            {"position": 2, "stage": "join"}, {"position": 3, "stage": "join"},
        ], "outputs": ["$table", "direct"],
    }]
    assert result["trace"]["limitations"]
    assert inspect(tmp_path, report(), "Seed")["status"] == "incomplete"


def test_public_run_after_eviction(tmp_path):
    cache = Cache(tmp_path / "cache")
    seed = Stage.from_cli("seed", binary=sys.executable,
                          extra_args=["-c", "import sys;open(sys.argv[2], 'w').write('a')"])
    copy = Stage.from_cli("copy", binary=sys.executable, input_flags={"source": "--source"},
                          extra_args=["-c", "import sys,shutil;shutil.copyfile(sys.argv[2],sys.argv[4])"])

    def pipeline(run):
        source = run.run_stage(seed)
        return {"copy": run.run_stage(copy, inputs={"source": source}), "value": 1}

    directory = tmp_path / "run"
    run_experiment(pipeline, cache=cache).save(directory, bundle="none")
    cache.clean(all_entries=True)
    metadata = inspect_run(directory)
    assert metadata == inspect_run(str(directory / "report.json"))
    assert metadata["status"] == "complete"
    assert metadata["trace"] is None
    assert metadata["counts"]["fresh"] == 2
    result = inspect_run(directory, stage="seed")
    assert result["status"] == "complete"
    assert result["trace"]["branches"] == [{
        "index": 0, "sources": [0], "downstream": [{"position": 1, "stage": "copy"}],
        "outputs": ["copy"],
    }]


@pytest.mark.parametrize("damage", [
    lambda r: r.pop("saved_run"),
    lambda r: r.update(format_version=1),
    lambda r: r.update(branch_count=True),
    lambda r: r.update(selection={"case": ["one"]}),
    lambda r: r.update(branch_limit=2),
    lambda r: r.pop("dry_run"),
    lambda r: r.pop("warnings"),
    lambda r: r.update(cache_hits=2),
    lambda r: r["branches"][1].update(index=0),
    lambda r: r["branches"][0].pop("error"),
    lambda r: r["branches"][0].pop("outputs"),
    lambda r: r["branches"][0].update(stages=None),
    lambda r: r["branches"][0]["stages"][1].update(cached=False),
    lambda r: r["branches"][0]["stages"][1].update(status=[]),
    lambda r: r["branches"][0]["stages"][1].update(dry_run=True),
    lambda r: r["branches"][0]["stages"][1].pop("content_ids"),
    lambda r: r["branches"][0]["stages"][2].pop("request_identity"),
    lambda r: r["branches"][0]["stages"][2].update(request_identity={"inputs": {"a": [None]}}),
    lambda r: r["branches"][0].update(outputs={"file": {"$artifact": {}}}),
])
def test_incomplete_metadata(tmp_path, damage):
    data = report()
    damage(data)
    result = inspect(tmp_path, data)
    assert result["status"] == "incomplete"
    assert result["issues"]


def test_failed_branch(tmp_path):
    data = report()
    data["branches"][1]["error"] = "SECRET"
    result = inspect(tmp_path, data, None)
    assert result["failures"] == [1]
    assert result["status"] == "incomplete"


def test_unreadable_or_invalid_json(tmp_path):
    assert inspect_run(tmp_path / "SECRET")["report_sha256"] is None
    for raw in (b'{', b'{"a":1,"a":2}', b'NaN', b'1e400', b'\xff'):
        (tmp_path / "report.json").write_bytes(raw)
        result = inspect_run(tmp_path)
        assert result["issues"] == ["invalid report JSON"]
        assert result["report_sha256"] == sha256(raw).hexdigest()
    for stage in ("", " ", 1):
        with pytest.raises(ValueError):
            inspect_run(tmp_path, stage=stage)


def test_path_like_choice_labels_are_withheld(tmp_path):
    data = report()
    data["branches"][0]["choices"] = {"file": "/SECRET", "case": "one"}
    result = inspect(tmp_path, data)
    assert result["branches"][0]["choices"] == {"file": None, "case": "one"}


def test_selected_rows_keep_their_full_indices(tmp_path):
    data = report()
    data["branches"][1]["index"] = 17
    assert "noncontiguous branch indices" in inspect(tmp_path, data)["issues"]
    data["selection"] = {"case": ["one", "two"]}
    assert inspect(tmp_path, data)["issues"] == ["partial run (selection)"]

import copy
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from praxic import Cache, Stage, compare, run_experiment
from praxic.review import review_protocol
from praxic.tables import check_table, export_table

ROOT = Path(__file__).resolve().parents[1]
WRITE = "import sys;open(sys.argv[2],'w').write('fixed')"
QUADRATURE = {
    "case": "case", "method": "method", "panels": "panels",
    "evaluations": {"output": "evaluations"}, "absolute_error": {"output": ["absolute_error"]},
}


def stage(name):
    return Stage.from_cli(name, binary=sys.executable, extra_args=["-c", WRITE])


def jsonable(result):
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def export(run, dest, columns):
    return jsonable(export_table(run, dest, columns=columns))


def check(run, dest, **kw):
    return jsonable(check_table(run, dest, **kw))


def load(run):
    return json.loads((run / "report.json").read_text())


def write(run, report):
    (run / "report.json").write_text(json.dumps(report, indent=2))


@pytest.fixture(scope="module")
def quadrature(tmp_path_factory):
    out = tmp_path_factory.mktemp("quad") / "integrals"
    subprocess.run([sys.executable, ROOT / "examples" / "quadrature.py", "--out", out], check=True,
                   capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, cwd=out.parent)
    return out


@pytest.fixture(scope="module")
def timed(tmp_path_factory):
    """Two saved runs of one pipeline: the first measures, the second is served from cache."""
    base = tmp_path_factory.mktemp("timed")
    gen = stage("gen")

    def pipe(run):
        k = compare("k", ["a", "b"])
        art = run.run_stage(gen, settings={"tag": k})
        with run.stage_group("ref"):
            run.run_stage(gen, settings={"tag": "shared"})
        return {"k": k, "n": 3, "mesh": art, "nested": {"x": 1.5, "$y": True}}

    cache = Cache(base / "cache")
    first = run_experiment(pipe, cache=cache, repeats=2).save(base / "first", bundle="none")
    second = run_experiment(pipe, cache=cache, repeats=2).save(base / "second", bundle="none")
    return first, second


TIMED = {
    "k": "k", "n": "n", "x": {"output": ["nested", "x"]}, "y": {"output": ["nested", "$y"]},
    "mesh": {"artifact": "mesh"}, "gen_wall": {"stage": "gen", "group": None, "metric": "wall_time_s"},
}


def copy_run(run, tmp_path, name="run"):
    dest = tmp_path / name
    dest.mkdir()
    (dest / "report.json").write_bytes((run / "report.json").read_bytes())
    return dest


# ---------------------------------------------------------------------------- real runs


def test_quadrature_table_feeds_review_protocol(quadrature, tmp_path):
    dest = tmp_path / "table"
    result = export(quadrature, dest, QUADRATURE)
    raw = (quadrature / "report.json").read_bytes()
    assert result["status"] == "exported" and result["issues"] == []
    assert result["source_sha256"] == sha256(raw).hexdigest()
    assert sorted(os.listdir(dest)) == ["provenance.json", "table.csv"]
    assert sorted(os.listdir(tmp_path)) == ["table"]
    table = (dest / "table.csv").read_bytes()
    assert result["table_sha256"] == sha256(table).hexdigest()
    assert result["provenance_sha256"] == sha256((dest / "provenance.json").read_bytes()).hexdigest()

    lines = table.decode().split("\r\n")
    assert lines[0] == "case,method,panels,evaluations,absolute_error" and lines[-1] == ""
    report = load(quadrature)
    provenance = json.loads((dest / "provenance.json").read_text())
    assert provenance["source"] == {"file": "report.json", "sha256": result["source_sha256"],
                                    "format_version": 2, "branch_count": 16}
    assert provenance["transformation"]["name"] == "praxic.tables.export_table"
    assert provenance["transformation"]["version"] == 1
    for row, line in zip(provenance["rows"], lines[1:]):
        branch = next(b for b in report["branches"] if b["index"] == row["branch"])
        assert row["choices"] == branch["choices"]
        assert [c["value"] for c in row["cells"]] == [branch["outputs"][k] for k in QUADRATURE]
        assert line.split(",")[4] == repr(branch["outputs"]["absolute_error"])
    assert [r["branch"] for r in provenance["rows"]] == list(range(16))

    protocol = ROOT / "examples" / "quadrature-review.json"
    from_table = review_protocol(dest / "table.csv", protocol)
    from_run = review_protocol(quadrature, protocol)
    assert from_table["status"] == from_run["status"] == "comparable"
    assert from_table["source_sha256"] == result["table_sha256"]
    strip = lambda pairs: [(p["match"], p["baseline"]["cost"], p["candidate"]["cost"],
                            p["baseline"]["progress"]) for p in pairs]
    assert strip(from_table["pairs"]) == strip(from_run["pairs"])

    # The stage reports its own time, so the default metric is admitted for these fresh calls.
    timed = export(quadrature, tmp_path / "timed", {"case": "case", "seconds": {"stage": "integrate"}})
    assert timed["status"] == "exported", timed["issues"]
    cells = [r["cells"][1] for r in json.loads((tmp_path / "timed" / "provenance.json").read_text())["rows"]]
    assert [c["value"] for c in cells] == [b["stages"][0]["time_s"] for b in report["branches"]]
    assert all(c["metric"] == "time_s" and c["status"] == "MISS" and c["measurement_id"] for c in cells)
    assert check(quadrature, tmp_path / "timed")["status"] == "verified"

    verified = check(quadrature, dest, columns=QUADRATURE)
    assert verified["status"] == "verified", verified
    assert verified["claimed"]["table_sha256"] == verified["table_sha256"] == result["table_sha256"]
    assert verified["declaration_sha256"] == result["declaration_sha256"]


def test_fresh_timings_artifacts_and_nested_outputs(timed, tmp_path):
    first, _ = timed
    result = export(first / "report.json", tmp_path / "t", TIMED)
    assert result["status"] == "exported", result["issues"]
    report = load(first)
    provenance = json.loads((tmp_path / "t" / "provenance.json").read_text())
    rows = (tmp_path / "t" / "table.csv").read_text().splitlines()
    assert rows[0] == "k,n,x,y,mesh,gen_wall"
    for row, line in zip(provenance["rows"], rows[1:]):
        branch = report["branches"][row["branch"]]
        call = branch["stages"][0]
        cells = {c["column"]: c for c in row["cells"]}
        assert cells["y"] == {"column": "y", "kind": "output", "type": "bool", "value": True}
        assert cells["mesh"]["content_id"] == call["content_ids"]["out"]
        timing = cells["gen_wall"]
        assert timing["measurement_id"] == call["execution"]["measurement_id"]
        assert len(timing["measurement_id"]) == 32
        assert (timing["step"], timing["status"], timing["repeats"], timing["samples"]) == (0, "MISS", 2, 2)
        assert timing["value"] == call["wall_time_s"]
        assert line.split(",")[3:] == ["true", call["content_ids"]["out"], repr(call["wall_time_s"])]
    assert check(first, tmp_path / "t")["status"] == "verified"


def test_cached_reused_and_ambiguous_timings_are_refused(timed, tmp_path):
    first, second = timed
    hit = export(second, tmp_path / "a", {"t": {"stage": "gen", "group": None}})
    assert hit["status"] == "incomplete" and not (tmp_path / "a").exists()
    assert all("status 'HIT'" in issue for issue in hit["issues"]) and len(hit["issues"]) == 2

    # Branch 1 reads the shared "ref" call that branch 0 stored earlier in the same run.
    ref = export(first, tmp_path / "b", {"t": {"stage": "gen", "group": "ref", "metric": "wall_time_s"}})
    assert ref["issues"] == [
        "branch 1 step 1 (stage 'gen' group 'ref') was not measured in this run (status 'HIT')"]
    ambiguous = export(first, tmp_path / "c", {"t": {"stage": "gen"}})
    assert "matches 2 stage calls" in ambiguous["issues"][0]
    missing = export(first, tmp_path / "d", {"t": {"stage": "nope"}})
    assert missing["issues"][0] == "branch 0: stage 'nope' not found"
    # The stage reports no info["time"], so time_s is absent and cannot be exported.
    no_info = export(first, tmp_path / "e", {"t": {"stage": "gen", "group": None}})
    assert no_info["status"] == "incomplete"

    gen = stage("gen2")

    def pipe(run):
        compare("k", [1, 2])
        run.run_stage(gen, cache="off")
        return {}

    reused = run_experiment(pipe, cache=Cache(tmp_path / "cache")).save(tmp_path / "reused", bundle="none")
    result = export(reused, tmp_path / "f", {"t": {"stage": "gen2", "metric": "wall_time_s"}})
    assert result["issues"] == ["branch 1 step 0 (stage 'gen2') was not measured in this run (status 'REUSED')"]


def test_timing_identity_comparisons_scale_linearly(quadrature, tmp_path, monkeypatch):
    import praxic.tables as tables

    comparisons = 0

    class Fingerprint(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            nonlocal comparisons
            comparisons += 1
            return super().__eq__(other)

    observe = tables._observation

    def counted(*args):
        obs, fp = observe(*args)
        return obs, Fingerprint(fp) if fp is not None else None

    monkeypatch.setattr(tables, "_observation", counted)
    result = export(quadrature, tmp_path / "table", {"seconds": {"stage": "integrate"}})
    assert result["status"] == "exported"
    assert comparisons <= 2 * result["rows"]


def test_duplicate_timing_reports_first_other_claim_even_with_contradictory_flags(timed, tmp_path):
    run = copy_run(timed[0], tmp_path)
    report = load(run)
    first, second = report["branches"]
    call = first["stages"][0]
    first["stages"].append({**call, "stage": "other", "cached": True})
    second["stages"][0] = call
    write(run, report)
    result = export(run, tmp_path / "table", {"t": TIMED["gen_wall"]})
    assert result["issues"] == [
        "branch 0 step 0 (stage 'gen' group None) shares its measurement with branch 0 step 2",
        "branch 1 step 0 (stage 'gen' group None) shares its measurement with branch 0 step 0",
    ]
    assert not (tmp_path / "table").exists()


def test_edited_timing_evidence_is_refused(timed, tmp_path):
    first = timed[0]
    columns = {"t": {"stage": "gen", "group": "ref", "metric": "wall_time_s"}}

    # A cache hit relabelled as a fresh call duplicates the measurement of branch 0.
    run = copy_run(first, tmp_path, "relabelled")
    report = load(run)
    call = report["branches"][1]["stages"][1]
    call.update(status="MISS", cached=False)
    write(run, report)
    result = export(run, tmp_path / "a", columns)
    assert any("shares its measurement with branch 0 step 1" in i for i in result["issues"])

    # A copied fresh record duplicates evidence even under another stage name.
    run = copy_run(first, tmp_path, "copied")
    report = load(run)
    stages = report["branches"][0]["stages"]
    stages.append({**copy.deepcopy(stages[0]), "stage": "other"})
    write(run, report)
    result = export(run, tmp_path / "b", {"t": {"stage": "gen", "group": None, "metric": "wall_time_s"}})
    assert "branch 0 step 0 (stage 'gen' group None) shares its measurement with branch 0 step 2" in result["issues"]

    # A headline timing that its statistics do not support.
    run = copy_run(first, tmp_path, "faster")
    report = load(run)
    report["branches"][0]["stages"][0]["wall_time_s"] /= 2
    write(run, report)
    result = export(run, tmp_path / "c", {"t": {"stage": "gen", "group": None, "metric": "wall_time_s"}})
    assert "not corroborated" in result["issues"][0]

    # Statistics that contradict their own samples.
    run = copy_run(first, tmp_path, "samples")
    report = load(run)
    report["branches"][0]["stages"][0]["execution"]["benchmark"]["wall_time_s"]["samples"][0] = 99.0
    write(run, report)
    result = export(run, tmp_path / "d", {"t": {"stage": "gen", "group": None, "metric": "wall_time_s"}})
    assert "summary is inconsistent" in result["issues"][0]

    # A MISS whose flags say it was cached, and a malformed measurement ID.
    for name, edit in (("flags", lambda s: s.update(cached=True)),
                       ("id", lambda s: s["execution"].update(measurement_id="not-an-id"))):
        run = copy_run(first, tmp_path, name)
        report = load(run)
        edit(report["branches"][0]["stages"][0])
        write(run, report)
        result = export(run, tmp_path / f"e{name}", {"t": {"stage": "gen", "group": None, "metric": "wall_time_s"}})
        assert result["status"] == "incomplete"
    assert not any(p.name.startswith("e") for p in tmp_path.iterdir())


# ---------------------------------------------------------------------------- report validation


def edited(first, tmp_path, name, change):
    run = copy_run(first, tmp_path, name)
    report = load(run)
    change(report)
    write(run, report)
    return run


@pytest.mark.parametrize("name,change,expected", [
    ("failed", lambda r: r["branches"][1].update(error="boom"), "branch 1 failed"),
    ("dry", lambda r: r.update(dry_run=True), "dry_run must be false"),
    ("selection", lambda r: r.update(selection={"k": ["a"]}), "partial run (selection)"),
    ("limit", lambda r: r.update(branch_limit=1), "partial run (branch_limit)"),
    ("stopped", lambda r: r["branches"][0].update(dry_run_stopped="x"), "stopped during dry run"),
    ("dup", lambda r: r["branches"][1].update(index=0), "duplicate branch index"),
    ("dropped", lambda r: r["branches"].pop(0), "inconsistent branch_count"),
    ("renumbered", lambda r: (r["branches"].pop(0), r.update(branch_count=1)), "duplicate branch index"),
    ("version", lambda r: r.update(format_version=3), "unsupported report format_version"),
    ("unsaved", lambda r: r.pop("saved_run"), "expected a saved run"),
    ("choices", lambda r: r["branches"][0].update(choices={"k": 1}), "invalid choice labels"),
])
def test_partial_failed_and_inconsistent_reports(timed, tmp_path, name, change, expected):
    run = edited(timed[0], tmp_path, name, change)
    result = export(run, tmp_path / "out", {"k": "k"})
    assert result["status"] == "incomplete" and not (tmp_path / "out").exists()
    assert any(expected in issue for issue in result["issues"]), result["issues"]


@pytest.mark.parametrize("text,expected", [
    (b"{not json", "report:"),
    (b'{"saved_run": true, "saved_run": true}', "duplicate JSON key"),
    (b'{"saved_run": true, "format_version": 2, "dry_run": false, "x": NaN}', "invalid JSON number"),
    (b"\xff\xfe", "report:"),
    (b"[]", "expected a saved run"),
])
def test_malformed_report_bytes(tmp_path, text, expected):
    run = tmp_path / "run"
    run.mkdir()
    (run / "report.json").write_bytes(text)
    result = export(run, tmp_path / "out", {"k": "k"})
    assert result["status"] == "incomplete" and expected in result["issues"][0]
    assert result["source_sha256"] == sha256(text).hexdigest()


def test_missing_and_unsuitable_values(timed, tmp_path):
    first = timed[0]
    cases = {
        "absent": ({"v": "missing"}, "branch 0: missing output 'missing'"),
        "nested": ({"v": {"output": ["nested", "z"]}}, "branch 0: missing output 'nested.z'"),
        "through_scalar": ({"v": {"output": ["n", "z"]}}, "output 'n' is not a mapping"),
        "artifact": ({"v": "mesh"}, "declare it with \"artifact\""),
        "mapping": ({"v": "nested"}, "is not a scalar"),
        "not_artifact": ({"v": {"artifact": "n"}}, "is not an artifact"),
    }
    for name, (columns, expected) in cases.items():
        result = export(first, tmp_path / name, columns)
        assert result["status"] == "incomplete" and expected in result["issues"][0], (name, result)

    run = edited(first, tmp_path, "values", lambda r: [
        b["outputs"].update(none=None, inf={"$float": "inf"}, tup={"$tuple": [1]}) for b in r["branches"]])
    for key in ("none", "inf", "tup"):
        result = export(run, tmp_path / f"v_{key}", {"v": key})
        assert result["status"] == "incomplete" and len(result["issues"]) == 2
        assert {i.split(":")[0] for i in result["issues"]} == {"branch 0", "branch 1"}
    run = edited(first, tmp_path, "tagged", lambda r: r["branches"][0]["outputs"].update(
        nested={"$artifact": {"x": 1}}))
    result = export(run, tmp_path / "tagged_out", {"v": {"output": ["nested", "x"]}})
    assert "output 'nested' is not a mapping" in result["issues"][0]


# ---------------------------------------------------------------------------- arguments and paths


@pytest.mark.parametrize("columns", [
    {}, [], {"": "k"}, {" ": "k"}, {"a\nb": "k"}, {"﻿k": "k"}, {"k": ""}, {"k": []}, {"k": [""]},
    {"k": 3}, {"k": {}}, {"k": {"output": "k", "stage": "s"}}, {"k": {"output": "k", "group": None}},
    {"k": {"stage": ""}}, {"k": {"stage": "s", "metric": "cpu"}}, {"k": {"stage": "s", "group": 1}},
    {"k": {"stage": "s", "group": ""}}, {"k": {"artifact": ["a", 1]}}, {1: "k"},
])
def test_invalid_declarations_raise(timed, tmp_path, columns):
    with pytest.raises(ValueError):
        export_table(timed[0], tmp_path / "out", columns=columns)
    assert not (tmp_path / "out").exists()


def test_destination_guards(timed, tmp_path):
    first = timed[0]
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep").write_text("mine")
    empty = tmp_path / "empty"
    empty.mkdir()
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "nowhere")
    for target in (existing, empty, link, tmp_path / "keep.txt"):
        if target.name == "keep.txt":
            target.write_text("x")
        with pytest.raises(FileExistsError):
            export_table(first, target, columns={"k": "k"})
    assert (existing / "keep").read_text() == "mine" and os.listdir(empty) == []
    for bad in (first / "tables", first, tmp_path / "no" / "parent", "", "."):
        with pytest.raises((ValueError, FileExistsError)):
            export_table(first, bad, columns={"k": "k"})
    with pytest.raises(OSError):
        export_table(tmp_path / "absent", tmp_path / "x", columns={"k": "k"})
    with pytest.raises(TypeError):
        export_table(first, None, columns={"k": "k"})
    assert sorted(os.listdir(first)) == sorted(os.listdir(timed[0]))
    assert not (first / "tables").exists()


def test_failed_publish_leaves_nothing(timed, tmp_path, monkeypatch):
    def refuse(*args):
        raise OSError("simulated rename failure")

    monkeypatch.setattr(os, "rename", refuse)
    with pytest.raises(OSError, match="simulated"):
        export_table(timed[0], tmp_path / "out", columns={"k": "k"})
    assert os.listdir(tmp_path) == []


def test_publish_does_not_replace_a_directory_filled_meanwhile(timed, tmp_path, monkeypatch):
    real_rename = os.rename

    def racing(src, dst):
        Path(dst).mkdir(exist_ok=True)
        (Path(dst) / "theirs").write_text("keep")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", racing)
    with pytest.raises(OSError):
        export_table(timed[0], tmp_path / "out", columns={"k": "k"})
    assert os.listdir(tmp_path) == ["out"] and os.listdir(tmp_path / "out") == ["theirs"]


# ---------------------------------------------------------------------------- check_table


@pytest.fixture
def exported(timed, tmp_path):
    run = copy_run(timed[0], tmp_path)
    dest = tmp_path / "table"
    assert export(run, dest, TIMED)["status"] == "exported"
    return run, dest


def snapshot(*folders):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for f in folders for p in sorted(f.rglob("*")) if p.is_file()}


def test_check_never_writes_and_verifies(exported):
    run, dest = exported
    before = snapshot(run, dest)
    result = check(run / "report.json", dest, columns=TIMED)
    assert result["status"] == "verified" and result["rows"] == 2
    assert snapshot(run, dest) == before and sorted(os.listdir(dest)) == ["provenance.json", "table.csv"]


def test_check_detects_changed_table(exported):
    run, dest = exported
    table = dest / "table.csv"
    table.write_bytes(table.read_bytes().replace(b"\r\na,3,", b"\r\na,4,"))
    result = check(run, dest)
    assert result["status"] == "mismatch"
    assert result["mismatches"] == ["table.csv SHA-256 differs from the provenance claim",
                                    "table.csv differs from the table rederived from the run"]


def test_check_detects_consistently_forged_table(exported):
    run, dest = exported
    table = dest / "table.csv"
    table.write_bytes(table.read_bytes().replace(b"\r\na,3,", b"\r\na,4,"))
    provenance = json.loads((dest / "provenance.json").read_text())
    provenance["table"]["sha256"] = sha256(table.read_bytes()).hexdigest()
    provenance["rows"][0]["cells"][1]["value"] = 4
    (dest / "provenance.json").write_text(json.dumps(provenance))
    result = check(run, dest)
    assert result["status"] == "mismatch"
    assert "table.csv differs from the table rederived from the run" in result["mismatches"]
    assert "provenance.rows[0].cells[1].value differs from the rederived value" in result["mismatches"]


def test_check_detects_source_changes(exported):
    run, dest = exported
    report = load(run)
    report["branches"][0]["outputs"]["n"] = 4
    write(run, report)
    result = check(run, dest)
    assert result["status"] == "mismatch"
    assert "report.json SHA-256 differs from the provenance claim" in result["mismatches"]
    assert "table.csv differs from the table rederived from the run" in result["mismatches"]

    # A source that no longer supports the table is still a mismatch, with the reasons listed.
    report["branches"][0]["error"] = "boom"
    write(run, report)
    result = check(run, dest)
    assert result["status"] == "mismatch" and any("branch 0 failed" in i for i in result["issues"])

    # Formatting alone changes the digest but not the derived table.
    report["branches"][0]["error"] = None
    report["branches"][0]["outputs"]["n"] = 3
    (run / "report.json").write_text(json.dumps(report))
    result = check(run, dest)
    assert result["mismatches"] == ["report.json SHA-256 differs from the provenance claim",
                                    "provenance.source.sha256 differs from the rederived value"]


def test_check_detects_declaration_and_row_tampering(exported):
    run, dest = exported
    path = dest / "provenance.json"
    original = json.loads(path.read_text())

    swapped = copy.deepcopy(original)
    swapped["transformation"]["columns"][1]["source"] = {"output": ["k"]}
    path.write_text(json.dumps(swapped))
    result = check(run, dest)
    assert result["status"] == "mismatch"
    assert "recorded declaration differs from its recorded SHA-256" in result["mismatches"]
    assert "table.csv differs from the table rederived from the run" in result["mismatches"]

    remapped = copy.deepcopy(original)
    remapped["rows"][0]["branch"], remapped["rows"][1]["branch"] = 1, 0
    path.write_text(json.dumps(remapped))
    result = check(run, dest)
    assert result["status"] == "mismatch"
    assert result["mismatches"] == ["provenance.rows[0].branch differs from the rederived value",
                                    "provenance.rows[1].branch differs from the rederived value"]

    retimed = copy.deepcopy(original)
    retimed["rows"][0]["cells"][5]["measurement_id"] = "0" * 32
    retimed["extra"] = 1
    path.write_text(json.dumps(retimed))
    assert check(run, dest)["status"] == "incomplete"  # unknown top-level field
    del retimed["extra"]
    path.write_text(json.dumps(retimed))
    assert check(run, dest)["mismatches"] == [
        "provenance.rows[0].cells[5].measurement_id differs from the rederived value"]

    path.write_text(json.dumps(original))
    assert check(run, dest)["status"] == "verified"
    expected = {**TIMED, "k": {"output": "n"}}
    assert check(run, dest, columns=expected)["mismatches"] == [
        "recorded declaration differs from the expected columns"]


@pytest.mark.parametrize("change,expected", [
    (lambda d: (d / "table.csv").unlink(), "cannot read table.csv"),
    (lambda d: (d / "provenance.json").unlink(), "cannot read provenance.json"),
    (lambda d: (d / "provenance.json").write_text("{"), "provenance.json:"),
    (lambda d: (d / "provenance.json").write_text('{"format": "praxic-table-provenance", "version": 2}'),
     "unsupported version"),
    (lambda d: (d / "provenance.json").write_text(json.dumps(
        json.loads((d / "provenance.json").read_text()) | {"transformation": {
            "name": "praxic.tables.export_table", "version": 9}})), "unsupported transformation version"),
])
def test_check_reports_unreadable_evidence_as_incomplete(exported, change, expected):
    run, dest = exported
    change(dest)
    result = check(run, dest)
    assert result["status"] == "incomplete" and result["mismatches"] == []
    assert any(expected in i for i in result["issues"]), result["issues"]


def test_check_missing_run_and_destination(exported, tmp_path):
    run, dest = exported
    result = check(tmp_path / "absent", dest)
    assert result["status"] == "incomplete" and result["issues"][0].startswith("cannot read report")
    result = check(run, tmp_path / "absent")
    assert result["status"] == "incomplete" and len(result["issues"]) == 2
    assert not (tmp_path / "absent").exists()
    with pytest.raises(ValueError):
        check_table(run, dest, columns={})

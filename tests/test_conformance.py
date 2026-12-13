"""Publishing and running module conformance cases."""

import json
import shutil
from pathlib import Path

import pytest

from praxic import cli as app, run_suite, validate_suite

DECAY = Path(__file__).resolve().parents[1] / "examples/contributions/decay"


@pytest.fixture
def suite(tmp_path):
    shutil.copytree(DECAY, tmp_path / "decay")
    return tmp_path / "decay/checks/suite.json"


def cli(*args):
    return app.main(["conformance", *args])


def test_decay(suite, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert cli("validate", str(suite), "--json") == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["status"] == "valid"
    assert all("measured" not in case for case in validated["cases"])
    digest = validated["validation_sha256"]
    assert len(bytes.fromhex(digest)) == 32
    assert validated["module"]["path"] == "../modules/decay"
    assert cli("run", str(suite), "--expect-validation", digest, "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "passed"
    assert report["validation_sha256"] == digest
    assert report["module"] == validated["module"]
    assert report["module"]["name"] == "decay"
    assert len(report["module"]["files"][1]["sha256"]) == 64
    slow, fast = report["cases"]
    assert slow["measured"]["outputs"] == slow["expected"]["outputs"]
    assert slow["settings"]["steps"] == 4
    assert fast["measured"]["metrics"]["calls"] == 8


def instrument(suite):
    script = suite.parents[1] / "modules/decay/solve.py"
    marker = script.with_name("runs")
    script.write_text("from pathlib import Path\nwith Path(__file__).with_name('runs').open('a') as f:\n"
                      "    f.write('x')\n" + script.read_text())
    return marker


def test_passive_and_fresh(suite, monkeypatch, tmp_path):
    marker = instrument(suite)
    cache = tmp_path / "user-cache"
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(cache))
    data = json.loads(suite.read_text())
    data["cases"][1] = {**data["cases"][0], "name": "same request"}
    suite.write_text(json.dumps(data))
    assert validate_suite(suite)["status"] == "valid"
    assert not marker.exists()
    assert run_suite(suite)["status"] == "passed"
    assert marker.read_text() == "xx"
    assert not cache.exists()


def test_tampering_blocks_all_cases(suite, capsys):
    marker = instrument(suite)
    (suite.parents[1] / "rates.json").write_text('{"slow": 1, "fast": 2}')
    assert cli("run", str(suite), "--json") == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "invalid"
    assert "SHA-256" in report["cases"][0]["error"]
    assert len(report["cases"]) == 2
    assert not marker.exists()


@pytest.mark.parametrize("change", [
    {"name": "fast Heun"}, {"settings": {"steps": True}}, {"extra": 1},
    {"inputs": {"rates": {"path": "/tmp/rates"}}}, {"outputs": {"endpoint": "abc"}},
    {"outputs": {}, "metrics": {}}, {"metrics": {"unknown": {"value": 1}}},
    {"metrics": {"error": {"value": 1, "atol": -1}}},
    {"metrics": {"error": {"value": 1, "rtol": True}}},
    {"metrics": {"error": {"value": float("nan")}}},
])
def test_bad_case(suite, change):
    data = json.loads(suite.read_text())
    data["cases"][0].update(change)
    suite.write_text(json.dumps(data))
    assert validate_suite(suite)["status"] == "invalid"


@pytest.mark.parametrize("change", [
    {'praxic_conformance': True}, {"cases": []}, {"module": "C:/bad"}, {"version": 1},
])
def test_bad_suite(suite, change):
    suite.write_text(json.dumps({**json.loads(suite.read_text()), **change}))
    assert validate_suite(suite)["status"] == "invalid"


def test_duplicate_key(suite):
    suite.write_text('{"cases": [], "cases": []}')
    assert "duplicate" in validate_suite(suite)["error"]


def test_mismatch(suite, capsys):
    data = json.loads(suite.read_text())
    data["cases"][0].update(outputs={"endpoint": "0" * 64}, metrics={"calls": {"value": 3}})
    suite.write_text(json.dumps(data))
    assert cli("run", str(suite)) == 1
    output = capsys.readouterr().out
    for fragment in ("failed output endpoint", "failed metric calls", "expected", "measured", "fast Heun  passed"):
        assert fragment in output


def test_error_does_not_skip_later_case(suite, capsys):
    data = json.loads(suite.read_text())
    data["cases"][0]["settings"] = {"case": "missing"}
    suite.write_text(json.dumps(data))
    assert cli("run", str(suite), "--json") == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert [case["status"] for case in report["cases"]] == ["error", "passed"]


@pytest.mark.parametrize("value", ["float('nan')", "float('inf')", "True", "None", "'4'"])
def test_bad_measurement(suite, value):
    script = suite.parents[1] / "modules/decay/solve.py"
    script.write_text(script.read_text().replace('"calls": calls', f'"calls": {value}'))
    report = run_suite(suite)
    assert report["status"] in {"failed", "error"}
    assert all(case["status"] in {"failed", "error"} for case in report["cases"])
    json.dumps(report, allow_nan=False)


def test_fixture_changed_between_cases(suite):
    script = suite.parents[1] / "modules/decay/solve.py"
    script.write_text(script.read_text() + "\nPath(__file__).parents[2].joinpath('rates.json').write_text('{}')\n")
    report = run_suite(suite)
    assert report["status"] == "error"
    assert "SHA-256" in report["cases"][1]["error"]


@pytest.mark.parametrize(("tolerance", "status"), [
    ({"atol": 1}, "passed"), ({"rtol": 0.4}, "passed"), ({"rtol": 0.3}, "failed"),
])
def test_tolerance_uses_target(suite, tolerance, status):
    data = json.loads(suite.read_text())
    case = data["cases"][0]
    case["metrics"]["calls"] = {"value": 3, **tolerance}
    data["cases"] = [case]
    suite.write_text(json.dumps(data))
    assert run_suite(suite)["status"] == status


@pytest.mark.parametrize("file", ["modules/decay/solve.py", "checks/suite.json"])
def test_drift_during_last_case_cannot_pass(suite, file):
    script = suite.parents[1] / "modules/decay/solve.py"
    data = json.loads(suite.read_text())
    data["cases"] = data["cases"][:1]
    suite.write_text(json.dumps(data))
    script.write_text(script.read_text() + f"\nwith Path({str(suite.parents[1] / file)!r}).open('a') as f: f.write(' ')\n")
    result = run_suite(suite)
    assert result["status"] == "error"
    assert "changed" in result["cases"][0]["error"]


@pytest.mark.parametrize("file", [
    "checks/suite.json", "modules/decay/module.json", "modules/decay/solve.py",
    "modules/decay/helper.py", "rates.json",
])
def test_reviewed_files_changed(suite, file, capsys):
    marker = instrument(suite)
    root = suite.parents[1]
    helper = marker.with_name("helper.py")
    helper.write_text("# dependency\n")
    manifest = marker.with_name("module.json")
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "code": [helper.name]}))
    data = json.loads(suite.read_text())
    data["module"] += "/module.json"
    # Only the last case reads the unpinned fixture.
    (root / "slow.json").write_bytes((root / "rates.json").read_bytes())
    data["cases"][0]["inputs"]["rates"]["path"] = "../slow.json"
    suite.write_text(json.dumps(data))
    reviewed = validate_suite(suite)
    assert reviewed["module"]["path"] == data["module"]
    digest = reviewed["validation_sha256"]
    with (root / file).open("a") as out:
        out.write(" ")
    current = validate_suite(suite)
    assert current["validation_sha256"] != digest
    report = run_suite(suite, expected_validation=digest)
    assert report["status"] == "invalid"
    assert report["validation_sha256"] == current["validation_sha256"]
    assert report["cases"] == current["cases"]
    assert report["module"] == current["module"]
    assert "no cases executed" in report["error"]
    assert cli("run", str(suite), "--expect-validation", digest, "--json") == 1
    assert json.loads(capsys.readouterr().out) == report
    assert not marker.exists()


def test_contracted_fixture(suite, monkeypatch):
    from praxic import conformance

    marker = instrument(suite)
    manifest = marker.with_name("module.json")
    module = json.loads(manifest.read_text())
    module["inputs"]["rates"]["contract"] = {"unit": "1/s", "shape": [None]}
    manifest.write_text(json.dumps(module))
    assert validate_suite(suite)["status"] == "invalid"
    data = json.loads(suite.read_text())
    for case in data["cases"]:
        case["inputs"]["rates"].update(type="parameters/json/decay/map",
                                       contract={"unit": "1/s", "shape": [2]})
    suite.write_text(json.dumps(data))
    with monkeypatch.context() as patch:
        patch.setattr(conformance, "Cache", lambda *args: pytest.fail("validation opened a cache"))
        reviewed = validate_suite(suite)
    assert reviewed["status"] == "valid"
    assert not marker.exists()
    assert reviewed["cases"][0]["inputs"] == data["cases"][0]["inputs"]
    report = run_suite(suite, expected_validation=reviewed["validation_sha256"])
    assert report["status"] == "passed"
    assert marker.read_text() == "xx"


@pytest.mark.parametrize("fields", [
    {"type": "table/csv"}, {"type": "INVALID"}, {"contract": {"unit": "1/s"}},
    {"type": "parameters/json/decay", "contract": {"shape": [False]}},
    {"type": "parameters/json/decay", "contract": {"unit": "Hz"}},
])
def test_bad_fixture_declaration(suite, fields):
    marker = instrument(suite)
    manifest = marker.with_name("module.json")
    module = json.loads(manifest.read_text())
    module["inputs"]["rates"]["contract"] = {"unit": "1/s"}
    manifest.write_text(json.dumps(module))
    data = json.loads(suite.read_text())
    data["cases"] = data["cases"][:1]
    data["cases"][0]["inputs"]["rates"].update(fields)
    suite.write_text(json.dumps(data))
    report = run_suite(suite)
    assert report["status"] == "invalid"
    assert "validation_sha256" not in report
    assert not marker.exists()


def test_machine_cpu_limit(suite, monkeypatch, tmp_path):
    from praxic import new_config

    marker = instrument(suite)
    manifest = marker.with_name("module.json")
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "resources": {"cpus": 2}}))
    machine = tmp_path / "machine.json"
    machine.write_text(json.dumps({**new_config("machine"), "machine": {"max_cores": 1}}))
    monkeypatch.delenv("PRAXIC_NO_CONFIG", raising=False)
    monkeypatch.setenv("PRAXIC_MACHINE_CONFIG", str(machine))
    digest = validate_suite(suite)["validation_sha256"]
    report = run_suite(suite, expected_validation=digest)
    assert report["status"] == "error"
    assert all("limit of 1" in case["error"] for case in report["cases"])
    assert not marker.exists()

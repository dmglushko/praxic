"""Researcher modules: manifest validation, cached execution and invalidation, port types,
composition with run_experiment, the CLI, and pack/install integrity."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from praxic import Cache, compare, module_cli, run_experiment
from praxic.modules import (
    ModuleError,
    Setting,
    check_connection,
    compatible,
    init_module,
    inspect_module,
    install_module,
    load_module,
    pack_module,
    run_module,
    validate_module,
)

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "examples" / "modules"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "env-cache"))
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def cache(tmp_path: Path) -> Cache:
    return Cache(tmp_path / "cache")


@pytest.fixture
def starter(tmp_path: Path):
    return init_module(tmp_path / "starter")


def run_starter(module, cache, **settings):
    return run_module(module, {"values": module.root / "example.csv"}, settings, cache=cache)


def manifest(root: Path) -> dict:
    return json.loads((root / "module.json").read_text())


def write_manifest(root: Path, data: dict) -> None:
    (root / "module.json").write_text(json.dumps(data, indent=2))


def edit_manifest(root: Path, **changes) -> None:
    data = manifest(root)
    data.update(changes)
    write_manifest(root, data)


def problems_of(path) -> str:
    with pytest.raises(ModuleError) as info:
        load_module(path)
    return "\n".join(info.value.problems)


# ---------------------------------------------------------------------------- starter and caching


def test_starter_template_is_valid_and_runs(starter, cache):
    assert validate_module(starter.root) == []
    assert starter.name == "starter" and starter.category == "transform"
    assert list(starter.inputs) == ["values"] and list(starter.outputs) == ["scaled"]
    assert starter.settings["factor"].default == 2.0
    assert starter.settings["rounding"].choices == ("none", "integer")
    assert starter.resources == {"cpus": 1, "mem": "1G", "time": "00:05:00"}
    assert "praxic" not in (starter.root / "main.py").read_text().replace("Praxic", "")

    out = run_starter(starter, cache, factor=3)
    assert out["scaled"].path.read_text().splitlines() == ["value", "4.5", "6.0", "12.75", "-9.0"]
    assert out["scaled"].cached is False
    assert starter.metrics_of(out)["total"]["value"] == pytest.approx(14.25)
    assert starter.metrics_of(out)["total"]["direction"] == "maximize"
    assert not (starter.root / "__pycache__").exists()

    again = run_starter(starter, cache, factor=3.0)  # 3 and 3.0 are the same float setting
    assert again["scaled"].cached is True
    assert again["scaled"].content_id == out["scaled"].content_id

    rounded = run_starter(starter, cache, factor=3, rounding="integer")
    assert rounded["scaled"].cached is False
    assert rounded["scaled"].path.read_text().splitlines()[1] == "4.0"


def test_code_version_and_metadata_changes(starter, cache):
    first = run_starter(starter, cache)
    assert run_starter(load_module(starter.root), cache)["scaled"].cached

    # Metadata only: same cache entry.
    edit_manifest(starter.root, description="Another description", category="other")
    assert run_starter(load_module(starter.root), cache)["scaled"].cached

    # A declared code file changed: runs again.
    helper = starter.root / "csvio.py"
    helper.write_text(helper.read_text() + "\n# tweak\n")
    second = run_starter(load_module(starter.root), cache)
    assert second["scaled"].cached is False
    assert second["scaled"].content_id == first["scaled"].content_id  # same bytes, new request
    assert run_starter(load_module(starter.root), cache)["scaled"].cached

    # The entry script changed: runs again.
    main = starter.root / "main.py"
    main.write_text(main.read_text() + "\n# tweak\n")
    assert run_starter(load_module(starter.root), cache)["scaled"].cached is False

    # The version changed: runs again.
    edit_manifest(starter.root, version="0.2.0")
    assert run_starter(load_module(starter.root), cache)["scaled"].cached is False

    # An undeclared file is not part of the module.
    (starter.root / "notes.txt").write_text("scratch")
    assert run_starter(load_module(starter.root), cache)["scaled"].cached


def test_require_cached_and_refresh(starter, cache):
    from praxic import CacheMissError

    with pytest.raises(CacheMissError):
        run_module(starter, {"values": starter.root / "example.csv"}, cache=cache, require_cached=True)
    run_starter(starter, cache)
    out = run_module(starter, {"values": starter.root / "example.csv"}, cache=cache, mode="refresh")
    assert out["scaled"].cached is False


def test_executable_runtime(tmp_path, cache):
    root = tmp_path / "exe"
    root.mkdir()
    tool = root / "tool"
    tool.write_text(f"#!{sys.executable}\nimport sys\nargs = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n"
                    "open(args['--out'], 'w').write(open(args['--src']).read().upper() * int(args['--times']))\n")
    tool.chmod(0o755)
    write_manifest(root, {
        "praxic_module": 1, "name": "shout", "version": "1", "runtime": "executable", "entry": "tool",
        "inputs": {"src": "text/plain"}, "outputs": {"out": {"type": "text/plain", "ext": ".txt"}},
        "settings": {"times": {"type": "int", "default": 2, "min": 1}},
    })
    (tmp_path / "in.txt").write_text("ab")
    module = load_module(root)
    out = run_module(module, {"src": tmp_path / "in.txt"}, cache=cache)
    assert out["out"].path.read_text() == "ABAB"
    assert run_module(module, {"src": tmp_path / "in.txt"}, cache=cache)["out"].cached

    tool.chmod(0o644)
    assert "is not executable" in problems_of(root)


# ---------------------------------------------------------------------------- settings and inputs


def test_settings_are_typed_bounded_and_defaulted(starter):
    assert starter.resolve_settings() == {"factor": 2.0, "rounding": "none"}
    assert starter.resolve_settings({"factor": 5}) == {"factor": 5.0, "rounding": "none"}
    with pytest.raises(ModuleError) as info:
        starter.resolve_settings({"factor": 5000, "rounding": "up", "fator": 1})
    text = str(info.value)
    assert "between -1000 and 1000" in text
    assert 'one of "none", "integer"' in text
    assert "unknown setting 'fator'; did you mean 'factor'?" in text
    with pytest.raises(ModuleError, match="finite number"):
        starter.resolve_settings({"factor": True})

    count = Setting("count", "int", required=True, min=1, max=9)
    assert count.parse("4") == 4
    assert count.check(4.0) == 4
    with pytest.raises(ModuleError, match="must be an integer"):
        count.check(2.5)
    with pytest.raises(ModuleError, match="between 1 and 9"):
        count.parse("10")
    with pytest.raises(ModuleError, match="needs a value"):
        count.check(None)
    flag = Setting("fast", "bool", default=False)
    assert flag.parse("yes") is True and flag.parse("0") is False
    with pytest.raises(ModuleError, match="true or false"):
        flag.check("true")


def test_required_setting_and_input_checks(tmp_path):
    root = tmp_path / "m"
    root.mkdir()
    (root / "main.py").write_text("pass\n")
    write_manifest(root, {
        "praxic_module": 1, "name": "m", "version": "1", "entry": "main.py",
        "inputs": {"a": "table/csv", "many": {"type": "file", "multiple": True},
                   "maybe": {"type": "file", "optional": True}},
        "outputs": {"out": {"type": "file", "ext": ".bin"}},
        "settings": {"seed": {"type": "int"}},
    })
    module = load_module(root)
    assert module.settings["seed"].required
    with pytest.raises(ModuleError, match="setting 'seed' is required"):
        module.resolve_settings({})
    real = tmp_path / "real.csv"
    real.write_text("x\n")
    module.check_inputs({"a": real, "many": [real, real]})
    with pytest.raises(ModuleError) as info:
        module.check_inputs({"a": [real, real], "many": [], "b": real})
    text = str(info.value)
    assert "input 'a' takes one file, got a list of 2" in text
    assert "input 'many' (file) is required" in text
    assert "unknown input 'b'" in text
    with pytest.raises(ModuleError, match="does not exist"):
        module.check_inputs({"a": tmp_path / "missing.csv", "many": [real]})


# ---------------------------------------------------------------------------- types and composition


def test_port_compatibility_uses_types_not_categories():
    assert compatible("table/csv", "table/csv")
    assert compatible("table/csv/series", "table/csv")
    assert compatible("table/csv", "file")
    assert not compatible("table", "table/csv")
    assert not compatible("table/csvx", "table/csv")
    assert not compatible("report/json", "table/csv")

    smooth, score = load_module(EXAMPLES / "smooth"), load_module(EXAMPLES / "score")
    assert smooth.category != score.category
    check_connection(smooth, "smoothed", score, "estimate")
    with pytest.raises(ModuleError, match="has type report/json, but input .signal. of smooth expects table/csv/series"):
        check_connection(score, "errors", smooth, "signal")
    with pytest.raises(ModuleError, match="did you mean 'smoothed'"):
        check_connection(smooth, "smooth", score, "estimate")


def test_compose_in_experiment_with_cache_hits(cache):
    smooth, score = load_module(EXAMPLES / "smooth"), load_module(EXAMPLES / "score")
    noisy, clean = EXAMPLES / "data" / "signal.csv", EXAMPLES / "data" / "clean.csv"

    def pipeline(run):
        window = compare("window", [1, 9])
        smoothed = smooth.run(run, inputs={"signal": run.raw_file(noisy)}, settings={"window": window})
        errors = score.run(run, inputs={"estimate": smoothed["smoothed"], "reference": clean})
        return {"rmse": errors["errors"].info["rmse"], "max_error": errors["errors"].info["max_error"]}

    first = run_experiment(pipeline, cache=cache)
    assert [b.error for b in first.branches] == [None, None]
    assert first.cache_misses == 4 and first.cache_hits == 0
    rmse = {b.choices["window"]: b.outputs["rmse"] for b in first.branches}
    assert rmse[9] < rmse[1]
    second = run_experiment(pipeline, cache=cache)
    assert second.cache_hits == 4 and second.cache_misses == 0
    parallel = run_experiment(pipeline, cache=cache, cores=2, lazy=True)
    assert parallel.cache_hits == 4 and [b.outputs["rmse"] for b in parallel.branches] == list(rmse.values())
    planned = run_experiment(pipeline, cache=Cache(cache.root.parent / "cold"), dry_run=True)
    assert len(planned.branches) == 2

    # The same request through run.run_stage directly is the same cache entry.
    def direct(run):
        stage = smooth.stage()
        out = run.run_stage(stage, inputs={"signal": noisy}, settings=smooth.resolve_settings({"window": 9}))
        return {"cached": out.cached if not isinstance(out, dict) else out["smoothed"].cached}

    assert run_experiment(direct, cache=cache).branches[0].outputs["cached"] is True


def test_module_run_rejects_artifact_of_wrong_type(cache):
    smooth, score = load_module(EXAMPLES / "smooth"), load_module(EXAMPLES / "score")
    noisy, clean = EXAMPLES / "data" / "signal.csv", EXAMPLES / "data" / "clean.csv"

    def pipeline(run):
        errors = score.run(run, inputs={"estimate": smooth.run(run, inputs={"signal": noisy})["smoothed"],
                                        "reference": clean})
        smooth.run(run, inputs={"signal": errors["errors"]})

    report = run_experiment(pipeline, cache=cache, continue_on_error=True)
    assert "input 'signal' expects table/csv/series, got output 'errors' of score (report/json)" in report.branches[0].error


def test_example_pipeline_script(tmp_path):
    env = {**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache"), "PYTHONPATH": str(REPO / "src")}
    command = [sys.executable, str(EXAMPLES / "pipeline.py")]
    first = subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout
    second = subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout
    # window=1 gives the same smoothed file for mean and median, so its score is a hit at once.
    assert "cache hits: 1, stages run: 11" in first
    assert "cache hits: 12, stages run: 0" in second
    assert first.splitlines()[:6] == second.splitlines()[:6]
    assert not list(EXAMPLES.rglob("__pycache__"))


# ---------------------------------------------------------------------------- inspection without execution


def test_inspect_and_validate_never_execute_code(tmp_path):
    root = tmp_path / "m"
    root.mkdir()
    marker = tmp_path / "executed"
    (root / "main.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n")
    write_manifest(root, {"praxic_module": 1, "name": "m", "version": "1", "entry": "main.py",
                          "outputs": {"out": {"type": "file", "ext": ".txt"}},
                          "metrics": {"score": {"label": "Score", "unit": "s", "direction": "minimize"}}})
    info = inspect_module(root)
    assert validate_module(root) == []
    assert info["metrics"] == [{"name": "score", "label": "Score", "unit": "s", "direction": "minimize", "description": ""}]
    assert [f["path"] for f in info["files"]] == ["module.json", "main.py"]
    archive = pack_module(root, tmp_path / "m.zip")["archive"]
    assert inspect_module(archive)["archive_sha256"]
    assert "is a module pack; install it" in problems_of(archive)
    assert validate_module(archive) == []
    assert not marker.exists()

    (root / "main.py").write_text("def broken(:\n")
    assert "main.py line 1: Python syntax error" in problems_of(root)


# ---------------------------------------------------------------------------- malformed manifests


@pytest.mark.parametrize("change, expected", [
    ({"praxic_module": 2}, "format 2 is not supported"),
    ({"praxic_module": None}, 'missing "praxic_module"'),
    ({"nmae": "x"}, "unknown manifest key 'nmae'; did you mean 'name'?"),
    ({"name": "Bad Name"}, "name 'Bad Name' must be"),
    ({"version": ""}, "version must be non-empty text"),
    ({"runtime": "java"}, "runtime must be one of python, executable"),
    ({"entry": "../main.py"}, "must not contain empty, '.' or '..' parts"),
    ({"entry": "/abs/main.py"}, "must be a relative path"),
    ({"entry": "main.sh"}, "must be a .py file"),
    ({"code": ["main.py"]}, "declared twice"),
    ({"code": ["lib\\x.py"]}, "must be a relative path with '/' separators"),
    ({"code": ["missing.py"]}, "'missing.py' does not exist"),
    ({"outputs": {}}, "declare at least one output"),
    ({"outputs": {"out": {"type": "file"}}}, "needs an \"ext\""),
    ({"outputs": {"out": {"type": "File", "ext": ".x"}}}, "needs a \"type\""),
    ({"outputs": {"info": {"type": "file", "ext": ".x"}}}, "'info' is reserved"),
    ({"inputs": {"out": "file"}}, "already used by input 'out'"),
    ({"inputs": {"a": {"type": "file", "optinal": True}}}, "did you mean 'optional'?"),
    ({"settings": {"n": {"type": "int", "default": 0, "min": 1}}}, "default: setting 'n' must be at least 1"),
    ({"settings": {"n": {"type": "int", "min": 5, "max": 1}}}, "min 5 is greater than max 1"),
    ({"settings": {"n": {"type": "list"}}}, "type must be one of int, float, bool, str"),
    ({"settings": {"n": {"type": "str", "choices": ["a", "a"]}}}, "duplicates"),
    ({"settings": {"n": {"type": "str", "min": 1}}}, "only applies to int or float"),
    ({"metrics": {"m": {"direction": "up"}}}, "direction must be minimize, maximize or omitted"),
    ({"resources": {"cpus": 0}}, "cpus must be a positive integer"),
    ({"resources": {"gpu": 1}}, "unknown resource 'gpu'"),
])
def test_malformed_manifests(tmp_path, change, expected):
    root = tmp_path / "m"
    root.mkdir()
    (root / "main.py").write_text("pass\n")
    data = {"praxic_module": 1, "name": "m", "version": "1", "entry": "main.py",
            "outputs": {"out": {"type": "file", "ext": ".txt"}}}
    data.update(change)
    write_manifest(root, {k: v for k, v in data.items() if v is not None})
    assert expected in problems_of(root)


def test_unreadable_manifests(tmp_path):
    assert "does not exist" in problems_of(tmp_path / "nowhere")
    assert "no module.json" in problems_of(tmp_path)
    (tmp_path / "module.json").write_text('{"name": "a", "name": "b"}')
    assert "duplicate key 'name'" in problems_of(tmp_path)
    (tmp_path / "module.json").write_text('{"praxic_module": NaN}')
    assert "not valid JSON" in problems_of(tmp_path)
    (tmp_path / "module.json").write_text("[]")
    assert "must hold a JSON object" in problems_of(tmp_path)
    data = {"praxic_module": 1, "name": "m", "version": "1", "entry": "main.py", "x-gui": {"color": "blue"},
            "outputs": {"out": {"type": "file", "ext": ".txt"}}}
    write_manifest(tmp_path, data)
    (tmp_path / "main.py").write_text("pass\n")
    assert load_module(tmp_path / "module.json").name == "m"  # "x-" keys are free for tools


def test_symlinked_files_are_refused(tmp_path, starter):
    os.replace(starter.root / "csvio.py", tmp_path / "csvio.py")
    os.symlink(tmp_path / "csvio.py", starter.root / "csvio.py")
    assert "symbolic link" in problems_of(starter.root)
    with pytest.raises(ModuleError, match="symbolic link"):
        pack_module(starter.root, tmp_path / "x.zip")
    assert not (tmp_path / "x.zip").exists()


def test_init_refuses_non_empty_folder(tmp_path):
    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "f").write_text("x")
    with pytest.raises(ModuleError, match="not an empty folder"):
        init_module(tmp_path / "taken")
    assert init_module(tmp_path / "Fresh Module").name == "fresh-module"


# ---------------------------------------------------------------------------- pack and install


def test_pack_install_round_trip_shares_cache(tmp_path, starter, cache):
    (starter.root / "notes.txt").write_text("not declared")
    first = pack_module(starter.root, tmp_path / "a.zip")
    second = pack_module(starter.root, tmp_path / "b.zip")
    assert first["sha256"] == second["sha256"]  # reproducible
    with zipfile.ZipFile(first["archive"]) as zf:
        assert sorted(zf.namelist()) == ["csvio.py", "main.py", "module.json", "praxic-pack.json"]

    with pytest.raises(ModuleError, match="already exists"):
        pack_module(starter.root, tmp_path / "a.zip")

    elsewhere = tmp_path / "other" / "place"
    elsewhere.parent.mkdir()
    installed = install_module(first["archive"], elsewhere, sha256=first["sha256"])
    assert installed.root == elsewhere.resolve() and installed.name == "starter"
    for rel in starter.files:
        assert (elsewhere / rel).read_bytes() == (starter.root / rel).read_bytes()
    assert not (elsewhere / "example.csv").exists()
    assert installed.manifest_sha256 == starter.manifest_sha256
    assert [p.name for p in elsewhere.parent.iterdir()] == ["place"]  # no staging left behind

    run_starter(starter, cache)
    out = run_module(installed, {"values": starter.root / "example.csv"}, cache=cache)
    assert out["scaled"].cached is True  # same content in another folder: same cache entry

    with pytest.raises(ModuleError, match="already exists; installing never overwrites"):
        install_module(first["archive"], elsewhere)
    with pytest.raises(ModuleError, match="expected 00"):
        install_module(first["archive"], tmp_path / "new", sha256="00" * 32)
    assert not (tmp_path / "new").exists()


def test_pack_keeps_executable_bit(tmp_path):
    root = tmp_path / "exe"
    root.mkdir()
    (root / "run.sh").write_text("#!/bin/sh\ncp \"$2\" \"$4\"\n")
    (root / "run.sh").chmod(0o755)
    write_manifest(root, {"praxic_module": 1, "name": "copy", "version": "1", "runtime": "executable",
                          "entry": "run.sh", "inputs": {"src": "file"}, "outputs": {"dst": {"type": "file", "ext": ".txt"}}})
    archive = pack_module(root, tmp_path / "copy.zip")["archive"]
    installed = install_module(archive, tmp_path / "installed")
    assert os.stat(installed.root / "run.sh").st_mode & stat.S_IXUSR


def forge(path: Path, entries: list[tuple[str, bytes]], *, index: dict | None = None, link: str | None = None) -> Path:
    """Write a zip by hand: `entries` plus an index listing them (or `index`)."""
    import hashlib

    if index is None:
        index = {"praxic_module_pack": 1, "name": "m", "version": "1", "files": [
            {"path": n, "sha256": hashlib.sha256(d).hexdigest(), "size": len(d), "executable": False}
            for n, d in entries]}
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("praxic-pack.json", json.dumps(index))
        for name, data in entries:
            zf.writestr(name, data)
        if link is not None:
            info = zipfile.ZipInfo(link)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
    return path


GOOD_MANIFEST = json.dumps({"praxic_module": 1, "name": "m", "version": "1", "entry": "main.py",
                            "outputs": {"out": {"type": "file", "ext": ".txt"}}}).encode()
GOOD = [("module.json", GOOD_MANIFEST), ("main.py", b"pass\n")]


def test_forged_good_pack_installs(tmp_path):
    archive = forge(tmp_path / "ok.zip", GOOD)
    assert install_module(archive, tmp_path / "ok").name == "m"


@pytest.mark.filterwarnings("ignore:Duplicate name")
@pytest.mark.parametrize("make, expected", [
    (lambda p: forge(p, [*GOOD, ("../evil.py", b"x")]), "must not contain empty, '.' or '..' parts"),
    (lambda p: forge(p, [*GOOD, ("/abs.py", b"x")]), "must be a relative path"),
    (lambda p: forge(p, GOOD, link="link.py"), "is a symbolic link"),
    (lambda p: forge(p, [*GOOD, ("main.py", b"other\n")]), "appears more than once"),
    (lambda p: forge(p, [*GOOD, ("MAIN.py", b"x")]), "appears more than once"),
    (lambda p: forge(p, [*GOOD, ("extra.py", b"x")]), "extra: ['extra.py']"),
    (lambda p: forge(p, [("module.json", GOOD_MANIFEST)]), "'main.py' does not exist"),
    (lambda p: forge(p, GOOD, index={"praxic_module_pack": 1, "files": [
        {"path": "module.json", "sha256": "0" * 64, "size": len(GOOD_MANIFEST)},
        {"path": "main.py", "sha256": "0" * 64, "size": 5}]}), "does not match its size or SHA-256"),
    (lambda p: forge(p, GOOD, index={"praxic_module_pack": 1, "files": [{"path": "module.json"}]}), "malformed file record"),
    (lambda p: forge(p, GOOD, index={"praxic_module_pack": 9, "files": []}), "is not a format 1 pack index"),
    (lambda p: (zipfile.ZipFile(p, "w").close(), p)[1], "no praxic-pack.json"),
    (lambda p: (p.write_bytes(b"not a zip"), p)[1], "not a zip archive"),
])
def test_bad_packs_are_refused(tmp_path, make, expected):
    archive = make(tmp_path / "bad.zip")
    with pytest.raises(ModuleError) as info:
        install_module(archive, tmp_path / "dest")
    assert expected in str(info.value)
    assert not (tmp_path / "dest").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["bad.zip"]  # nothing left behind
    assert not (tmp_path.parent / "evil.py").exists()


def test_tampered_pack_is_refused(tmp_path, starter):
    archive = Path(pack_module(starter.root, tmp_path / "s.zip")["archive"])
    with zipfile.ZipFile(archive) as src:
        members = {n: src.read(n) for n in src.namelist()}
    members["main.py"] += b"\nimport os\n"
    tampered = tmp_path / "t.zip"
    with zipfile.ZipFile(tampered, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    assert any("does not match its size or SHA-256" in p for p in validate_module(tampered))


def test_pack_size_limit(tmp_path):
    archive = forge(tmp_path / "big.zip", [*GOOD, ("big.bin", b"0" * 4096)])
    with pytest.raises(ModuleError, match="byte limit"):
        install_module(archive, tmp_path / "dest", max_bytes=1024)


# ---------------------------------------------------------------------------- command line


def cli(*argv: str, capsys) -> tuple[int, str, str]:
    import argparse

    parser = argparse.ArgumentParser(prog="praxic")
    module_cli.register(parser.add_subparsers(dest="command", required=True))
    code = module_cli.dispatch(parser.parse_args(list(argv)))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_cli_end_to_end(tmp_path, capsys):
    root = tmp_path / "mod"
    code, out, _ = cli("module", "init", str(root), "--json", capsys=capsys)
    assert code == 0 and json.loads(out)["module"]["name"] == "mod"

    code, out, _ = cli("module", "validate", str(root), capsys=capsys)
    assert code == 0 and out.startswith("VALID")
    code, out, _ = cli("module", "inspect", str(root), capsys=capsys)
    assert "input  values: table/csv" in out and "factor: float (default 2.0, range [-1000, 1000])" in out

    run = ["module", "run", str(root), "--input", f"values={root / 'example.csv'}", "--set", "factor=0.5",
           "--cache-dir", str(tmp_path / "cache")]
    code, out, _ = cli(*run, "--json", capsys=capsys)
    result = json.loads(out)
    assert code == 0 and result["metrics"] == {"total": pytest.approx(2.375)}
    assert result["outputs"]["scaled"]["cached"] is False
    code, out, _ = cli(*run, "--copy-to", str(tmp_path / "copies"), capsys=capsys)
    assert code == 0 and out.startswith("HIT")
    assert (tmp_path / "copies" / "scaled.csv").read_text().splitlines()[1] == "0.75"
    code, _, err = cli(*run, "--copy-to", str(tmp_path / "copies"), capsys=capsys)
    assert code == 2 and "would overwrite" in err

    code, _, err = cli("module", "run", str(root), "--input", "valus=x", "--set", "factor=big", capsys=capsys)
    assert code == 2
    assert "unknown input 'valus'; did you mean 'values'?" in err and "must be a number" in err

    code, out, _ = cli("module", "pack", str(root), "-o", str(tmp_path / "mod.zip"), "--json", capsys=capsys)
    packed = json.loads(out)
    assert code == 0 and len(packed["files"]) == 3
    code, out, _ = cli("module", "install", packed["archive"], str(tmp_path / "copy"), "--sha256",
                       packed["sha256"], capsys=capsys)
    assert code == 0 and "Installed mod 0.1.0" in out
    code, out, _ = cli("module", "install", packed["archive"], str(tmp_path / "copy"), "--json", capsys=capsys)
    assert code == 2 and json.loads(out)["status"] == "error"

    edit_manifest(root, outputs={})
    code, out, _ = cli("module", "validate", str(root), "--json", capsys=capsys)
    assert code == 1 and json.loads(out)["status"] == "invalid"


def test_synced_archive_cannot_change_pinned_install(starter, tmp_path, monkeypatch):
    from praxic import modules

    archive = tmp_path / "checked.zip"
    pin = pack_module(starter.root, archive)["sha256"]
    first = (starter.root / starter.entry).read_bytes()
    snapshot = modules._snapshot_pack

    def sync(path, *args, **kwargs):
        receipt = snapshot(path, *args, **kwargs)
        path.write_bytes(b"replaced after hashing")
        return receipt

    monkeypatch.setattr(modules, "_snapshot_pack", sync)
    module = install_module(archive, tmp_path / "copy", sha256=pin)
    assert (module.root / module.entry).read_bytes() == first

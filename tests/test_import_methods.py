"""Imports are static until an ordinary v1 stage is explicitly run."""

import json
import threading
from types import SimpleNamespace

import pytest

from praxic import Cache, CacheMissError
from praxic.modules import install_module, load_module, pack_module, run_module
from praxic.web_imports import request


@pytest.fixture
def project(tmp_path):
    (tmp_path / "system.json").write_text('{"x":4}')
    return SimpleNamespace(root=tmp_path, lock=threading.Lock())


def suggest(project, **body):
    return request(project, "imports-suggest", body)["draft"]


def preview(project, draft):
    return request(project, "imports-preview", {"draft": draft})


def create(project, draft, token=None):
    if token is None:
        token = preview(project, draft)["token"]
    return request(project, "imports-create", dict(draft=draft, token=token))


def test_executable_cache_and_checker(project):
    root, cache = project.root, Cache(project.root / "cache")
    exe = root / "solver"
    exe.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
assert sys.argv[1::2] == ["--system", "--solution", "--tol"]
src = Path(sys.argv[2])
x = json.loads(src.read_bytes())["x"]
src.write_bytes(b"edited")
Path(sys.argv[4]).write_text(json.dumps([x + float(sys.argv[6])]))
""")
    exe.chmod(0o755)
    draft = suggest(project, kind="cli", command="./solver --system system.json --solution answer.json --tol 1e-6")
    draft.update(name="native", operation="solve")
    review = preview(project, draft)
    assert review["manifest"]["x-operation"] == "solve"
    assert review["manifest"]["settings"] == {"tol": {"default": 1e-6, "type": "float"}}
    assert not (root / "modules").exists()
    receipt = create(project, draft, review["token"])
    assert receipt == dict(path="modules/solver", name="native", inputs={"system": "system.json"})
    folder = root / receipt["path"]
    assert "snapshot/solver" in load_module(folder).code
    assert (folder / "snapshot/solver").read_bytes() == exe.read_bytes()
    assert not (folder / "snapshot/solver").stat().st_mode & 0o222
    exe.write_text("changed after import")
    system = root / "system.json"

    def solve(**kwargs):
        return run_module(folder, {"system": system}, cache=cache, **kwargs)["solution"]

    answer = solve()
    assert not answer.cached and json.loads(answer.path.read_bytes()) == [4.000001]
    assert system.read_text() == '{"x":4}' and not (root / "answer.json").exists()
    assert solve(require_cached=True).cached
    assert not solve(settings={"tol": 0.1}).cached
    system.write_text('{"x":5}')
    with pytest.raises(CacheMissError):
        solve(require_cached=True)
    system.write_text('{"x":4}')
    (root / "check.py").write_text("def check(system, solution): return abs(solution[0] - system['x'])")
    check = suggest(project, kind="python", source="check.py")
    check["result"].update(mode="metric", name="error")
    saved = create(project, check)
    assert saved["inputs"] == {"system": "system.json"}
    score = run_module(root / saved["path"], {"system": system, "solution": answer}, cache=cache)["error"]
    assert score.info["error"] == pytest.approx(1e-6)
    assert json.loads(score.path.read_bytes()) == score.info["error"]


def test_python_example_helper_pack_and_static_inspection(project):
    root, cache = project.root, Cache(project.root / "cache")
    marker = root / "ran"
    (root / "helper.py").write_text("def scale(x): return x * 2")
    source = root / "methods.py"
    source.write_text(f"""from pathlib import Path
from helper import scale
Path({str(marker)!r}).touch()
def solve(system, /, tol=1e-6, *, name='A'):
    return [scale(system["x"]) + tol, name]
def check(system, solution): pass
""")
    suggestion = request(project, "imports-suggest", dict(
        kind="python", source="methods.py", code=["helper.py"], example="solve('system.json', tol=0.25)"))
    assert suggestion["functions"] == ["solve", "check"]
    assert "system, /" in suggestion["signature"]
    draft = suggestion["draft"]
    draft["metrics"] = [dict(name="first", source="return", key="/0")]
    receipt = create(project, draft)
    module = load_module(root / receipt["path"])
    pack = pack_module(module.root, root / "module.zip")
    installed = install_module(pack["archive"], root / "other", sha256=pack["sha256"])
    assert not marker.exists()
    source.unlink()
    (root / "helper.py").unlink()
    inputs = {"system": root / "system.json"}
    result = run_module(installed, inputs, cache=cache)["result"]
    assert marker.exists() and result.info["first"] == 8.25
    assert json.loads(result.path.read_bytes()) == [8.25, "A"]
    assert run_module(module, inputs, cache=cache, require_cached=True)["result"].cached
    (installed.root / "snapshot/helper.py").write_text("def scale(x): return x * 3")
    with pytest.raises(CacheMissError):
        run_module(installed, inputs, cache=cache, require_cached=True)


def test_sequential_programs_env_fixed_position_stdout_and_file_metrics(project):
    root = project.root
    (root / "one.py").write_text("""import json, os, sys
from pathlib import Path
assert sys.argv[1:] == ["--value=7", "two words", "$HOME", "temp.json"]
Path(sys.argv[-1]).write_text(json.dumps({"val":int(os.environ["N"])}))
print("first stdout")
""")
    (root / "two.py").write_text("""import json, sys
print(json.load(open(sys.argv[1]))["val"] + 1)
""")
    draft = suggest(project, kind="cli", env={"N": "5"}, command=(
        "python one.py --value=6 'two words' '$HOME' temp.json\npython3 two.py temp.json"))
    draft["result"]["mode"] = "stdout"
    draft["metrics"] = [dict(name="final", source="stdout", key=""),
                        dict(name="middle", source="temp", key="/val")]
    module = root / create(project, draft)["path"]
    result = run_module(module, {}, {"value": 7}, cache=Cache(root / "cache"))
    assert result["result"].path.read_bytes() == b"6\n"
    assert result["temp"].info == {"middle": 5, "final": 6}
    assert not (root / "temp.json").exists()


@pytest.mark.parametrize("ext,template,parse", [
    ("json", '{"a":{"b":2}}', 'json.loads(data)'),
    ("yaml", "a:\n  b: 2\n", '__import__("yaml").safe_load(data)'),
    ("toml", "[a]\nb = 2\n", '__import__("tomllib").loads(data)'),
    ("ini", "[a]\nb = 2\n", "dict(parser)"),
])
def test_config_and_path_argument(project, ext, template, parse):
    if ext in ("yaml", "toml"):
        pytest.importorskip("yaml" if ext == "yaml" else "tomli_w")
    root = project.root
    path = root / f"config.{ext}"
    path.write_text(template)
    (root / "read.py").write_text(f"""import json, configparser
def read(system_path, config):
    data = open(config).read()
    parser = configparser.ConfigParser()
    if config.endswith(".ini"):
        parser.read_string(data)
    obj = {parse}
    return json.load(open(system_path))["x"] * int(obj["a"]["b"])
""")
    draft = suggest(project, kind="python", source="read.py", config=path.name,
                    example=f"read('system.json', '{path.name}')")
    draft["rows"][-1].update(type="int", value=2)
    assert draft["rows"][-1]["key"] == "/a/b"
    module = root / create(project, draft)["path"]
    assert f"snapshot/{path.name}" in load_module(module).code
    out = run_module(module, {"system_path": root / "system.json"}, {"a_b": 3}, cache=Cache(root / "cache"))
    assert json.loads(out["result"].path.read_bytes()) == 12
    assert path.read_text() == template


def test_stale_review_and_exclusive_publication(project):
    root = project.root
    (root / "solve.py").write_text("def solve(system): return system")
    (root / "config.json").write_text('{"a":1}')
    (root / "helper.py").write_text("x = 1")
    draft = suggest(project, kind="python", source="solve.py", config="config.json", code=["helper.py"])
    token = preview(project, draft)["token"]
    for path in ["solve.py", "helper.py", "config.json", "system.json"]:
        file = root / path
        original = file.read_bytes()
        file.write_bytes(original + b"\n")
        with pytest.raises(ValueError, match="changed"):
            create(project, draft, token)
        file.write_bytes(original)
    for invalid in ("", "invented"):
        with pytest.raises(ValueError, match="preview"):
            create(project, draft, invalid)
    with pytest.raises(ValueError, match="changed"):
        create(project, dict(draft, operation="other"), token)
    with project.lock, pytest.raises(ValueError, match="progress"):
        create(project, draft, token)
    assert not (root / "modules").exists()
    dest = root / draft["path"]
    dest.mkdir(parents=True)
    with pytest.raises(ValueError, match="already exists"):
        create(project, draft, token)
    assert not list(dest.iterdir())


def test_bad_sources_calls_and_mappings(project, tmp_path):
    outside = tmp_path.parent / "outside"
    outside.mkdir(exist_ok=True)
    (tmp_path / "link").symlink_to(outside)
    (tmp_path / "s.py").write_text("def solve(system, tol=1e-6): return system")
    (tmp_path / "alias.py").symlink_to(tmp_path / "s.py")
    (tmp_path / "bad.json").write_text('{"a":1,"a":2}')
    for body in [dict(source="../s.py"), dict(source="/s.py"), dict(source="alias.py"),
                 dict(config="bad.json"), dict(code=["link/x"]),
                 dict(example="solve(open('system.json'))"), dict(example="solve(x, xyz=1)"),
                 dict(function="absent"), dict(example="solve(")]:
        with pytest.raises(ValueError):
            suggest(project, **{"kind": "python", "source": "s.py", **body})
    for cmd in ("python s.py | other", "", "python -c bad", "./s.py"):
        with pytest.raises(ValueError):
            suggest(project, kind="cli", command=cmd)
    draft = suggest(project, kind="python", source="s.py")
    x, tol = draft["rows"]
    for bad in [dict(path="link/new"), dict(path="../new"), dict(operation=""), dict(rows=[]),
                dict(rows=[x, x, tol]), dict(rows=[x, dict(tol, name="system")]),
                dict(rows=[dict(x, role="default"), tol]), dict(rows=[dict(x, value="../bad"), tol]),
                dict(rows=[dict(x, ext="/../../escape"), tol]), dict(rows=[dict(x, value="alias.py"), tol]),
                dict(rows=[dict(x, role="output", value="../out.json"), tol]),
                dict(result={"mode": "none", "name": ""}), dict(metrics=[{"source": "unknown"}]),
                dict(metrics=[dict(name="test", source="return", key="missing-slash")])]:
        with pytest.raises(ValueError):
            preview(project, {**draft, **bad})
    assert not list(outside.iterdir())


def test_publication_race_does_not_replace_empty_directory(project, monkeypatch):
    from praxic import web_imports

    (project.root / "source.py").write_text("def example(): return 1")
    draft = suggest(project, kind="python", source="source.py")
    publish = web_imports._publish

    def compete(staging, path):
        path.mkdir()
        publish(staging, path)

    monkeypatch.setattr(web_imports, "_publish", compete)
    with pytest.raises(ValueError, match="exists"):
        create(project, draft)
    assert list((project.root / draft["path"]).iterdir()) == []


@pytest.mark.parametrize("value", ["True", "'bad'", "float('nan')", "[]"])
def test_bad_checker_metric_fails_at_run_and_is_never_reused(project, value):
    root, cache = project.root, Cache(project.root / "cache")
    (root / "checker.py").write_text(f"def score(): return {value}")
    draft = suggest(project, kind="python", source="checker.py")
    draft["result"]["mode"] = "metric"
    module = root / create(project, draft)["path"]
    with pytest.raises(RuntimeError, match="finite numeric metric"):
        run_module(module, {}, cache=cache)
    with pytest.raises(CacheMissError):
        run_module(module, {}, cache=cache, require_cached=True)


def test_cli_config_nested_array_and_env_setting(project):
    root = project.root
    (root / "run.py").write_text("""import json, os, sys
with open(sys.argv[2]) as stream:
    print(json.load(stream)["a/b"][0]["~"] + int(os.environ["N"]))
""")
    (root / "settings.json").write_text('{"a/b":[{"~":2}]}')
    draft = suggest(project, kind="cli", command="python run.py --config settings.json", env={"N": "3"})
    assert draft["config"] == "settings.json"
    assert draft["rows"][-2]["key"] == "/a~1b/0/~0"
    draft["rows"][-2]["name"] = "factor"
    draft["rows"][-1].update(role="setting", type="int", value=3)
    draft["result"].update(mode="metric", name="sum")
    module = root / create(project, draft)["path"]
    out = run_module(module, {}, {"n": 5, "factor": 4}, cache=Cache(root / "cache"))
    assert out["sum"].info["sum"] == 9


@pytest.mark.parametrize("data", [
    "a: 1\na: 2", "a: &a [*a]", "a: !!python/object/apply:os.system ['false']", "a: .inf",
])
def test_unsafe_or_ambiguous_yaml_rejected(project, data):
    pytest.importorskip("yaml")
    (project.root / "s.py").write_text("def solve(): return 1")
    (project.root / "config.yaml").write_text(data)
    with pytest.raises(ValueError):
        suggest(project, kind="python", source="s.py", config="config.yaml")


def test_studio_routes_and_cached_workflow(project, monkeypatch):
    from praxic.web_studio import Project

    root = project.root
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "xdg"))
    (root / "methods.py").write_text(
        'def solve(system, tol=1e-6): return [system["x"] + tol]\n'
        'def check(system, solution): return abs(solution[0] - system["x"])\n'
    )
    studio = Project(root)
    for name in ("solve", "check"):
        draft = studio.request("imports-suggest", dict(kind="python", source="methods.py", function=name))["draft"]
        if name == "check":
            draft["result"].update(mode="metric", name="error")
        else:
            draft["result"]["name"] = "solution"
        review = studio.request("imports-preview", dict(draft=draft))
        studio.request("imports-create", dict(draft=draft, token=review["token"]))

    workflow = {
        "praxic_workflow": 1,
        "inputs": {"system": {"path": "system.json", "type": "json"}},
        "nodes": {
            "solve": {"module": "modules/solve", "inputs": {"system": "inputs.system"}},
            "check": {"module": "modules/check", "inputs": {"system": "inputs.system", "solution": "solve.solution"}},
        },
        "metrics": {"error": "check.error"},
    }
    state = studio.request("save", {"workflow": workflow})
    body = {"revision": state["revision"]}
    run = studio.request("run", body.copy())
    assert run["new_stage_executions"] == 2
    report = studio.request("report", {"name": run["out"]})
    assert float(report["rows"][0]["res.error"]) == pytest.approx(1e-6)
    again = studio.request("run", {**body, "max-new-stage-executions": 0})
    assert again["cache_hits"] == 2

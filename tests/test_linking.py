"""The import pass suggests dependencies. Only explicit edges survive execution."""

import json
from copy import deepcopy

import pytest

from praxic import Cache
from praxic.authoring import WorkflowDraft
from praxic.linked import linked_definition
from praxic.linking import apply_links, review_import, split_commands
from praxic.modules import ModuleError, init_module, load_module, pack_module, run_module
from praxic.workflow import WorkflowError, load_workflow, run_workflow


COMMANDS = """python gen.py -o mesh.msh
python solve.py -i mesh.msh -o baseline.msh
python refine.py --mesh mesh.msh
python refine.py --mesh mesh.msh
python solve.py -i mesh.msh -o result.msh"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "gen.py").write_text('import sys; open(sys.argv[2],"w").write("1")')
    (tmp_path / "solve.py").write_text('import sys, shutil; shutil.copyfile(sys.argv[2], sys.argv[4])')
    (tmp_path / "refine.py").write_text(
        'from pathlib import Path\nimport sys\np=Path(sys.argv[2])\np.write_text(str(int(p.read_text())+1))')
    return tmp_path


def fork(project):
    recipe = split_commands(project, COMMANDS, ordered=True, in_place=["refine.mesh", "refine_2.mesh"])
    recipe["artifacts"] = {"base": "solve.o", "final": "solve_2.o"}
    return recipe


def publish(root, recipe):
    review = review_import(root, recipe)
    assert not review["unresolved"]
    return apply_links(root, recipe, review["digest"])


def test_ordered_fork_and_live_edits(project):
    cache = Cache(project / "cache")
    recipe = fork(project)
    recipe["steps"]["refine_2"] = {"module": "modules/refine.module.json"}
    path = publish(project, recipe)
    workflow = load_workflow(path)
    assert workflow.nodes["solve"]["inputs"] == {"i": "gen.o"}
    assert workflow.nodes["refine_2"]["inputs"] == {"mesh": "refine.mesh"}
    assert workflow.nodes["solve_2"]["inputs"] == {"i": "refine_2.mesh"}
    assert not (project / "mesh.msh").exists()
    src = project / "refine.py"
    src.write_text(src.read_text().replace("+1", "+2"))
    # The previously loaded graph owns its exact bytes.
    first = run_workflow(workflow, cache=cache)
    assert {k: v.path.read_text() for k, v in first.branches[0].outputs.items()} == {"base": "1", "final": "3"}
    second = run_workflow(path, cache=cache, record_impact=True)
    assert second.cache_hits == 2
    assert second.branches[0].outputs["final"].path.read_text() == "5"
    assert not (project / "mesh.msh").exists()
    assert run_workflow(path, cache=cache, require_cached=True).cache_hits == 5


def test_stale_review_and_conflicting_destination(project):
    recipe = fork(project)
    review = review_import(project, recipe)
    assert not (project / "modules").exists()
    (project / "gen.py").write_text("raise Exception()")
    with pytest.raises(WorkflowError, match="stale"):
        apply_links(project, recipe, review["digest"])
    (project / "modules").mkdir()
    existing = project / "modules/solve.module.json"
    existing.write_text("untouched")
    with pytest.raises(FileExistsError):
        publish(project, recipe)
    assert list(existing.parent.iterdir()) == [existing]
    assert existing.read_text() == "untouched"
    assert not (project / "workflow.json").exists()


def test_ambiguous_names_and_unordered_examples(project):
    recipe = fork(project)
    recipe["order"] = []
    review = review_import(project, recipe)
    assert "solve.i" in review["unresolved"]
    assert review["suggestions"]["solve.i"]["candidates"][0]["reasons"][0] == "example path"
    with pytest.raises(WorkflowError, match="compound"):
        apply_links(project, recipe, review["digest"])
    assert not (project / "modules").exists()
    recipe = split_commands(project, "python gen.py -o mesh.msh\npython solve.py -i mesh.msh -o out")
    assert review_import(project, recipe)["unresolved"] == ["solve.i"]
    recipe["steps"]["solve"]["inputs"] = {"i": "gen.o"}
    publish(project, recipe)


def test_single_argument_edit_and_evidence_independence(project):
    (project / "mesh.msh").write_text("8")
    recipe = split_commands(project, "python refine.py --mesh mesh.msh", in_place=["refine.mesh"])
    recipe["inputs"]["original"] = {"path": "mesh.msh", "type": "file"}
    recipe["steps"]["refine"]["inputs"] = {"mesh": "inputs.original"}
    publish(project, recipe)
    cache = Cache(project / "cache")
    assert run_workflow(project, cache=cache).branches[0].outputs["mesh"].path.read_text() == "9"
    assert (project / "mesh.msh").read_text() == "8"
    module = project / "modules/refine.module.json"
    pack = pack_module(module, project / "first.zip")
    definition = json.loads(module.read_text())
    definition["examples"] = {"inputs": {"mesh": "missing.msh"}}
    module.write_text(json.dumps(definition))
    assert pack_module(module, project / "second.zip")["sha256"] == pack["sha256"]
    assert run_workflow(project, cache=cache, require_cached=True).cache_hits == 1


def test_properties_and_stale_contract(project):
    recipe = fork(project)
    spec = {"properties": {"mesh.element": "tet", "mesh.dimension": 3, "linear": True}}
    recipe["steps"]["gen"]["definition"]["contracts"] = {"outputs": {"o": spec}}
    required = {"properties": {"linear": True}}
    recipe["steps"]["solve"]["definition"]["contracts"] = {"inputs": {"i": required}}
    review = review_import(project, recipe)
    required["properties"]["linear"] = 1
    assert "solve.i" in review_import(project, recipe)["unresolved"]
    with pytest.raises(WorkflowError, match="stale"):
        apply_links(project, recipe, review["digest"])
    required["properties"]["linear"] = None
    with pytest.raises(ModuleError, match="requires text"):
        review_import(project, recipe)


def test_splice_index_is_atomic(tmp_path):
    init_module(tmp_path / "scale")
    manifest = tmp_path / "scale/module.json"
    data = json.loads(manifest.read_text())
    data["inputs"]["values"]["multiple"] = True
    manifest.write_text(json.dumps(data))
    draft = WorkflowDraft(tmp_path)
    draft.add_input("raw", "scale/example.csv", "table/csv")
    for node in ("baseline", "compare", "via"):
        draft.add_node(node, "scale")
    draft.bind("baseline", "values", "inputs.raw")
    draft.bind("compare", "values", ["inputs.raw", "baseline.scaled"])
    draft.select("artifacts", "result", "compare.scaled")
    before = deepcopy(draft.data)
    with pytest.raises(WorkflowError, match="index"):
        draft.splice("compare", "values", "via", "values", "scaled", index=2)
    assert draft.data == before
    draft.splice("compare", "values", "via", "values", "scaled", index=1)
    assert draft.data["nodes"]["compare"]["inputs"]["values"] == ["inputs.raw", "via.scaled"]
    assert draft.data["nodes"]["via"]["inputs"]["values"] == "baseline.scaled"
    assert draft.data["nodes"]["baseline"] == before["nodes"]["baseline"]


def test_python_binding_without_example_file(project):
    (project / "compute.py").write_text("def f(x=3): return x+1")
    definition = linked_definition(project, kind="python", source="compute.py", function="f", example="f(3)")
    publish(project, {"steps": {"calc": {"definition": definition}}})
    mod = load_module(project / "modules/calc.module.json")
    result = run_module(mod, {}, {"x": 7}, cache=Cache(project / "cache"))
    assert json.loads(result["result"].path.read_bytes()) == 8


def test_cli_review_splice_and_snapshot(project, monkeypatch, capsys):
    from praxic.cli import main
    from praxic.impact import snapshot_workflow

    monkeypatch.chdir(project)
    commands = project / "commands.txt"
    commands.write_text(COMMANDS)
    assert main(["workflow", "split", "commands.txt", "--ordered", "--in-place", "refine.mesh",
                 "--in-place", "refine_2.mesh"]) == 0
    (project / "recipe.json").write_text(capsys.readouterr().out)
    args = ["workflow", "suggest", "recipe.json"]
    assert main(args) == 0
    digest = json.loads(capsys.readouterr().out)["digest"]
    assert main([*args, "--accept", digest]) == 0
    capsys.readouterr()
    path = project / "workflow.json"
    original = path.read_bytes()
    args = ["workflow", "splice", ".", "solve_2.i", "extra", "modules/refine.module.json", "mesh", "mesh"]
    assert main(args) == 0
    assert path.read_bytes() == original
    assert main([*args, "--save"]) == 0
    workflow = load_workflow(project)
    assert workflow.nodes["solve"]["inputs"] == {"i": "gen.o"}
    assert workflow.nodes["solve_2"]["inputs"] == {"i": "extra.mesh"}
    expected = snapshot_workflow(workflow)["id"]
    result = run_workflow(workflow, cache=Cache(project / "cache"), expected_snapshot=expected)
    assert result.branches[0].outputs["o"].path.read_bytes() == b"4"


def test_invalid_linked_paths_and_cycle(project):
    recipe = fork(project)
    recipe["steps"]["refine"]["inputs"] = {"mesh": "refine_2.mesh"}
    recipe["steps"]["refine_2"]["inputs"] = {"mesh": "refine.mesh"}
    with pytest.raises(WorkflowError, match="cyclic"):
        review_import(project, recipe)
    recipe = fork(project)
    recipe["steps"]["gen"]["definition"]["binding"]["code"] = ["../outside.py"]
    with pytest.raises(ValueError, match="relative"):
        review_import(project, recipe)
    assert not (project / "modules").exists()


def test_arbitrary_port_names_and_no_fallback_to_older_writer(project):
    recipe = fork(project)
    gen = recipe["steps"]["gen"]["definition"]
    gen["binding"]["rows"][-1]["name"] = "arbitrary"
    gen["examples"]["outputs"] = {"arbitrary": "./mesh.msh"}
    review = review_import(project, recipe)
    assert review["suggestions"]["refine.mesh"]["proposed"] == "gen.arbitrary"
    recipe["steps"]["solve_2"]["definition"]["contracts"] = {
        "inputs": {"i": {"properties": {"mesh.dimension": 3}}}}
    gen["contracts"] = {"outputs": {"arbitrary": {"properties": {"mesh.dimension": 3}}}}
    suggestion = review_import(project, recipe)["suggestions"]["solve_2.i"]
    assert suggestion["candidates"][0]["source"] == "gen.arbitrary"
    assert suggestion["proposed"] is None


def test_distinct_cli_arguments_shared_port_and_pack(project):
    from praxic.modules import install_module

    (project / "original.msh").write_text("data")
    recipe = split_commands(project, "python solve.py -i original.msh -o edited.msh")
    definition = recipe["steps"]["solve"]["definition"]
    for row in definition["binding"]["rows"]:
        if row["role"] in ("input", "output"):
            row["name"] = "mesh"
    definition["examples"] = {"inputs": {"mesh": "original.msh"}, "outputs": {"mesh": "edited.msh"}}
    recipe["inputs"]["seed"] = {"type": "file", "path": "original.msh"}
    recipe["steps"]["solve"]["inputs"] = {"mesh": "inputs.seed"}
    publish(project, recipe)
    module = project / "modules/solve.module.json"
    pack = pack_module(module, project / "frozen.zip")
    frozen = install_module(pack["archive"], project / "frozen", sha256=pack["sha256"])
    (project / "solve.py").unlink()
    result = run_module(frozen, {"mesh": project / "original.msh"}, cache=Cache(project / "cache"))
    assert result["mesh"].path.read_bytes() == b"data"
    assert not (project / "edited.msh").exists()
    with pytest.raises(ModuleError):
        load_module(module)


def test_native_manifest_change_stales_confirmation(tmp_path):
    init_module(tmp_path / "scale")
    recipe = {"inputs": {"raw": {"type": "table/csv", "path": "scale/example.csv"}},
              "steps": {"a": {"module": "scale"}}}
    review = review_import(tmp_path, recipe)
    assert review["suggestions"]["a.values"]["proposed"] == "inputs.raw"
    manifest = tmp_path / "scale/module.json"
    manifest.write_text(manifest.read_text() + "\n")
    with pytest.raises(WorkflowError, match="stale"):
        apply_links(tmp_path, recipe, review["digest"])
    assert not (tmp_path / "workflow.json").exists()


def test_nested_project_cannot_capture_parent_sources(project):
    publish(project, fork(project))
    nested = WorkflowDraft(project / "modules")
    with pytest.raises(WorkflowError, match="workflow's modules"):
        nested.add_node("parent", "gen.module.json")


def test_keep_modules_restores_loaded_bytes_and_deduplicates(project):
    from praxic.modules import install_module

    recipe = fork(project)
    recipe["steps"]["refine_2"] = {"module": "modules/refine.module.json"}
    workflow = load_workflow(publish(project, recipe))
    original = (project / "refine.py").read_bytes()
    (project / "refine.py").unlink()
    cache = Cache(project / "cache")
    run_workflow(workflow, cache=cache, out=project / "ordinary")
    assert not (project / "ordinary/linked-modules").exists()
    out = project / "saved"
    run_workflow(workflow, cache=cache, out=out, keep_modules=True, require_cached=True)
    packs = out / "linked-modules"
    nodes = json.loads((packs / "index.json").read_text())["nodes"]
    assert set(nodes) == set(workflow.nodes)
    digest = nodes["refine"]
    assert digest == nodes["refine_2"]
    assert len(list(packs.glob("*.zip"))) == len(set(nodes.values()))
    restored = install_module(packs / f"{digest}.zip", project / "restored", sha256=digest)
    assert (restored.root / "snapshot/refine.py").read_bytes() == original
    assert restored.qualified_flags


def test_keep_modules_failure_before_execution(project):
    workflow = load_workflow(publish(project, fork(project)))
    with pytest.raises(WorkflowError, match="requires"):
        run_workflow(workflow, keep_modules=True)
    (workflow.modules["gen"].root / "adapter.py").write_text("raise Exception()")
    out = project / "saved"
    with pytest.raises(ModuleError, match="inventory"):
        run_workflow(workflow, out=out, keep_modules=True, cache=Cache(project / "cache"))
    assert not out.exists()
    assert not list(project.glob(".praxic-packs-*"))


def test_keep_modules_cli(project, monkeypatch):
    from praxic.cli import main

    monkeypatch.chdir(project)
    publish(project, split_commands(project, "python gen.py -o mesh.msh"))
    assert main(["workflow", "run", ".", "--keep-modules", "-o", "saved", "--cache", "cache"]) == 0
    assert (project / "saved/linked-modules/index.json").exists()


def test_review_helper_hints_are_advisory_and_one_hop(project):
    (project / "gen.py").write_text("from helpers import value\nimport outside\n")
    (project / "helpers.py").write_text("import nested\nraise Exception()")
    (project / "nested.py").touch()
    (project / "outside.py").symlink_to(project / "nested.py")
    recipe = split_commands(project, "python gen.py -o mesh.msh")
    before = deepcopy(recipe)
    review = review_import(project, recipe)
    assert review["suggested_code"] == {"gen": ["helpers.py"]}
    assert recipe == before
    recipe["steps"]["gen"]["definition"]["binding"]["code"].append("helpers.py")
    assert review_import(project, recipe)["suggested_code"] == {"gen": ["nested.py"]}
    path = publish(project, recipe)
    module = load_workflow(path).modules["gen"]
    assert "snapshot/helpers.py" in module.files
    assert "snapshot/nested.py" not in module.files


def test_review_local_package_for_python_callable(project):
    (project / "src").mkdir()
    (project / "src/calc.py").write_text("from lib import helper\ndef f(x=3): return x")
    (project / "lib").mkdir()
    (project / "lib/__init__.py").touch()
    (project / "lib/helper.py").touch()
    definition = linked_definition(project, kind="python", source="src/calc.py", function="f", example="f(3)")
    review = review_import(project, {"steps": {"calc": {"definition": definition}}})
    assert review["suggested_code"] == {"calc": ["lib/__init__.py", "lib/helper.py"]}


def test_pack_publication_conflict_preserves_saved_report(project, monkeypatch):
    from praxic import linked

    out = project / "saved"
    path = publish(project, split_commands(project, "python gen.py -o mesh.msh"))
    publish_directory = linked._publish

    def conflict(source, target):
        target.mkdir()
        publish_directory(source, target)

    monkeypatch.setattr(linked, "_publish", conflict)
    with pytest.raises(FileExistsError):
        run_workflow(path, out=out, keep_modules=True, cache=Cache(project / "cache"))
    assert json.loads((out / "report.json").read_text())["saved_run"]
    assert not list((out / "linked-modules").iterdir())
    assert not list(project.glob(".praxic-packs-*"))

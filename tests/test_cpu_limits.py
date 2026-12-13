"""An explicit machine ceiling applies to local stage admission and launch."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from praxic import (
    Cache,
    Stage,
    config_path,
    experiment_main,
    load_config,
    new_config,
    python_stage,
    save_config,
)
from praxic.workflow import plan_workflow, run_workflow


@python_stage
def probe(inputs):
    import os
    from pathlib import Path

    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
    Path("observed").write_text(str((os.environ["OMP_NUM_THREADS"], cpus)))
    return 1


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setenv("OMP_NUM_THREADS", "8")


def configure(limit):
    save_config(
        config_path("machine"),
        {**new_config("machine"), "machine": {"max_cores": limit}},
    )
    save_config(config_path(), {**new_config(), "execution": {"cores": 8}})


@pytest.mark.parametrize("limit", [1, 2])
def test_threads(limit, capsys):
    configure(limit)

    def pipeline(run):
        return probe(run, threads=4)

    assert experiment_main(pipeline, argv=["--count", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resources"]["max_cpus"] == 4
    assert experiment_main(pipeline, argv=["--json"]) != 0
    assert "4 threads" in json.loads(capsys.readouterr().out)["error"]
    assert not Path("observed").exists()


def command(run, **options):
    source = """
import os, sys
from pathlib import Path
cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
Path('observed').write_text(str((os.environ['OMP_NUM_THREADS'], cpus)))
Path(sys.argv[1]).write_text('done')
"""
    stage = Stage(
        "command",
        lambda call: [sys.executable, "-c", source, str(call.outputs["out"])],
        version="1",
    )
    return run.run_stage(stage, **options)


@pytest.mark.parametrize("stage", [probe, command])
@pytest.mark.parametrize("limit,cpus", [(1, 1), (2, 1), (2, 2)])
@pytest.mark.skipif(
    not hasattr(os, "sched_getaffinity"), reason="requires CPU affinity"
)
def test_child_mask_and_parent_unchanged(limit, cpus, stage):
    configure(limit)
    before = os.sched_getaffinity(0)
    assert (
        experiment_main(lambda run: stage(run, resources={"cpus": cpus}), argv=[]) == 0
    )
    assert Path("observed").read_text() == str((str(cpus), min(cpus, len(before))))
    assert os.sched_getaffinity(0) == before
    assert os.environ["OMP_NUM_THREADS"] == "8"


@pytest.mark.parametrize("limit", [1, 2])
@pytest.mark.parametrize(
    "options,defaults",
    [
        ({"resources": {"cpus": 4}}, {}),
        ({}, {"resources": {"cpus": 4}}),
        ({}, {"stage_resources": {"command": {"cpus": 4}}}),
        ({"env": {"MKL_NUM_THREADS": "4"}}, {}),
    ],
)
def test_command_admission(limit, options, defaults):
    configure(limit)
    with pytest.raises(ValueError, match=f"cores={limit}"):
        experiment_main(lambda run: command(run, **options), argv=[], **defaults)
    assert not Path("observed").exists()


@pytest.mark.skipif(
    not hasattr(os, "sched_getaffinity"), reason="requires CPU affinity"
)
def test_legacy_and_warm_cache():
    assert experiment_main(lambda run: probe(run, threads=4), argv=[]) == 0
    assert Path("observed").read_text() == str(("4", len(os.sched_getaffinity(0))))
    configure(1)
    with pytest.raises(ValueError, match="4 threads"):
        experiment_main(lambda run: probe(run, threads=4), argv=[])


def test_workflow(tmp_path):
    root = Path(__file__).resolve().parents[1] / "examples" / "modules"
    path = shutil.copytree(root, tmp_path / "example") / "workflow.json"
    manifest = path.parent / "smooth" / "module.json"
    data = json.loads(manifest.read_text())
    data["resources"]["cpus"] = 4
    manifest.write_text(json.dumps(data))
    configure(1)
    settings = load_config()
    cache = Cache(tmp_path / "cache")
    plan = plan_workflow(path, probe_cache=True, settings=settings, cache=cache)
    assert plan["cache"]["resources"]["max_cpus"] == 4
    with pytest.raises(ValueError, match="cpus=4"):
        run_workflow(path, settings=settings, cache=cache)


@pytest.mark.skipif(
    not hasattr(os, "sched_getaffinity"), reason="requires CPU affinity"
)
def test_virtual_slots_still_limit_the_child(monkeypatch):
    from praxic.topology import CpuTopology

    configure(2)
    monkeypatch.setattr(
        CpuTopology, "detect", lambda *, limit: CpuTopology.virtual(limit)
    )
    assert experiment_main(command, argv=[]) == 0
    assert Path("observed").read_text() == str(("1", 1))


@pytest.mark.skipif(
    not hasattr(os, "sched_getaffinity"), reason="requires CPU affinity"
)
def test_custom_cache_keeps_script_defaults(tmp_path):
    class EmbeddedCache(Cache):
        pass

    configure(1)
    assert (
        experiment_main(command, argv=[], cache=EmbeddedCache(tmp_path / "embedded"))
        == 0
    )
    assert Path("observed").read_text() == str(("8", len(os.sched_getaffinity(0))))


def test_smaller_cli_budget_and_stage_override():
    configure(2)
    with pytest.raises(ValueError, match="cores=1"):
        experiment_main(command, argv=["--cores", "1"], resources={"cpus": 2})
    assert (
        experiment_main(
            lambda run: command(run, resources={"cpus": 1}),
            argv=["--cores", "1"],
            resources={"cpus": 4},
        )
        == 0
    )


@pytest.mark.parametrize("argv", [[], ["--warmup"]])
def test_python_resource_admission(argv):
    configure(1)
    with pytest.raises(ValueError, match="cpus=4"):
        experiment_main(lambda run: probe(run, resources={"cpus": 4}), argv=argv)
    assert not Path("observed").exists()


def test_command_cache_threads_limit(tmp_path):
    result_path = tmp_path / "input"
    result_path.write_text("test")
    cache = Cache(tmp_path / "cache")
    stage = Stage.from_cli("cap", binary="sort", input_flags={"source": ""},
                           output_flags={"out": "--output"}, output_specs={"out": ".txt"})
    with pytest.raises(ValueError, match="more than 1 CPU"):
        cache.run(stage, inputs={"source": result_path}, threads=2, cpu_limit=1)
    result = cache.run(stage, inputs={"source": result_path}, cpu_limit=1)
    assert result.path.read_text() == "test\n"
    assert result.execution["environment"]["cpu_count"] == 1

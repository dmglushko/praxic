"""Local Slurm workflow array tests, including the generated Bash entry point."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from praxic import load_run, new_config, save_config, slurm_workflow
from praxic._evidence import complete_report
from praxic.cli import main
from praxic.hashing import blake3_file

ROOT = Path(__file__).resolve().parents[1]
JOB = Path("array ' $(touch injected)")
TASKS = JOB / "tasks"


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    shutil.copytree(ROOT / "examples/modules", "modules")
    for command in ("sbatch", "srun", "squeue"):
        stub = tmp_path / command
        stub.write_text("#!/bin/sh\ntouch scheduler-called\nexit 99\n")
        stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    def invoke(command, *args, code=0, defaults=False):
        options = ["cluster", command, "--json"]
        if command == "render":
            options += ["modules", "--out", str(JOB)]
            if not defaults:
                options += [
                    "--cpus", "1", "--mem", "2G", "--time", "00:20:00", "--gpus", "0",
                    "--max-concurrent", "2", "--max-new-stage-executions", "2",
                ]
        else:
            options.append(str(JOB))
        result = main([*options, *args])
        data = json.loads(capsys.readouterr().out)
        assert result == code, data
        return data

    yield invoke
    assert not Path("scheduler-called").exists()
    assert not Path("injected").exists()


def test_local_array_and_portable_collection(cli):
    result = cli("render", "--account", "science", "--partition", "batch")
    script = Path(result["script"])
    assert result["tasks"] == 6 and not list(TASKS.iterdir())
    for option in (
        "account=science",
        "partition=batch",
        "array=0-5%2",
        "mem=2G",
        "time=00:20:00",
        "cpus-per-task=1",
    ):
        assert f"#SBATCH --{option}\n" in script.read_text()
    assert cli("status", code=1)["counts"]["missing"] == 6
    cli("render", code=2)
    cli("collect", "--out", "run", code=2)
    assert not Path("run").exists()

    env = dict(
        os.environ,
        SLURM_JOB_ID="3003",
        SLURM_ARRAY_TASK_ID="3",
        SLURM_CPUS_PER_TASK="1",
        PYTHONPATH=str(ROOT / "src"),
    )
    process = subprocess.run([script], env=env, capture_output=True, text=True, check=True)
    assert json.loads(process.stdout)["selection"] == {"window": "5", "method": "median"}
    assert cli("status", code=1)["counts"]["complete"] == 1
    cli("worker", "--index", "3", code=2)
    for i in [5, 4, 2, 1, 0]:
        assert cli("worker", "--index", str(i))["new_stage_executions"] == 2
    assert cli("status")["counts"]["complete"] == 6
    assert cli("collect", "--out", "run")["branches"] == 6
    cli("collect", "--out", "run", code=2)
    run = Path("run")
    report = complete_report((run / "report.json").read_bytes())
    for i, branch in enumerate(report["branches"]):
        point = json.loads((TASKS / str(i) / "report.json").read_bytes())
        assert branch["index"] == i
        assert branch["choice_values"] == {"window": [1, 5, 9][i // 2], "method": ["mean", "median"][i % 2]}
        assert point["selection"] and branch == point["branches"][0]
        with pytest.raises(ValueError, match="partial"):
            complete_report((TASKS / str(i) / "report.json").read_bytes())
        assert report["configuration"] == point["configuration"]
    assert (
        report["workflow_evidence"]["snapshot_id"]
        == json.loads((run / "workflow-snapshot.json").read_bytes())["id"]
    )
    assert len((run / "report.csv").read_text().splitlines()) == 7
    shutil.rmtree(JOB)
    shutil.rmtree("modules")
    run = run.rename("relocated")
    for branch in load_run(run).branches:
        for key in ("errors", "smoothed"):
            artifact = branch.outputs[key]
            assert artifact.path.parent == run / "objects" and blake3_file(artifact.path) == artifact.content_id


@pytest.mark.parametrize(
    "option,value",
    [
        ("--partition", "bad\n#SBATCH --exclusive"),
        ("--account", "$(touch injected)"),
        ("--time", "1:60"),
        ("--time", "00:04:59"),
        ("--mem", "1M"),
        ("--gpus", "-1"),
        ("--cpus", "0"),
        ("--max-concurrent", "0"),
        ("--max-new-stage-executions", "-1"),
    ],
)
def test_preflight(cli, option, value):
    cli("render", option, value, code=2)
    assert not JOB.exists()


def test_admission(cli, monkeypatch):
    cli("render", "--gpus", "1")
    assert "#SBATCH --gpus=1" in (JOB / "array.sh").read_text()
    for i in ("-1", "6"):
        cli("worker", "--index", i, code=2)
    cli("worker", "--index", "0", "--expect-manifest", "0" * 64, code=2)
    for name, value in (("SLURM_ARRAY_TASK_ID", "1"), ("SLURM_CPUS_PER_TASK", "0"), ("PRAXIC_CORES", "2")):
        monkeypatch.setenv(name, value)
        cli("worker", "--index", "0", code=2)
        monkeypatch.delenv(name)
    manifest = JOB / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b" ")
    cli("worker", "--index", "0", code=2)
    cli("status", code=2)
    assert not list(TASKS.iterdir())


def test_budget(cli):
    cli("render", "--max-new-stage-executions", "0")
    assert "exhausted" in cli("worker", "--index", "0", code=2)["error"]
    assert "exhausted" in cli("worker", "--index", "0", code=2)["error"]
    assert not (TASKS / "0").exists()
    assert len(list((JOB / "failed").iterdir())) == 2
    assert cli("status", code=1)["counts"]["missing"] == 6


def test_wrong_working_directory_is_actionable_for_every_array_command(cli, monkeypatch, capsys):
    _single_point()
    cli("render")
    cli("worker", "--index", "0")
    original, array = Path.cwd(), JOB.absolute()
    Path("other").mkdir()
    with monkeypatch.context() as patch:
        patch.chdir("other")
        # A local project file must not obscure the working directory diagnostic.
        Path("praxic.json").write_text("unreadable")
        for command, args, code, key in (
            ("status", [], 1, "reason"), ("collect", ["--out", "run"], 2, "error"),
            ("worker", ["--index", "0"], 2, "error"),
        ):
            assert main(["cluster", command, str(array), *args, "--json"]) == code
            data = json.loads(capsys.readouterr().out)
            assert "render working directory" in data[key] and str(original) in data[key]
        assert not Path("run").exists()
    assert cli("status")["status"] == "complete"


def test_failed_workflow_load_explains_why_status_changed(cli):
    cli("render")
    Path("modules/workflow.json").unlink()
    result = cli("status", code=1)
    assert result["status"] == "changed"
    assert "Cannot recheck" in result["reason"] and "workflow.json" in result["reason"]


def test_changed_inputs_and_untrustworthy_evidence(cli):
    cli("render")
    cli("worker", "--index", "0")
    task = TASKS / "0"
    shutil.copytree(task, TASKS / "1")
    (TASKS / "01").symlink_to(task.resolve())
    assert cli("status", code=1)["counts"]["invalid"] == 2
    source = Path("modules/data/signal.csv")
    original = source.read_bytes()
    source.write_bytes(original + b"\n")
    changed = cli("status", code=1)
    assert changed["counts"]["changed"] == 1 and "input_ids" in changed["reason"]
    cli("worker", "--index", "2", code=2)
    assert not (TASKS / "2").exists()
    source.write_bytes(original)
    path = task / "report.json"
    raw = path.read_bytes()
    path.write_bytes(raw + b" ")
    changed = cli("status", code=1)
    assert changed["counts"]["changed"] == 1 and "SHA-256" in changed["tasks"][0]["error"]
    path.write_bytes(raw)
    next((task / "objects").iterdir()).unlink()
    assert cli("status", code=1)["counts"]["invalid"] == 3


def test_even_rehashed_wrong_point_is_ineligible(cli):
    cli("render")
    cli("worker", "--index", "0")
    task = TASKS / "0"
    path = task / "report.json"
    raw = path.read_bytes()
    receipt = task / "receipt.json"
    for patch in (
        {"index": 1},
        {"error": "failed"},
        {"choice_values": {"window": True, "method": "mean"}},
        {"decisions": []},
        {"stages": []},
    ):
        report = json.loads(raw)
        report["branches"][0].update(patch)
        path.write_text(json.dumps(report))
        data = json.loads(receipt.read_bytes())
        data["report_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        receipt.write_text(json.dumps(data))
        assert cli("status", code=1)["counts"]["invalid"] == 1
    cli("collect", "--out", "invalid", code=2)
    assert not Path("invalid").exists()


def _single_point(**changes):
    workflow = Path("modules/workflow.json")
    data = json.loads(workflow.read_bytes())
    data["sweeps"] = {"window": [5], "method": ["median"]}
    data.update(changes)
    workflow.write_text(json.dumps(data))


def test_full_coverage_still_requires_distinct_verified_tasks(cli):
    _single_point()
    cli("render")
    cli("worker", "--index", "0")
    assert cli("status")["total"] == 1
    duplicate = TASKS / "duplicate"
    shutil.copytree(TASKS / "0", duplicate)
    cli("collect", "--out", "run", code=2)
    shutil.rmtree(duplicate)
    artifact = next((TASKS / "0/objects").iterdir())
    artifact.unlink()
    artifact.write_bytes(b"corrupt")
    assert cli("status", code=1)["counts"]["invalid"] == 1
    cli("collect", "--out", "run", code=2)
    assert not Path("run").exists()


def _machine(**limits):
    save_config(Path(os.environ["XDG_CONFIG_HOME"]) / "praxic/config.json",
                {**new_config("machine"), "machine": limits})


def test_settings_defaults_and_caps(cli, monkeypatch):
    _machine(max_cores=1, memory_mb=2048, gpu_ids=["3"], account="lab", partition="standard", lock_mode="flock")
    save_config("praxic.json", {
        **new_config(profile="hpc"), "slurm": {"mem": "2G", "cpus": 1}, "launch": {"max_new_stage_executions": 2}
    })
    for flag, value, limit in (
        ("--cpus", "2", "max_cores"), ("--mem", "2049M", "memory_mb"), ("--gpus", "2", "gpu_ids"),
    ):
        assert limit in cli("render", flag, value, defaults=True, code=2)["error"]
    cli("render", "--partition", "override", "--gpus", "1", defaults=True)
    resources = json.loads((JOB / "manifest.json").read_bytes())["resources"]
    assert resources == {
        "account": "lab", "partition": "override", "mem": "2G", "time": "02:00:00",
        "gpus": 1, "cpus": 1, "max_concurrent": 4, "max_new_stage_executions": 2,
    }
    monkeypatch.setenv("SLURM_JOB_ID", "333")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    assert "GPU" in cli("worker", "--index", "0", code=2)["error"]
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1,3")
    monkeypatch.setenv("SLURM_GPUS_ON_NODE", "0")
    assert "GPU" in cli("worker", "--index", "0", code=2)["error"]
    monkeypatch.delenv("SLURM_GPUS_ON_NODE")
    for key in ("SLURM_MEM_PER_NODE", "SLURM_MEM_PER_CPU"):
        monkeypatch.setenv(key, "2047")
        assert key in cli("worker", "--index", "0", code=2)["error"]
        monkeypatch.delenv(key)
    assert not list(TASKS.iterdir())
    cli("worker", "--index", "0")
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "1,3"
    monkeypatch.delenv("SLURM_JOB_ID")
    assert cli("status", code=1)["counts"]["complete"] == 1
    monkeypatch.setenv("PRAXIC_PROFILE", "development")
    changed = cli("status", code=1)
    assert changed["status"] == "changed" and "settings" in changed["reason"]


def test_reject_partial_settings_and_unbounded_budget(cli):
    save_config("praxic.json", {**new_config(profile="hpc"), "execution": {"max_branches": 1}})
    assert "max_branches" in cli("render", code=2)["error"]
    assert "launch.max_new_stage_executions" in cli("render", defaults=True, code=2)["error"]
    assert not JOB.exists()


def test_retry_after_failure_and_input_drift(cli, monkeypatch):
    entry = Path("modules/score/score.py")
    with entry.open("a") as stream:
        stream.write("\nimport os\nif os.environ.get('SIMULATE_FAILURE'):\n    raise SystemExit(4)\n")
    cli("render")
    monkeypatch.setenv("SIMULATE_FAILURE", "1")
    cli("worker", "--index", "4", code=2)
    monkeypatch.delenv("SIMULATE_FAILURE")
    assert not (TASKS / "4").exists()
    assert len(list((JOB / "failed").glob("4-*/task/cache"))) == 1
    result = cli("worker", "--index", "4")
    assert result["selection"] == {"window": "9", "method": "mean"}
    assert result["new_stage_executions"] == 2
    before = (TASKS / "4/receipt.json").read_bytes()
    cli("worker", "--index", "4", code=2)
    assert (TASKS / "4/receipt.json").read_bytes() == before

    for source in ("workflow.json", "score/score.py", "smooth/series.py", "smooth/module.json"):
        path = Path("modules") / source
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        assert cli("status", code=1)["status"] == "changed"
        cli("worker", "--index", "2", code=2)
        assert not (TASKS / "2").exists()
        path.write_bytes(original)
    assert cli("status", code=1)["counts"]["complete"] == 1


def test_change_during_worker_and_collect(cli, monkeypatch):
    _single_point()
    cli("render")
    path = Path("modules/data/signal.csv")
    original = path.read_bytes()
    execute = slurm_workflow.run_workflow
    copy = shutil.copyfileobj

    def change_after_execution(*args, **kwargs):
        execute(*args, **kwargs)
        path.write_bytes(original + b"\n")

    with monkeypatch.context() as patch:
        patch.setattr(slurm_workflow, "run_workflow", change_after_execution)
        cli("worker", "--index", "0", code=2)
    assert not (TASKS / "0").exists()
    path.write_bytes(original)
    cli("worker", "--index", "0")

    def change_while_copying(*args, **kwargs):
        copy(*args, **kwargs)
        path.write_bytes(original + b"\n")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfileobj", change_while_copying)
        cli("collect", "--out", "run", code=2)
    assert not Path("run").exists()
    path.write_bytes(original)
    cli("collect", "--out", "run")
    assert load_run("run").branches[0].index == 0


@pytest.mark.parametrize("profile", ["publication", "development"])
def test_metric_only_and_bundle_policy(cli, profile):
    _single_point(artifacts={})
    save_config("praxic.json", {**new_config(profile=profile)})
    cli("render")
    cli("worker", "--index", "0")
    if profile == "publication":
        obj = next((TASKS / "0/objects").iterdir())
        backup = obj.rename("backup")
        assert cli("status", code=1)["counts"]["invalid"] == 1
        backup.rename(obj)
    cli("collect", "--out", "run")
    shutil.rmtree(JOB)
    branch = load_run("run").branches[0]
    assert branch.outputs["rmse"] == branch.stages[1].info["rmse"]
    if profile == "publication":
        for stage in branch.stages:
            for artifact in stage.outputs.values():
                assert artifact.path.parent == Path("run/objects")
                assert blake3_file(artifact.path) == artifact.content_id


def test_malformed_or_partial_evidence_never_publishes(cli, monkeypatch):
    _single_point()
    cli("render")
    cli("worker", "--index", "0")
    path = TASKS / "0/report.json"
    raw = path.read_bytes()
    receipt = path.with_name("receipt.json")
    data = json.loads(receipt.read_bytes())

    def refuse(bad):
        path.write_bytes(bad)
        data["report_sha256"] = hashlib.sha256(bad).hexdigest()
        receipt.write_text(json.dumps(data))
        assert cli("status", code=1)["counts"]["invalid"] == 1
        cli("collect", "--out", "run", code=2)
        assert not Path("run").exists()

    def unexpected_decode(*args, **kwargs):
        pytest.fail("Passive collection must never invoke record decoding")

    monkeypatch.setattr("praxic.results.decode", unexpected_decode)
    for bad in (b"{", b"[]", b'{"a":1,"a":2}', raw.replace(b'"branch_count": 1', b'"branch_count": NaN')):
        refuse(bad)
    for level, patch in (
        ("report", {"branch_count": True}),
        ("report", {"max_branches": 1}),
        ("report", {"branch_limit": 1}),
        ("report", {"selection": {"window": ["5"]}}),
        ("report", {"cache_misses": 100}),
        ("report", {"workflow_evidence": {"status": "changed"}}),
        ("branch", {"dry_run": 0}),
        ("branch", {"dry_run_stopped": "partial"}),
        ("branch", {"wall_time_s": {}}),
        ("stage", {"status": "HIT"}),
        ("stage", {"request_identity": {"inputs": {"signal": "0" * 64}}}),
        ("stage", {"cache_mode": "off"}),
        ("stage", {"settings": {"method": "median", "window": 1}}),
        ("stage", {"outputs": {}}),
        ("stage", {"warnings": [None]}),
        ("stage", {"info": {"$record": "payload", "data": {}}}),
        ("stage", {"execution": {"tag": {"$record": "payload", "data": {}}}}),
        ("artifact", {"path": None}),
        ("artifact", {"object": "../outside"}),
    ):
        report = json.loads(raw)
        branch = report["branches"][0]
        targets = {"report": report, "branch": branch, "stage": branch["stages"][0],
                   "artifact": branch["outputs"]["smoothed"]["$artifact"]}
        targets[level].update(patch)
        refuse(json.dumps(report).encode())
    path.write_bytes(raw)
    data["report_sha256"] = hashlib.sha256(raw).hexdigest()
    receipt.write_text(json.dumps(data))
    cli("collect", "--out", "run")


def test_reordered_axes_and_wrong_task_with_matching_receipt(cli):
    _single_point(sweeps={"method": ["median", "mean"], "window": [1, 5]})
    cli("render")
    for index in range(4):
        result = cli("worker", "--index", str(index))
        assert result["selection"] == {"method": ("median", "mean")[index // 2], "window": str((1, 5)[index % 2])}
    assert cli("status")["total"] == 4

    task = TASKS / "2"
    receipt = task / "receipt.json"
    original = receipt.read_bytes()
    receipt.unlink()
    assert cli("status", code=1)["counts"]["invalid"] == 1
    cli("worker", "--index", "2", code=2)
    receipt.write_bytes(original)
    # Copy another point and relabel its directory and receipt. Its branch
    # evidence must still match the original Cartesian index.
    shutil.rmtree(task)
    shutil.copytree(TASKS / "1", task)
    receipt.write_text(json.dumps({**json.loads(receipt.read_bytes()), "index": 2}))
    assert cli("status", code=1)["counts"]["invalid"] == 1
    cli("collect", "--out", "run", code=2)
    assert not Path("run").exists()

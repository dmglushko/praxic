import argparse
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from praxic import doctor, doctor_cli


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    for key in ("CUDA_VISIBLE_DEVICES", "SLURM_STEP_GPUS", "SLURM_JOB_GPUS",
                "SLURM_GPUS_ON_NODE", "SLURM_JOB_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "secret" / "cache"))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)


def test_cpu_only_and_missing_cache(isolated, monkeypatch, tmp_path):
    monkeypatch.setattr(doctor.os, "sched_getaffinity", lambda pid: {2, 4})
    monkeypatch.setattr(doctor, "_read_keyed", lambda path: {"MemTotal": 8192})
    monkeypatch.setattr(doctor.MemoryProbe, "detect", lambda: SimpleNamespace(
        source="cgroup", raw_limit=4 * 1024**2))
    report = doctor.diagnose()
    assert report["cpu"] == {"count": 2}
    assert report["memory"] == dict(physical_bytes=8388608, cgroup_limit_bytes=4194304,
                                    effective_bytes=4194304)
    assert report["gpus"] == {"status": "unknown", "count": None, "devices": []}
    assert not any(report["tools"].values())
    assert report["cache"]["status"] == "missing"
    assert report["cache"]["free_bytes"] >= 0
    assert not list(tmp_path.iterdir())
    assert str(tmp_path) not in json.dumps(report)


def test_visibility_and_privacy(isolated, monkeypatch):
    monkeypatch.setenv("SLURM_JOB_GPUS", "0,1,2")
    monkeypatch.setenv("SLURM_STEP_GPUS", "1,2")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-private,1")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/private/bin/" + name)

    def query(command, **kwargs):
        assert 0 < kwargs["timeout"] <= 2
        assert command[1] == "--query-gpu=index,uuid,name,memory.total"
        return SimpleNamespace(stdout="0, GPU-hidden, Other, 2000\n1, GPU-second, A100, N/A\n"
                                      "2, GPU-private-id, H100, 80000\n")

    monkeypatch.setattr(doctor.subprocess, "run", query)
    report = doctor.diagnose()
    assert report["gpus"] == {"status": "visible", "count": 2, "devices": [
        {"model": "H100", "memory_bytes": 80000 * 1024**2},
        {"model": "A100", "memory_bytes": None},
    ]}
    assert "private" not in json.dumps(report)
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES")
    assert [gpu["model"] for gpu in doctor._gpus()["devices"]] == ["A100", "H100"]


@pytest.mark.parametrize("value", ["", "-1", "NoDevFiles"])
def test_disabled_skips_query(isolated, monkeypatch, value):
    monkeypatch.setenv("SLURM_JOB_GPUS", "1")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", value)
    monkeypatch.setattr(doctor, "_inventory", lambda: pytest.fail("unexpected GPU query"))
    assert doctor._gpus() == {"status": "disabled", "count": 0, "devices": []}


def test_scheduler_count_and_timeout(isolated, monkeypatch):
    monkeypatch.setenv("SLURM_GPUS_ON_NODE", "2")
    assert doctor._gpus() == {"status": "visible", "count": 2, "devices": []}
    monkeypatch.setenv("SLURM_STEP_GPUS", "3")
    monkeypatch.setattr(doctor.shutil, "which", lambda name: name)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("private", 1)

    monkeypatch.setattr(doctor.subprocess, "run", timeout)
    assert doctor._gpus()["devices"] == [{"model": None, "memory_bytes": None}]


def test_cli(isolated, tmp_path, capsys):
    parser = argparse.ArgumentParser()
    doctor_cli.register(parser.add_subparsers())
    args = parser.parse_args(["doctor", "--cache-dir", str(tmp_path), "--json"])
    assert doctor_cli.dispatch(args) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["cache"]["status"] == "available"
    assert str(tmp_path) not in output
    assert doctor_cli.dispatch(parser.parse_args(["doctor"])) == 0
    assert "Cache  missing" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_local_snapshot(tmp_path):
    before = set(sys.modules)
    report = doctor.diagnose(cache_dir=tmp_path)
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert report["packages"]["praxic"]["launchable"]
    assert report["python"]
    assert not ({"PySide6", "mcp", "pandas"} & (set(sys.modules) - before))
    assert not list(tmp_path.iterdir())


def test_remapped_gpu_does_not_show_unassigned_model(isolated, monkeypatch):
    monkeypatch.setenv("SLURM_JOB_GPUS", "3")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(doctor, "_inventory", lambda: {
        "0": ("GPU-a", {"model": "unassigned", "memory_bytes": 100}),
    })
    assert doctor._gpus()["devices"] == [{"model": None, "memory_bytes": None}]

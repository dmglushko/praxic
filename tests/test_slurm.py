"""Run rendered scripts with local substitutes for both Slurm commands."""

import argparse
import json
import os
import subprocess
from pathlib import Path

import pytest

from praxic import Cache, slurm_cli
from praxic.pool import pool_status
from praxic.slurm import render_slurm


SETTINGS = dict(script="example.py", work_dir="/shared", cache_dir="cache", run_id="trial",
                workers=4, cpus=2, mem="8G", time="02:00:00")


@pytest.mark.parametrize("key,value", [
    ("run_id", "../x"), ("run_id", "-x"), ("account", "a;id"), ("partition", "p\n#SBATCH --exclusive"),
    ("partition", "--help"), ("account", ""), ("mem", "0G"), ("mem", "1G --wrap=x"),
    ("time", "0"), ("time", "1:60:00"), ("time", "2$(id)"), ("cpus", True),
    ("workers", 0), ("gpus", -1), ("cpus", 1.5), ("cache_dir", "a\nb"),
    ("work_dir", "."), ("script", "a\x00b"), ("python", "-c"),
])
def test_bad_options(key, value):
    with pytest.raises(ValueError):
        render_slurm(**{**SETTINGS, key: value})


def test_pure_render():
    files = render_slurm(**SETTINGS)
    assert files == render_slurm(**SETTINGS)
    assert "--gpus=" not in files["launch.sh"]
    assert "--account" not in files["launch.sh"]
    assert "--partition" not in files["launch.sh"]


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    root = tmp_path / "work ' $(touch injected)"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setenv("PRAXIC_POOL_NODE_LOCAL", "")
    monkeypatch.setenv("PRAXIC_POOL_POLL_S", "0.05")
    for name, body in {
        "srun": '[[ $1 == --cpus-per-task=2 ]]; export SLURM_CPUS_PER_TASK=2; shift; exec "$@"',
        "sbatch": r"""
printf '%s\n' "$*" >> calls
if [[ " $* " == *" ./worker.sh "* ]]; then
    echo "${REPLY-123;cluster}"
    exit "${ARRAY_RC-0}"
fi
echo 456
exit "${COLLECT_RC-0}"
""",
    }.items():
        path = tmp_path / name
        path.write_text("#!/bin/bash\nset -eu\n" + body)
        path.chmod(0o700)
    script = root / "experiment ' $(touch injected).py"
    script.write_text("print('pool-class c0-worker|2|worker|2|8G|1')\n")
    return script, root / "job ' $(touch injected)", root / "cache ' $(touch injected)"


def render(cluster, *extra):
    script, out, cache = cluster
    parser = argparse.ArgumentParser()
    slurm_cli.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["slurm", "render", script.name, "--out", out.name, "--cache-dir", cache.name,
                              "--run-id", "trial", "--workers", "4", "--cpus", "2", "--mem", "8G",
                              "--time", "02:00:00", *extra])
    assert slurm_cli.dispatch(args) == 0
    for name in ("launch.sh", "worker.sh", "collect.sh"):
        subprocess.run(["bash", "-n", out / name], check=True)
    return out


def launch(out, *args, ok=True):
    result = subprocess.run([out / "launch.sh", *args], cwd=out.parent.parent, text=True,
                            capture_output=True, timeout=30)
    assert (result.returncode == 0) == ok, (result.stdout, result.stderr)
    return result.stdout


def test_submit_and_recover(cluster):
    out = render(cluster, "--account", "test.name", "--partition", "worker", "--gpus", "1")
    launch(out, ok=False)
    assert not (out / "calls").exists()
    assert "Collection job 456" in launch(out, "submit")
    worker, collect = (out / "calls").read_text().splitlines()
    for line in (worker, collect):
        for flag in ("--parsable", "--account=test.name", "--partition=worker", "--time=02:00:00", "--mem=8G"):
            assert flag in line.split()
    assert "--cpus-per-task=2 --gpus=1 --array=1-2 ./worker.sh" in worker
    assert "--dependency=afterok:123 " in collect and "--gpus" not in collect
    launch(out, "resume")
    launch(out, "collect")
    calls = (out / "calls").read_text().splitlines()
    assert calls[2:4] == [worker, collect]
    assert len(calls) == 5 and "--dependency" not in calls[-1]
    assert not list(out.parent.parent.rglob("injected"))


@pytest.mark.parametrize("key,value,expected", [
    ("REPLY", "123;bad;id", 1), ("REPLY", "123\n456", 1), ("REPLY", "$(touch injected)", 1),
    ("ARRAY_RC", "1", 1), ("COLLECT_RC", "1", 2),
])
def test_submission_failure(cluster, monkeypatch, key, value, expected):
    out = render(cluster)
    monkeypatch.setenv(key, value)
    launch(out, "submit", ok=False)
    assert len((out / "calls").read_text().splitlines()) == expected
    assert not (out / "injected").exists()


@pytest.mark.parametrize("source", ["raise SystemExit(1)", "print('pool-class x|5')",
                                    "print('pool-class x|1+$(touch injected)')"])
def test_failed_plan_never_submits(cluster, source):
    cluster[0].write_text(source)
    out = render(cluster)
    launch(out, "submit", ok=False)
    assert not (out / "calls").exists()
    assert not (out / "injected").exists()


def test_refuse_overwrite(cluster):
    with pytest.raises(ValueError):
        render(cluster, "--partition", "bad name")
    assert not cluster[1].exists()
    out = render(cluster)
    (out / "worker.sh").write_text("edited")
    with pytest.raises(ValueError, match="overwrite"):
        render(cluster)
    assert (out / "worker.sh").read_text() == "edited"


def test_local_pool(cluster, monkeypatch):
    script, out, cache = cluster
    script.write_text("""
from praxic import experiment_main, python_stage, load_value

@python_stage
def tiny(inputs):
    return 42

def experiment(run):
    result = tiny(run)
    if not run.dry_run:
        return {"value": load_value(result)}

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
""")
    render(cluster)
    monkeypatch.setenv("ARRAY_RC", "1")
    launch(out, "submit", ok=False)
    monkeypatch.delenv("ARRAY_RC")
    assert "Worker array 123" in launch(out, "resume")
    assert "--array=1-1 " in (out / "calls").read_text()
    subprocess.run([out / "worker.sh"], check=True, timeout=40)
    assert pool_status(Cache(cache), "trial")["complete"]
    assert "pool trial: complete" in launch(out, "status")
    subprocess.run([out / "collect.sh", out / "results"], check=True, timeout=30)
    assert len(json.loads((out / "results/report.json").read_text())["branches"]) == 1
    assert not list(out.parent.parent.rglob("injected"))

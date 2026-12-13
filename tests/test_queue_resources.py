"""Cross-process probes for shared local queue reservations."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from praxic.queue import plan_queue, queue_status, request_queue_control, run_queue
from praxic.queue_resources import open_pool, pool_status, reserve

CLI = [sys.executable, "-m", "praxic", "queue"]
TWO_CPUS = pytest.mark.skipif(len(os.sched_getaffinity(0)) < 2, reason="needs two allowed CPUs")
SCRIPT = """
import json, os, signal, sys, time
from pathlib import Path

out = Path(sys.argv[sys.argv.index("--out") + 1])
out.mkdir()
root = out.parents[3]
if root.name == "retry" and out.parent.name == "1":
    sys.exit(7)
if root.name == "slow":
    def stopping(*args):
        (root / "stopping").touch()
    signal.signal(signal.SIGTERM, stopping)
(root / "probe").write_text(json.dumps([sorted(os.sched_getaffinity(0)), os.environ["CUDA_VISIBLE_DEVICES"]]))
(root / "pids").write_text(json.dumps([os.getpid(), os.getppid()]))
(root / "ready").touch()
deadline = time.monotonic() + 30
while not (root / "release").exists():
    assert time.monotonic() < deadline
    time.sleep(.01)
"""


def until(predicate):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    pytest.fail(f"condition timed out: {predicate}")


def waiting(out, resource):
    until(lambda: (out / "status.json").exists() and
          queue_status(out)["jobs"][0]["reason"] == f"waiting for resource pool: {resource}")
    assert queue_status(out)["jobs"][0]["attempts"] == 0


def finish(proc, code=0):
    stdout, stderr = proc.communicate(timeout=15)
    assert proc.returncode == code, (stdout, stderr)
    return json.loads(stdout)


def cli(*args, code=0):
    return finish(subprocess.Popen([*CLI, *args, "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE), code)


@pytest.fixture
def plans(tmp_path, monkeypatch):
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    for key in list(os.environ):
        if key.startswith("SLURM_") or key == "CUDA_VISIBLE_DEVICES":
            monkeypatch.delenv(key)
    (tmp_path / "job.py").write_text(SCRIPT)

    def write(name, cores=1, gpu_ids=("A", "B"), mb=10, extra_jobs=(), **job):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(dict(version=1, limits=dict(cores=cores, memory_mb=mb, gpu_ids=gpu_ids),
                                        jobs=[dict(id="probe", script="job.py", **job), *extra_jobs])))
        return path

    return write


@pytest.fixture
def start(tmp_path, plans):
    processes = []

    def launch(name, **kwargs):
        out = tmp_path / name
        proc = subprocess.Popen([*CLI, "run", plans(name, **kwargs), "--out", out,
                                 "--resource-pool", tmp_path / "pool", "--json"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        processes.append((out, proc))
        return out, proc

    try:
        yield launch
    finally:
        for out, proc in processes:
            if out.exists():
                (out / "release").touch()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate(timeout=5)


@TWO_CPUS
def test_parallel_masks_and_read_only_inspection(start, tmp_path):
    pool = tmp_path / "pool"
    assert "error" in cli("resources", pool, code=2)
    assert not pool.exists()
    runs = [start(name, cores=2, gpus=1, memory_mb=5) for name in ("left", "right")]
    until(lambda: all((out / "ready").exists() for out, _ in runs))
    before = {p: p.stat().st_mtime_ns for p in pool.iterdir()}
    data = cli("resources", pool)
    assert before == {p: p.stat().st_mtime_ns for p in pool.iterdir()}
    assert data == pool_status(pool)
    assert data["available"] == dict(cpu_ids=[], gpu_ids=[], memory_mb=0)
    assert data["capacity"] == dict(cpu_ids=sorted(os.sched_getaffinity(0))[:2], gpu_ids=["A", "B"], memory_mb=10)
    assert len(data["allocations"]) == 2
    assert {item["out"] for item in data["allocations"]} == {str(out) for out, _ in runs}
    assert [item["cpu_ids"][0] for item in data["allocations"]] == data["capacity"]["cpu_ids"]
    assert {item["gpu_ids"][0] for item in data["allocations"]} == {"A", "B"}
    for item in data["allocations"]:
        cpus, gpu = json.loads((Path(item["out"]) / "probe").read_text())
        assert item == dict(out=item["out"], id="probe", attempt=1, cpu_ids=cpus, gpu_ids=[gpu], memory_mb=5)
    for out, proc in runs:
        (out / "release").touch()
        assert finish(proc)["resource_pool"] == str(pool)
    assert pool_status(pool)["allocations"] == []


@TWO_CPUS
@pytest.mark.parametrize("resource,request_args", [("memory_mb", dict(memory_mb=6)), ("gpus", dict(gpus=2))])
def test_wait_pause_continue(start, tmp_path, resource, request_args):
    out, first = start("first", cores=2, **request_args)
    until(lambda: (out / "ready").exists())
    other, second = start("other", cores=2, **request_args)
    waiting(other, resource)
    request_queue_control(other, "pause")
    until(lambda: queue_status(other)["state"] == "paused")
    (out / "release").touch()
    finish(first)
    assert not pool_status(tmp_path / "pool")["allocations"]
    assert queue_status(other)["jobs"][0]["attempts"] == 0
    request_queue_control(other, "continue")
    until(lambda: (other / "ready").exists())
    (other / "release").touch()
    finish(second)


@pytest.mark.parametrize("victims", ["controller", "supervisor", "both"])
def test_job_keeps_lease_until_exit_after_crash(start, tmp_path, victims):
    out, first = start("first")
    until(lambda: (out / "ready").exists())
    job, supervisor = json.loads((out / "pids").read_text())
    if victims in ("controller", "both"):
        first.kill()
        assert first.wait(timeout=5) == -signal.SIGKILL
    if victims in ("supervisor", "both"):
        os.kill(supervisor, signal.SIGKILL)
        if victims == "supervisor":
            assert finish(first, 1)["jobs"][0]["returncode"] == -signal.SIGKILL
    other, second = start("other")
    waiting(other, "cores")
    os.kill(job, 0)
    assert pool_status(tmp_path / "pool")["allocations"][0]["out"] == str(out)
    assert not (other / "ready").exists()
    (out / "release").touch()
    until(lambda: (other / "ready").exists())
    (other / "release").touch()
    finish(second)
    assert not pool_status(tmp_path / "pool")["allocations"]


def test_supervisor_failure_holds_retry_until_orphan_exits(start, tmp_path):
    out, first = start("first", retries=1)
    until(lambda: (out / "ready").exists())
    job, supervisor = json.loads((out / "pids").read_text())
    os.kill(supervisor, signal.SIGKILL)
    until(lambda: queue_status(out)["jobs"][0]["reason"] == "waiting for resource pool: cores")
    assert queue_status(out)["jobs"][0]["attempts"] == 1
    assert pool_status(tmp_path / "pool")["allocations"][0]["attempt"] == 1
    os.kill(job, signal.SIGKILL)
    until(lambda: (out / "jobs/probe/2/run").exists())
    assert pool_status(tmp_path / "pool")["allocations"][0]["attempt"] == 2
    (out / "release").touch()
    assert finish(first)["jobs"][0]["attempts"] == 2


def test_cancel_waiter_and_terminating_attempt(start, tmp_path):
    out, first = start("slow")
    until(lambda: (out / "ready").exists())
    other, second = start("other")
    waiting(other, "cores")
    request_queue_control(other, "cancel")
    assert finish(second, 1)["jobs"][0]["attempts"] == 0
    request_queue_control(out, "cancel")
    until(lambda: (out / "stopping").exists())
    assert pool_status(tmp_path / "pool")["allocations"][0]["out"] == str(out)
    assert finish(first, 1)["state"] == "cancelled"
    assert not pool_status(tmp_path / "pool")["allocations"]


def test_backoff_releases_slot(start, tmp_path):
    out, proc = start("retry", retries=1, retry_backoff_s=30)
    until(lambda: (out / "status.json").exists() and "retry_at" in queue_status(out)["jobs"][0])
    assert not pool_status(tmp_path / "pool")["allocations"]
    other, second = start("other")
    until(lambda: (other / "ready").exists())
    (other / "release").touch()
    finish(second)
    request_queue_control(out, "cancel")
    assert finish(proc, 1)["jobs"][0]["attempts"] == 1


def test_pool_damage_keeps_running_jobs_and_allows_resume(start, tmp_path):
    other = tmp_path / "next.py"
    other.write_text('import sys, pathlib\npathlib.Path(sys.argv[sys.argv.index("--out")+1]).mkdir()\n')
    out, proc = start("first", extra_jobs=[dict(id="next", script="next.py")])
    until(lambda: (out / "ready").exists())
    pool = tmp_path / "pool"
    note = pool / "notes.txt"
    note.write_text("foreign")
    until(lambda: queue_status(out)["jobs"][1]["state"] == "failed")
    assert queue_status(out)["jobs"][0]["state"] == "running"
    (out / "release").touch()
    first, second = finish(proc, 1)["jobs"]
    assert first["state"] == "succeeded"
    assert second["attempts"] == 0 and "resource pool unavailable" in second["reason"]
    assert note.read_text() == "foreign"
    note.unlink()
    again = run_queue(tmp_path / "first.json", tmp_path / "recovered", resume_from=out, resource_pool=pool)
    assert again["state"] == "succeeded"
    assert [j["attempts"] for j in again["jobs"]] == [0, 1]


def test_pool_shortage_changes_do_not_grow_history(monkeypatch, plans, tmp_path):
    from contextlib import contextmanager

    path = plans("first")
    (tmp_path / "job.py").write_text("pass")
    shortages = iter(["cores", "memory_mb"] * 5)

    @contextmanager
    def changing(pool, capacity, root, job, free):
        shortage = next(shortages, None)
        if shortage:
            yield free, [shortage], None
        else:
            with reserve(pool, capacity, root, job, free) as actual:
                yield actual

    monkeypatch.setattr("praxic.queue.reserve", changing)
    status = run_queue(path, tmp_path / "out", resource_pool=tmp_path / "pool")
    assert status["state"] == "succeeded"
    assert [event["state"] for event in status["events"]] == ["pending", "running", "succeeded"]


def test_planning_binds_pool_but_never_creates_it(tmp_path, plans, monkeypatch):
    from praxic import QueueDraft, pool_status as public_status

    path = plans("first")
    monkeypatch.chdir(tmp_path)
    base = plan_queue(path)
    pool = tmp_path / "shared pool"
    different = tmp_path / "different"
    preview = cli("plan", path, "--resource-pool", "shared pool")
    assert public_status is pool_status
    assert "resource_pool" not in base and preview["resource_pool"] == str(pool)
    assert preview["cpu_ids"] == sorted(os.sched_getaffinity(0))[:1]
    assert preview == QueueDraft.open(path).validate(resource_pool=pool) == plan_queue(path, resource_pool=pool)
    assert base["fingerprint"] == preview["fingerprint"]
    assert base["confirmation_sha256"] != preview["confirmation_sha256"]
    out = tmp_path / "out"
    for chosen in (different, None):
        with pytest.raises(ValueError, match="confirmation"):
            run_queue(path, out, resource_pool=chosen, expected_plan=preview["confirmation_sha256"])
    assert not pool.exists() and not different.exists() and not out.exists()


def test_machine_pool_is_local_and_changes_invalidate_confirmation(tmp_path, plans, monkeypatch):
    from praxic import load_config, new_config, save_config

    path = plans("first")
    (tmp_path / "job.py").write_text("pass")
    machine = tmp_path / "local-settings.json"
    monkeypatch.delenv("PRAXIC_NO_CONFIG")
    monkeypatch.setenv("HOME", str(tmp_path))
    initial = plan_queue(path)
    revision = save_config(machine, {**new_config("machine"), "machine": {"resource_pool": "~/pool"}})
    monkeypatch.setenv("PRAXIC_MACHINE_CONFIG", str(machine))
    planned = plan_queue(path)
    assert planned["resource_pool"] == str(tmp_path / "pool")
    assert planned["fingerprint"] == initial["fingerprint"]
    assert "machine" not in load_config().portable()
    assert "resource_pool" not in json.loads(path.read_bytes())
    new = tmp_path / "other"
    save_config(machine, {**new_config("machine"), "machine": {"resource_pool": str(new)}},
                expected_sha256=revision)
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="confirmation"):
        run_queue(path, out, expected_plan=planned["confirmation_sha256"])
    assert not new.exists() and not out.exists()
    result = run_queue(path, out, resource_pool=tmp_path / "pool", expected_plan=planned["confirmation_sha256"])
    assert result["state"] == "succeeded" and not new.exists()
    assert result["resource_pool"] == planned["resource_pool"]
    assert run_queue(path, tmp_path / "again", resume_from=out)["resource_pool"] == str(new)


def test_portable_documents_cannot_select_a_pool(tmp_path, plans):
    from praxic import new_config, validate_config

    path = plans("first")
    path.write_text(json.dumps({**json.loads(path.read_bytes()), "resource_pool": "/foreign"}))
    with pytest.raises(ValueError, match="unknown fields"):
        plan_queue(path)
    with pytest.raises(ValueError, match="Machine settings"):
        validate_config({**new_config(), "machine": {"resource_pool": "/foreign"}})


def test_confirmation_resume_and_mismatch(start, plans, tmp_path):
    pool = tmp_path / "pool"
    path = plans("first")
    with pytest.raises(ValueError, match="confirmation"):
        run_queue(path, tmp_path / "bad", expected_plan="wrong", resource_pool=pool)
    assert not pool.exists()
    out, proc = start("first")
    until(lambda: (out / "ready").exists())
    (out / "release").touch()
    finish(proc)
    for kwargs in (dict(mb=9), dict(gpu_ids=["B", "A"])):
        error = cli("run", plans("different", **kwargs), "--out", tmp_path / "bad", "--resource-pool", pool, code=2)
        assert "capacity mismatch" in error["error"]
        assert not (tmp_path / "bad").exists()
    result = run_queue(path, tmp_path / "next", resume_from=out, resource_pool=pool,
                       expected_plan=plan_queue(path, resource_pool=pool)["confirmation_sha256"])
    assert result["jobs"][0]["reason"] == "reused previous success"
    assert not pool_status(pool)["allocations"]


def test_launch_failure_releases_lease(plans, tmp_path, monkeypatch):
    pool = tmp_path / "pool"

    def fail(job, directory, lease):
        assert lease is not None
        assert pool_status(pool)["allocations"][0]["id"] == job["id"]
        raise OSError("synthetic launch failure")

    monkeypatch.setattr("praxic.queue._launch", fail)
    result = run_queue(plans("first"), tmp_path / "out", resource_pool=pool)
    assert result["jobs"][0]["reason"] == "launch error: synthetic launch failure"
    assert not pool_status(pool)["allocations"]


def test_timeout_releases_lease(start, tmp_path):
    out, first = start("first", timeout_s=2)
    until(lambda: (out / "ready").exists())
    assert finish(first, 1)["jobs"][0]["reason"] == "timeout"
    assert not pool_status(tmp_path / "pool")["allocations"]


@TWO_CPUS
def test_same_core_count_different_mask(start, plans, tmp_path):
    out, first = start("first")
    until(lambda: (out / "ready").exists())
    cpu = sorted(os.sched_getaffinity(0))[1]
    result = subprocess.run(["taskset", "-c", str(cpu), *CLI, "run", plans("other"),
                             "--out", tmp_path / "other", "--resource-pool", tmp_path / "pool", "--json"],
                            capture_output=True, timeout=10)
    assert result.returncode == 2
    assert "capacity mismatch" in json.loads(result.stdout)["error"]
    (out / "release").touch()
    finish(first)


def _capacity():
    return dict(cpu_ids=[min(os.sched_getaffinity(0))], gpu_ids=["A", "B"], memory_mb=10)


def _reservation(pool, tmp_path):
    job = dict(id="probe", attempts=0, cores=1, gpus=0, memory_mb=0)
    return reserve(pool, _capacity(), tmp_path / "out", job, _capacity())


@pytest.mark.parametrize("filename", ["notes", "capacity.json", "cpu-{cpu}.lease"])
def test_unowned_contents_never_modified(tmp_path, plans, filename):
    directory = tmp_path / "pool"
    directory.mkdir()
    existing = directory / filename.format(cpu=min(os.sched_getaffinity(0)))
    existing.write_bytes(b"important unrelated data")
    existing.chmod(0o600)
    before = existing.stat()
    with pytest.raises(ValueError):
        run_queue(plans("first"), tmp_path / "out", resource_pool=directory)
    assert list(directory.iterdir()) == [existing]
    assert existing.read_bytes() == b"important unrelated data"
    assert existing.stat().st_ctime_ns == before.st_ctime_ns
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("target", ["metadata", "lease"])
@pytest.mark.parametrize("kind", ["symlink", "dangling", "hardlink", "fifo", "unrelated", "copy", "permissions"])
def test_unsafe_pool_file_refused_on_open_inspect_and_admission(tmp_path, plans, target, kind):
    directory = tmp_path / "pool"
    pool = open_pool(directory, _capacity())
    with _reservation(pool, tmp_path):
        pass
    file = directory / "capacity.json" if target == "metadata" else next(directory.glob("*.lease"))
    original = tmp_path / "original"
    file.rename(original)
    if kind == "symlink":
        file.symlink_to(original)
    elif kind == "dangling":
        file.symlink_to(tmp_path / "missing")
    elif kind == "hardlink":
        file.hardlink_to(original)
    elif kind == "fifo":
        os.mkfifo(file, 0o600)
    elif kind == "permissions":
        original.rename(file)
        file.chmod(0o666)
    else:
        file.write_bytes(original.read_bytes() if kind == "copy" else b"my data")
        file.chmod(0o600)
    before = {p: p.lstat().st_ctime_ns for p in tmp_path.rglob("*")}
    with pytest.raises(ValueError):
        pool_status(directory)
    with pytest.raises(ValueError), _reservation(pool, tmp_path):
        pytest.fail("unsafe lease granted")
    with pytest.raises(ValueError):
        run_queue(plans("first"), tmp_path / "out", resource_pool=directory)
    assert all(p.lstat().st_ctime_ns == stamp for p, stamp in before.items())
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "missing").exists()


def test_extra_file_and_swapped_directory_rejected(tmp_path):
    directory = tmp_path / "pool"
    pool = open_pool(directory, _capacity())
    extra = directory / "notes"
    extra.write_text("keep me")
    with pytest.raises(ValueError, match="unrelated"):
        open_pool(directory, _capacity())
    with pytest.raises(ValueError, match="unrelated"):
        pool_status(directory)
    assert extra.read_text() == "keep me"
    directory.rename(tmp_path / "previous")
    open_pool(directory, _capacity())
    with pytest.raises(ValueError, match="changed"), _reservation(pool, tmp_path):
        pytest.fail("swapped pool used")
    assert pool_status(directory)["allocations"] == []


@pytest.mark.parametrize("pool,out", [
    ("out", "out"), ("out/pool", "out"), ("pool", "pool/out"), ("pool", "link/out"),
    ("cache", "out"), ("cache/pool", "out"), ("link", "out"), ("link/nested", "out"),
    ("other/../pool", "out"), ("pool", "pool/sub/../../out"),
])
def test_pool_path_overlap_and_symlinks_fail_before_creation(tmp_path, plans, pool, out):
    (tmp_path / "link").symlink_to(tmp_path / "pool")
    with pytest.raises((OSError, ValueError)):
        run_queue(plans("first"), tmp_path / out, resource_pool=tmp_path / pool)
    for name in ("pool", "cache", "out", "other"):
        assert not (tmp_path / name).exists()


def test_alias_and_existing_output_never_create_pool(tmp_path, plans):
    pool = tmp_path / "pool"
    plan = plans("first")
    with pytest.raises(ValueError, match="separate"):
        run_queue(plan, pool / "out", resource_pool="/" + str(pool))
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(FileExistsError):
        run_queue(plan, out, resource_pool=pool)
    assert not pool.exists() and not list(out.iterdir())


def test_directory_ownership_and_nesting(tmp_path, monkeypatch):
    directory = tmp_path / "pool"
    directory.mkdir()
    directory.chmod(0o777)
    with pytest.raises(ValueError, match="owned"):
        open_pool(directory, _capacity())
    directory.chmod(0o700)
    with monkeypatch.context() as patch:
        patch.setattr(os, "geteuid", lambda: 1234567)
        with pytest.raises(ValueError):
            open_pool(directory, _capacity())
    assert not list(directory.iterdir())
    open_pool(directory, _capacity())
    with pytest.raises(ValueError):
        open_pool(directory / "second", _capacity())
    assert not (directory / "second").exists()
    assert pool_status(directory)["available"] == _capacity()


def test_interrupted_publication_leaves_no_partial_record(tmp_path, monkeypatch):
    directory = tmp_path / "pool"
    pool = open_pool(directory, _capacity())
    with _reservation(pool, tmp_path):
        pass

    def interrupt(*args, **kwargs):
        raise OSError("publication interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupt)
        with pytest.raises(OSError, match="publication interrupted"), _reservation(pool, tmp_path):
            pytest.fail("unpublished lease granted")
    assert pool_status(directory)["allocations"] == []
    with _reservation(pool, tmp_path):
        assert len(pool_status(directory)["allocations"]) == 1

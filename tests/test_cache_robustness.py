"""Cache behavior when things go wrong: failed and interrupted stages, damaged records and
objects, inputs that change mid-run, abandoned locks, several processes sharing one cache, and the
cache's environment configuration (`PRAXIC_CACHE_*`)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import Artifact, Cache, RunContext, run_experiment
from stagekit import (
    HOLD_LOCK,
    RUN_PIPELINE,
    StageKit,
    child_env,
    make_writable,
    pid_is_gone,
    setup_kit,
    statuses,
    wait_until,
)


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)


def _gen_down(kit: StageKit, **gen_settings):
    gen, down = kit.stage("gen"), kit.stage("down")

    def pipe(run: RunContext) -> dict[str, Artifact]:
        g = run.run_stage(gen, settings={"tag": "g", **gen_settings})
        return {"gen": g, "down": run.run_stage(down, inputs={"inp": g}, settings={"tag": "down"})}

    return pipe


def _assert_empty(cache: Cache) -> None:
    st = cache.stats()
    assert (st.object_count, st.request_count) == (0, 0)


# ------------------------------------------------------------------------------ failed stages


def test_failed_stage_publishes_nothing_and_runs_again(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    report = run_experiment(lambda run: run.run_stage(gen, settings={"tag": "x", "fail": True}),
                            cache=cache, continue_on_error=True)
    assert report.branches[0].error is not None
    _assert_empty(cache)  # the partial output it wrote never reached the object store
    StageKit.assert_no_leftovers(cache)

    with pytest.raises(RuntimeError, match="failing on purpose"):
        run_experiment(lambda run: run.run_stage(gen, settings={"tag": "x", "fail": True}), cache=cache)
    _assert_empty(cache)

    ok = run_experiment(lambda run: run.run_stage(gen, settings={"tag": "x"}), cache=cache)
    assert statuses(ok) == [["MISS"]]
    assert ok.branches[0].stages[0].outputs["out"].path.read_text() == "x"


def test_missing_declared_output_fails_the_stage(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    report = run_experiment(lambda run: run.run_stage(gen, settings={"tag": "x", "skip_out": True}),
                            cache=cache, continue_on_error=True)
    assert report.branches[0].error is not None
    _assert_empty(cache)
    StageKit.assert_no_leftovers(cache)


def test_failure_downstream_keeps_the_upstream_entry(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen, bad = kit.stage("gen"), kit.stage("bad")

    def pipe_for(fail: bool):
        def pipe(run: RunContext) -> Artifact:
            g = run.run_stage(gen, settings={"tag": "g"})
            return run.run_stage(bad, inputs={"inp": g}, settings={"tag": "b", "fail": fail})

        return pipe

    r1 = run_experiment(pipe_for(True), cache=cache, continue_on_error=True)
    assert r1.branches[0].error is not None
    assert cache.stats().request_count == 1
    r2 = run_experiment(pipe_for(False), cache=cache)
    assert statuses(r2) == [["HIT", "MISS"]]
    assert kit.tags("gen") == ["g"]


def test_input_changed_while_running_is_not_published(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    data = kit.root / "input.txt"
    data.write_text("v1\n")
    report = run_experiment(
        lambda run: run.run_stage(gen, inputs={"inp": data}, settings={"tag": "x", "mutate_in": True}),
        cache=cache, continue_on_error=True,
    )
    error = report.branches[0].error
    assert error is not None and "changed while" in error
    _assert_empty(cache)
    StageKit.assert_no_leftovers(cache)

    ok = run_experiment(lambda run: run.run_stage(gen, inputs={"inp": data}, settings={"tag": "x"}), cache=cache)
    assert statuses(ok) == [["MISS"]]
    assert ok.branches[0].stages[0].outputs["out"].path.read_text() == "v1\ndrift\n>x"


# ------------------------------------------------------------------------------ damaged entries


def _corrupt_record(path: Path, how: str) -> None:
    record = json.loads(path.read_text())
    if how == "garbage":
        path.write_bytes(b"\x00\xffnot json")
    elif how == "truncated":
        text = path.read_text()
        path.write_text(text[: len(text) // 2])
    elif how == "not_a_dict":
        path.write_text("[]")
    elif how == "no_outputs":
        record.pop("outputs")
        path.write_text(json.dumps(record))
    elif how == "bad_content_id":
        record["outputs"]["out"]["content_id"] = "../../etc/passwd"
        path.write_text(json.dumps(record))
    elif how == "bad_extension":
        record["outputs"]["out"]["ext"] = "/../x"
        path.write_text(json.dumps(record))
    elif how == "wrong_size":
        record["outputs"]["out"]["size_bytes"] += 7
        path.write_text(json.dumps(record))
    elif how == "negative_size":
        record["outputs"]["out"]["size_bytes"] = -1
        path.write_text(json.dumps(record))
    else:
        raise AssertionError(how)


@pytest.mark.parametrize(
    "how",
    ["garbage", "truncated", "not_a_dict", "no_outputs", "bad_content_id", "bad_extension", "wrong_size",
     "negative_size"],
)
def test_damaged_request_record_is_a_miss_and_gets_replaced(kit: StageKit, how: str) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "x"})
    key = run_experiment(pipe, cache=cache).branches[0].stages[0].request_key
    record_path = cache.requests_dir / f"{key}.json"
    _corrupt_record(record_path, how)

    again = run_experiment(pipe, cache=cache)
    assert statuses(again) == [["MISS"]]
    assert again.branches[0].stages[0].outputs["out"].path.read_text() == "x"
    assert json.loads(record_path.read_text())["outputs"]["out"]["size_bytes"] == 1  # a valid record again
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]
    assert len(kit.runs("gen")) == 2


@pytest.mark.parametrize("how", ["delete", "truncate", "grow"])
def test_damaged_object_is_a_miss_and_is_restored(kit: StageKit, how: str) -> None:
    cache = Cache(kit.root / "cache")
    pipe = _gen_down(kit, payload="payload bytes")
    first = run_experiment(pipe, cache=cache)
    obj = first.branches[0].outputs["gen"].path
    if how == "delete":
        obj.unlink()
    else:
        make_writable(obj)
        obj.write_text("pay" if how == "truncate" else "payload bytes and more")

    again = run_experiment(pipe, cache=cache)
    # The upstream stage runs again and rewrites the same bytes; the downstream entry is intact.
    assert statuses(again) == [["MISS", "HIT"]]
    assert obj.read_text() == "payload bytes"
    assert cache.hash_file(obj) == first.branches[0].stages[0].content_ids["out"]
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT", "HIT"]]


def test_same_size_damage_needs_verify_hashes(kit: StageKit) -> None:
    root = kit.root / "cache"
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "abc"})
    obj = run_experiment(pipe, cache=Cache(root)).branches[0].stages[0].outputs["out"].path
    make_writable(obj)
    obj.write_text("xyz")  # same size, other bytes

    # By default a hit checks the recorded size only (cheap); full verification is opt-in.
    assert statuses(run_experiment(pipe, cache=Cache(root))) == [["HIT"]]
    verified = run_experiment(pipe, cache=Cache(root, verify_hashes=True))
    assert statuses(verified) == [["MISS"]]
    assert obj.read_text() == "abc"


# ------------------------------------------------------------------------------ eviction


def test_lru_eviction_keeps_the_cache_under_its_cap(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache", max_bytes=2048)
    gen = kit.stage("gen")

    def make(tag: str):
        return lambda run: run.run_stage(gen, settings={"tag": tag, "payload": tag * 1000})

    for tag in ("A", "B", "C"):
        assert statuses(run_experiment(make(tag), cache=cache)) == [["MISS"]]
        time.sleep(0.05)
    st = cache.stats()
    assert st.object_bytes <= 2048 and st.object_count == 2
    # The least recently used entry is gone; the newer ones still hit.
    assert statuses(run_experiment(make("C"), cache=cache)) == [["HIT"]]
    assert statuses(run_experiment(make("A"), cache=cache)) == [["MISS"]]


# ------------------------------------------------------------------------------ interrupts


def _start_runner(kit: StageKit, cache_root: Path, *, tag: str, sleep: float,
                  lock_mode: str | None = None) -> subprocess.Popen[str]:
    kit.program("gen")
    kit.program("down")
    args = [sys.executable, str(RUN_PIPELINE), "--cache", str(cache_root), "--bin-dir", str(kit.bin_dir),
            "--tag", tag, "--sleep", str(sleep)]
    if lock_mode:
        args += ["--lock-mode", lock_mode]
    return subprocess.Popen(args, env=child_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)


def _finish(proc: subprocess.Popen[str], timeout: float = 60) -> tuple[int, str, str]:
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        raise AssertionError(f"runner did not finish:\n{err[-3000:]}")
    return proc.returncode, out, err


def _kill_started_stages(kit: StageKit) -> None:
    for rec in kit.starts():
        try:
            os.kill(rec["pid"], signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def test_sigterm_while_a_stage_runs_cleans_up(kit: StageKit) -> None:
    cache_root = kit.root / "cache"
    proc = _start_runner(kit, cache_root, tag="t", sleep=60)
    try:
        assert wait_until(lambda: len(kit.starts("gen")) == 1), "the stage never started"
        proc.send_signal(signal.SIGTERM)
        code, _, err = _finish(proc)
    finally:
        _kill_started_stages(kit)
    assert code == 143, err[-3000:]
    stage_pid = kit.starts("gen")[0]["pid"]
    assert wait_until(lambda: pid_is_gone(stage_pid)), "the running stage survived the runner"
    cache = Cache(cache_root)
    _assert_empty(cache)
    StageKit.assert_no_leftovers(cache)

    report = run_experiment(_gen_down(kit), cache=cache)
    assert statuses(report) == [["MISS", "MISS"]]


def test_sigkill_leaves_state_the_next_run_recovers_from(kit: StageKit) -> None:
    cache_root = kit.root / "cache"
    proc = _start_runner(kit, cache_root, tag="t", sleep=60)
    try:
        assert wait_until(lambda: len(kit.starts("gen")) == 1), "the stage never started"
        os.killpg(proc.pid, signal.SIGKILL)  # no cleanup at all, like an out-of-memory kill
        _finish(proc)
    finally:
        _kill_started_stages(kit)
    cache = Cache(cache_root)
    _assert_empty(cache)  # nothing half-done was published

    gen, down = kit.stage("gen"), kit.stage("down")

    def pipe(run: RunContext) -> dict[str, Artifact]:
        g = run.run_stage(gen, settings={"tag": "t", "sleep": 0.0})
        return {"gen": g, "down": run.run_stage(down, inputs={"inp": g}, settings={"tag": "down"})}

    report = run_experiment(pipe, cache=cache)
    assert statuses(report) == [["MISS", "MISS"]]
    assert report.branches[0].outputs["down"].path.read_text() == "t>down"

    # The dead process's staging files are removed by a routine clean, and its lease protects
    # nothing any more.
    cache.clean()
    assert list(cache.tmp_dir.iterdir()) == []
    cache.clean(all_entries=True)
    assert cache.stats().object_count == 0


@pytest.mark.parametrize("lock_mode", ["flock", "lockfile"])
def test_lock_of_a_killed_process_is_recovered(kit: StageKit, lock_mode: str) -> None:
    root = kit.root / "cache"
    Cache(root, lock_mode=lock_mode)
    ready = kit.root / "locked"
    holder = subprocess.Popen([sys.executable, str(HOLD_LOCK), str(root), lock_mode, str(ready)],
                              env=child_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert wait_until(lambda: ready.exists() or holder.poll() is not None), "holder never took the lock"
        assert holder.poll() is None, holder.communicate()[1]
    finally:
        holder.kill()
        holder.communicate()

    # A lockfile left by a dead process on this host is reclaimed at once, not after the stale age.
    cache = Cache(root, lock_mode=lock_mode, lock_stale_s=120, lock_timeout_s=180)
    start = time.monotonic()
    report = run_experiment(_gen_down(kit), cache=cache)
    assert statuses(report) == [["MISS", "MISS"]]
    assert time.monotonic() - start < 30


# ------------------------------------------------------------------------------ concurrency


@pytest.mark.parametrize("lock_mode", ["flock", "lockfile"])
def test_concurrent_processes_publish_one_consistent_entry(kit: StageKit, lock_mode: str) -> None:
    cache_root = kit.root / "cache"
    Cache(cache_root, lock_mode=lock_mode)
    procs = [_start_runner(kit, cache_root, tag="shared", sleep=0.3, lock_mode=lock_mode) for _ in range(4)]
    results = []
    for proc in procs:
        code, out, err = _finish(proc)
        assert code == 0, err[-3000:]
        results.append(json.loads(out.strip().splitlines()[-1]))

    assert {tuple(r["request_keys"]) for r in results} == {tuple(results[0]["request_keys"])}
    assert {tuple(r["content_ids"]) for r in results} == {tuple(results[0]["content_ids"])}
    assert all(r["texts"] == ["shared", "shared>down"] for r in results)
    cache = Cache(cache_root)
    st = cache.stats()
    assert (st.request_count, st.object_count) == (2, 2)
    StageKit.assert_no_leftovers(cache)
    for name in StageKit.object_names(cache):
        assert cache.hash_file(cache.objects_dir / name) == name.split(".", 1)[0]
    assert 1 <= len(kit.runs("gen")) <= 4
    assert statuses(run_experiment(_gen_down(kit, sleep=0.3, tag="shared"), cache=cache)) == [["HIT", "HIT"]]


# ------------------------------------------------------------------------------ configuration


def test_environment_configures_new_caches(kit: StageKit, monkeypatch: pytest.MonkeyPatch) -> None:
    target = kit.root / "env_cache"
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(target))
    monkeypatch.setenv("PRAXIC_CACHE_MAX_GB", "0.5")
    monkeypatch.setenv("PRAXIC_CACHE_LOCK_MODE", "lockfile")
    cache = Cache()
    assert cache.root == target.resolve()
    assert cache.max_bytes == int(0.5 * 1024**3)
    assert cache.lock_mode == "lockfile"
    assert (target / "objects").is_dir() and (target / "requests").is_dir()


def test_lock_mode_is_fixed_when_the_cache_is_created(kit: StageKit, monkeypatch: pytest.MonkeyPatch) -> None:
    root = kit.root / "cache"
    assert Cache(root, lock_mode="lockfile").lock_mode == "lockfile"
    assert Cache(root).lock_mode == "lockfile"  # reopening adopts it
    with pytest.raises(ValueError):
        Cache(root, lock_mode="flock")
    monkeypatch.setenv("PRAXIC_CACHE_LOCK_MODE", "flock")
    with pytest.raises(ValueError):
        Cache(root)
    monkeypatch.delenv("PRAXIC_CACHE_LOCK_MODE")

    monkeypatch.setenv("SLURM_JOB_ID", "1")
    assert Cache(kit.root / "batch_cache").lock_mode == "lockfile"  # safe default inside a batch job
    monkeypatch.delenv("SLURM_JOB_ID")
    assert Cache(kit.root / "local_cache").lock_mode == "flock"


def test_invalid_cache_options_are_refused(kit: StageKit) -> None:
    with pytest.raises(ValueError):
        Cache(kit.root / "a", lock_mode="none", max_bytes=1024)
    with pytest.raises(ValueError):
        Cache(kit.root / "b", lock_timeout_s=10, lock_stale_s=10)
    with pytest.raises(ValueError):
        Cache(kit.root / "c", max_bytes=-1)
    with pytest.raises(ValueError):
        Cache(kit.root / "d", lock_mode="sometimes")


def test_lock_free_mode_still_shares_entries(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache", lock_mode="none")
    pipe = _gen_down(kit)
    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS", "MISS"]]
    assert statuses(run_experiment(pipe, cache=Cache(kit.root / "cache"))) == [["HIT", "HIT"]]
    StageKit.assert_no_leftovers(cache)

"""A cache hit must describe the requested bytes and command, including after an upgrade."""

from __future__ import annotations

import json
import os
import sys
from enum import Enum

import pytest

from praxic import Cache, CacheMissError, Stage, run_experiment
from praxic.cache import file_signature
from praxic.executor import LocalExecutor
from praxic.hashing import blake3_file, blake3_json
from praxic.pool import run_task_spec


def copy_stage():
    return Stage.from_cli("copy", binary="cp", input_flags={"source": ""}, output_flags={"out": ""})


def echo_stage(**options):
    return Stage.from_cli(
        "echo", binary=sys.executable, setting_flags={"n": "--n"}, track_shared_libs=False,
        extra_args=["-c", "import sys;open(sys.argv[-1],'w').write(sys.argv[2])"], **options,
    )


@pytest.mark.parametrize("warm", [False, True])
def test_external_handle_is_checked_before_lookup_or_execution(tmp_path, warm):
    cache = Cache(tmp_path / "cache", verify_hashes=warm)
    src = tmp_path / "input"
    src.write_text("A")
    handle = cache.raw_file(src)
    stage = copy_stage()
    if warm:
        cache.run(stage, inputs={"source": handle})
    src.write_text("B")
    with pytest.raises(ValueError, match="changed since"):
        cache.run(stage, inputs={"source": handle})
    with pytest.raises(ValueError, match="changed since"):
        run_experiment(lambda run: run.run_stage(stage, inputs={"source": [handle]}), cache=cache)
    assert cache.stats().request_count == int(warm)

    src.write_text("A")
    result = cache.run(stage, inputs={"source": src})
    assert result.cached == warm and result.path.read_text() == "A"
    assert cache.run(stage, inputs={"source": handle}).cached


def test_reject_unstable_hash_and_recheck_after_queueing(tmp_path, monkeypatch):
    cache = Cache(tmp_path / "cache")
    src = tmp_path / "input"
    src.write_text("A")

    def change_during_hash(path):
        digest = blake3_file(path)
        src.write_text("B")
        return digest

    with monkeypatch.context() as patch:
        patch.setattr("praxic.cache.blake3_file", change_during_hash)
        with pytest.raises(RuntimeError, match="changed while hashing"):
            cache.raw_file(src)
    assert cache.hash_file(src) == blake3_file(src)

    stage = copy_stage()
    build = stage.build_command

    def change_after_preparation(call):
        src.write_text("C")
        return build(call)

    stage.build_command = change_after_preparation
    with pytest.raises(RuntimeError, match="waiting to start"):
        run_experiment(lambda run: run.run_stage(stage, inputs={"source": src}), cache=cache, cores=2)
    assert cache.stats().request_count == 0


def test_downstream_stage_does_not_rehash_immutable_objects(tmp_path, monkeypatch):
    cache = Cache(tmp_path / "cache")
    upstream = cache.run(echo_stage(), settings={"n": "data"})

    def checked_hash(path):
        assert str(path) != str(upstream.path)
        return blake3_file(path)

    monkeypatch.setattr("praxic.cache.blake3_file", checked_hash)
    assert cache.run(copy_stage(), inputs={"source": upstream}).path.read_text() == "data"


def test_stolen_pool_task_checks_input_before_start(tmp_path):
    cache = Cache(tmp_path / "cache")
    cache.enter_pool("trial", "worker")
    src = tmp_path / "input"
    src.write_text("A")
    template = tmp_path / "template"
    template.mkdir()
    started = tmp_path / "started"
    spec = {
        "stage": "test", "template": str(template), "command": ["touch", str(started), str(template / "out")],
        "outputs": {"out": ["out", ".bin"]}, "slot": {"stage": "test"}, "tid": "task.w",
        "repeats": 1, "warmup": 0, "pre_signatures": [[str(src), list(file_signature(src))]],
    }
    src.write_text("B")
    with pytest.raises(RuntimeError, match="waiting to start"):
        run_task_spec(spec, cache=cache, engine=LocalExecutor(), cancel_token=None)
    assert not started.exists() and not list(cache.tmp_dir.iterdir())


@pytest.mark.parametrize("pooled", [False, True])
def test_swapped_record_misses_without_damaging_other_objects(tmp_path, pooled):
    cache = Cache(tmp_path / "cache", verify_hashes=True)
    stage = echo_stage()
    a, b = [cache.run(stage, settings={"n": n}) for n in ("A", "B")]
    record = cache.requests_dir / f"{a.request_key}.json"
    swapped = (cache.requests_dir / f"{b.request_key}.json").read_bytes()
    record.write_bytes(swapped)
    assert cache.probe(a.request_key) is None and record.read_bytes() == swapped
    if pooled:
        cache.enter_pool("trial", "worker")
    assert cache.lookup(a.request_key) is None
    assert not record.exists()
    assert bool(list(cache.requests_dir.glob("*.stale-*"))) == pooled
    assert cache.lookup(b.request_key)["out"].path.read_bytes() == b"B"
    result = cache.run(stage, settings={"n": "A"})
    assert not result.cached and result.path.read_bytes() == b"A"


@pytest.mark.parametrize("version", [None, 1, 2.0, "2", True])
def test_record_requires_supported_integer_version(tmp_path, version):
    cache = Cache(tmp_path / "cache")
    a = cache.run(echo_stage(), settings={"n": "A"})
    path = cache.requests_dir / f"{a.request_key}.json"
    record = json.loads(path.read_bytes())
    record["v"] = version
    path.write_text(json.dumps(record))
    assert cache.lookup(a.request_key) is None
    assert a.path.read_text() == "A"


def test_argument_spelling_survives_hits_and_experiment_reuse(tmp_path):
    cache = Cache(tmp_path / "cache")
    stage = echo_stage()
    values = [1, 1.0, 0, 0.0, -0.0, {"x": [1]}, {"x": [1.0]}, [0.0], [-0.0], (-0.0,)]
    for value in values:
        result = cache.run(stage, settings={"n": value})
        assert not result.cached and result.path.read_text() == str(value)

    def pipeline(run):
        return {str(i): run.run_stage(stage, settings={"n": n}) for i, n in enumerate(values)}

    branch = run_experiment(pipeline, cache=cache, cores=2, require_cached=True).branches[0]
    assert [branch[str(i)].path.read_text() for i in range(len(values))] == list(map(str, values))
    assert len({s.request_key for s in branch.stages}) == len(values)
    assert len({s.request_identity["settings_hash"] for s in branch.stages}) == len(values)


def test_cli_settings_distinguish_an_enum_from_its_json_value(tmp_path):
    class Method(str, Enum):
        FAST = "fast"

    cache = Cache(tmp_path / "cache")
    stage = echo_stage()
    values = (Method.FAST, "fast")
    for value in values:
        result = cache.run(stage, settings={"n": value})
        assert not result.cached and result.path.read_text() == str(value)

    def pipeline(run):
        return {str(i): run.run_stage(stage, settings={"n": n}) for i, n in enumerate(values)}

    branch = run_experiment(pipeline, cache=cache, require_cached=True).branches[0]
    assert [branch[str(i)].path.read_text() for i in range(2)] == ["Method.FAST", "fast"]
    assert len({s.request_identity["settings_hash"] for s in branch.stages}) == 2


@pytest.mark.parametrize("value,old_arg", [("fast", "Method.FAST"), (0.5, "rate=0.5")])
def test_legacy_subclass_cannot_supply_a_plain_cli_flag(tmp_path, value, old_arg):
    cache = Cache(tmp_path / "cache")
    stage = echo_stage()
    settings = {"n": value}
    code = stage.compute_code_hash(cache)
    key = blake3_json({"v": 2, "stage": stage.name, "code_hash": code, "inputs": {},
                       "settings": settings, "output_specs": stage.output_specs})
    tmp = cache.make_temp_path()
    tmp.write_text(old_arg)
    # An earlier, matching flag in extra arguments must not hide the stale one.
    command = [sys.executable, "--n", str(value), "--n", old_arg, "--out", str(tmp)]
    cache.store(request_key=key, stage_name=stage.name, code_hash=code,
                inputs_spec={}, settings=settings, temp_outputs={"out": (tmp, ".bin")}, info={},
                execution={"command": command})

    def pipeline(run):
        return run.run_stage(stage, settings=settings)

    with pytest.raises(CacheMissError):
        cache.run(stage, settings=settings, require_cached=True)
    with pytest.raises(CacheMissError):
        run_experiment(pipeline, cache=cache, require_cached=True)
    probe = run_experiment(pipeline, cache=cache, dry_run=True, probe_cache=True)
    assert probe.branches[0].stages[0].status == "WOULD_RUN"
    assert run_experiment(pipeline, cache=cache).cache_misses == 1
    result = cache.run(stage, settings=settings, require_cached=True)
    assert result.cached and result.request_key == key and result.path.read_text() == str(value)


def test_legacy_named_flag_order_is_portable_and_imports_need_no_command(tmp_path):
    from praxic.exchange import export_exchange, import_exchange

    def stage(flags):
        return Stage.from_cli(
            "echo", binary=sys.executable, setting_flags=flags, track_shared_libs=False,
            extra_args=["-c", "import sys;open(sys.argv[-1],'w').write('ok')"], output_flags={"out": ""},
        )

    cache = Cache(tmp_path / "cache")
    settings = {"a": True, "b": "one", "c": None}
    flags = {n: f"--{n}" for n in settings}
    first = cache.run(stage(flags), settings=settings)
    reordered = stage(dict(reversed(list(flags.items()))))
    assert cache.run(reordered, settings=settings, require_cached=True).request_key == first.request_key
    export_exchange(cache, tmp_path / "exchange", all_requests=True)
    destination = Cache(tmp_path / "copy")
    import_exchange(destination, tmp_path / "exchange")
    assert destination.run(reordered, settings=settings, require_cached=True).path.read_text() == "ok"


def test_normalization_is_opt_in_and_changes_execution_too(tmp_path):
    cache = Cache(tmp_path / "cache")
    stage = echo_stage(normalize_settings=True)
    first = cache.run(stage, settings={"n": [1.0, -0.0]})
    assert first.path.read_text() == "[1, 0]"
    assert cache.run(stage, settings={"n": [1, 0]}).cached
    assert cache.run(stage, settings={"n": [1.0, -0.0]}, mode="refresh").path.read_text() == "[1, 0]"


def test_nested_config_keeps_numeric_types(tmp_path):
    cache = Cache(tmp_path / "cache")
    stage = Stage.from_cli("config", binary=sys.executable, config_flag="--config", track_shared_libs=False,
                           extra_args=["-c", "import sys,shutil;shutil.copyfile(sys.argv[2],sys.argv[-1])"])
    for n in (1, 1.0, 0.0, -0.0):
        settings = {"box": {"items": [n]}}
        result = cache.run(stage, settings=settings)
        assert not result.cached
        assert repr(json.loads(result.path.read_bytes())["box"]["items"][0]) == repr(n)
        assert cache.run(stage, settings=settings).cached


def test_old_integer_key_may_hold_float_output_but_unaffected_keys_still_hit(tmp_path):
    cache = Cache(tmp_path / "cache")
    stage = echo_stage()
    code = stage.compute_code_hash(cache)

    def legacy_key(n):
        return blake3_json({"v": 2, "stage": stage.name, "code_hash": code, "inputs": {},
                            "settings": {"n": n}, "output_specs": stage.output_specs})

    tmp = cache.make_temp_path()
    tmp.write_text("1.0")
    cache.store(request_key=legacy_key(1), stage_name=stage.name, code_hash=code,
                inputs_spec={}, settings={"n": 1.0}, temp_outputs={"out": (tmp, ".bin")}, info={}, execution={})
    for n in (1, 1.0):
        result = cache.run(stage, settings={"n": n})
        assert not result.cached and result.path.read_text() == str(n)
    for n in ("1", True, 1.5):
        assert Cache.compute_request_key(stage.name, code, {}, {"n": n}) == legacy_key(n)


def test_request_writes_finish_or_leave_previous_record_intact(tmp_path, monkeypatch):
    cache = Cache(tmp_path / "cache")
    write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: write(fd, data[:7]))
    cache._publish_record("k", {"note": "long record"})
    record = cache.requests_dir / "k.json"
    assert json.loads(record.read_text()) == {"note": "long record"}
    monkeypatch.setattr(os, "write", lambda fd, data: 0)
    with pytest.raises(OSError, match="No progress"):
        cache._publish_record("k", {"note": "replacement"})
    assert json.loads(record.read_text()) == {"note": "long record"}
    assert not list(cache.requests_dir.glob("*.tmp"))

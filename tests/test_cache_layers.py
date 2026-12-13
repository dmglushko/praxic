"""Two-layer content-addressed cache: request records keyed by what was asked, objects keyed by
the bytes that came out, and what invalidates (or does not invalidate) each layer."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import Artifact, Cache, RunContext, Stage, compare, run_experiment
from stagekit import StageKit, setup_kit, statuses


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)


def _two_stage_pipe(up: Stage, down: Stage, **up_settings):
    def pipe(run: RunContext) -> dict[str, Artifact]:
        u = run.run_stage(up, settings={"tag": "up", **up_settings})
        d = run.run_stage(down, inputs={"inp": u}, settings={"tag": "down"})
        return {"up": u, "down": d}

    return pipe


def test_miss_publishes_object_and_request_then_hits(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> dict[str, Artifact]:
        return {"out": run.run_stage(gen, settings={"tag": "alpha"})}

    first = run_experiment(pipe, cache=cache)
    trace = first.branches[0].stages[0]
    assert (trace.status, first.cache_misses, first.cache_hits) == ("MISS", 1, 0)
    art = trace.outputs["out"]

    # Object layer: named by the BLAKE3 of its bytes, read-only, holds exactly the output.
    assert art.path.parent == cache.objects_dir
    assert art.path.name == f"{art.content_id}.txt"
    assert art.path.read_text() == "alpha"
    assert cache.hash_file(art.path) == art.content_id
    assert art.path.stat().st_mode & 0o222 == 0, "published objects must be read-only"

    # Request layer: one record keyed by the request key, pointing at the object.
    records = StageKit.request_records(cache)
    assert list(records) == [trace.request_key]
    record = records[trace.request_key]
    assert record["stage"] == "gen"
    assert record["outputs"]["out"]["content_id"] == art.content_id
    assert record["outputs"]["out"]["size_bytes"] == len("alpha")
    assert record["info"]["tag"] == "alpha"

    second = run_experiment(pipe, cache=cache)
    hit = second.branches[0].stages[0]
    assert (hit.status, second.cache_hits, second.cache_misses) == ("HIT", 1, 0)
    assert hit.request_key == trace.request_key
    assert hit.outputs["out"].path == art.path
    assert hit.info["tag"] == "alpha"  # stage info comes back from the record
    assert kit.tags("gen") == ["alpha"]  # executed once

    st = cache.stats()
    assert (st.object_count, st.request_count, st.temp_count) == (1, 1, 0)
    StageKit.assert_no_leftovers(cache)


def test_identical_output_bytes_are_stored_once(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> Artifact:
        tag = compare("tag", ["a", "b", "c"])
        return run.run_stage(gen, settings={"tag": tag, "payload": "same bytes"})

    report = run_experiment(pipe, cache=cache)
    assert statuses(report) == [["MISS"]] * 3
    keys = {b.stages[0].request_key for b in report.branches}
    ids = {b.stages[0].content_ids["out"] for b in report.branches}
    assert len(keys) == 3 and len(ids) == 1
    st = cache.stats()
    assert (st.request_count, st.object_count) == (3, 1)


def test_downstream_hits_when_upstream_output_is_unchanged(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    up, down = kit.stage("up"), kit.stage("down")

    r1 = run_experiment(_two_stage_pipe(up, down, payload="P", sleep=0), cache=cache)
    assert statuses(r1) == [["MISS", "MISS"]]

    # A new upstream request (different settings) that writes the same bytes: the upstream stage
    # runs again, the downstream request key is unchanged, so it is a hit.
    r2 = run_experiment(_two_stage_pipe(up, down, payload="P", sleep=0.01), cache=cache)
    assert statuses(r2) == [["MISS", "HIT"]]
    u1, d1 = r1.branches[0].stages
    u2, d2 = r2.branches[0].stages
    assert u1.request_key != u2.request_key
    assert u1.content_ids == u2.content_ids
    assert d1.request_key == d2.request_key
    assert kit.tags("down") == ["down"]
    assert r2.branches[0].outputs["down"].path.read_text() == "P>down"

    # Different upstream bytes: the downstream stage must run on them.
    r3 = run_experiment(_two_stage_pipe(up, down, payload="Q", sleep=0), cache=cache)
    assert statuses(r3) == [["MISS", "MISS"]]
    assert r3.branches[0].outputs["down"].path.read_text() == "Q>down"
    assert kit.tags("down") == ["down", "down"]


def test_edited_executable_invalidates_only_its_own_stage(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    up, down = kit.stage("up"), kit.stage("down")
    pipe = _two_stage_pipe(up, down)

    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS", "MISS"]]
    before = cache.stats()

    kit.program("up", extra="refactored, same behavior")  # new bytes, same output
    r2 = run_experiment(pipe, cache=cache)
    assert statuses(r2) == [["MISS", "HIT"]]
    assert kit.tags("up") == ["up", "up"] and kit.tags("down") == ["down"]
    after = cache.stats()
    assert after.request_count == before.request_count + 1  # the new upstream request
    assert after.object_count == before.object_count  # its output was already stored

    # The edit is detected by content, not by file time: touching the file changes nothing.
    future = time.time() + 120
    os.utime(up.executable, (future, future))
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT", "HIT"]]


def test_replaced_executable_with_identical_bytes_still_hits(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "x"})
    assert statuses(run_experiment(pipe, cache=cache)) == [["MISS"]]
    copy = gen.executable.with_name("copy")
    copy.write_bytes(gen.executable.read_bytes())
    copy.chmod(0o755)
    os.replace(copy, gen.executable)  # new inode and times, same bytes
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]


def test_version_and_code_files_are_part_of_the_code_hash(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    helper = kit.root / "helper.dat"
    helper.write_text("v1")

    def pipe_for(stage: Stage):
        return lambda run: run.run_stage(stage, settings={"tag": "x"})

    s1 = kit.stage("gen", version="1", code_files=[helper])
    assert statuses(run_experiment(pipe_for(s1), cache=cache)) == [["MISS"]]
    assert statuses(run_experiment(pipe_for(kit.stage("gen", version="1", code_files=[helper])), cache=cache)) == [["HIT"]]
    assert statuses(run_experiment(pipe_for(kit.stage("gen", version="2", code_files=[helper])), cache=cache)) == [["MISS"]]
    helper.write_text("v2")
    assert statuses(run_experiment(pipe_for(kit.stage("gen", version="2", code_files=[helper])), cache=cache)) == [["MISS"]]


def test_inputs_settings_env_and_output_specs_select_the_request(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    data = kit.root / "data.txt"
    data.write_text("one")

    def run_one(**kw) -> str:
        r = run_experiment(lambda run: run.run_stage(gen, **kw), cache=cache)
        return r.branches[0].stages[0].status

    assert run_one(inputs={"inp": data}, settings={"tag": "t"}) == "MISS"
    assert run_one(inputs={"inp": data}, settings={"tag": "t"}) == "HIT"
    # Same input path, new contents.
    data.write_text("two")
    assert run_one(inputs={"inp": data}, settings={"tag": "t"}) == "MISS"
    # Another path with the same contents is the same request.
    other = kit.root / "elsewhere.txt"
    other.write_text("two")
    assert run_one(inputs={"inp": other}, settings={"tag": "t"}) == "HIT"
    # Environment overrides are part of the key; integral floats hash as ints for CLI stages.
    assert run_one(inputs={"inp": data}, settings={"tag": "t"}, env={"PRAXIC_TEST_FLAG": "1"}) == "MISS"
    assert run_one(inputs={"inp": data}, settings={"tag": "t"}, env={"PRAXIC_TEST_FLAG": "1"}) == "HIT"
    assert run_one(settings={"tag": "t", "sleep": 0}) == "MISS"
    assert run_one(settings={"tag": "t", "sleep": 0.0}) == "HIT"
    key_int = Cache.compute_request_key("s", "c", {}, {"n": 1})
    assert key_int == Cache.compute_request_key("s", "c", {}, {"n": 1.0})
    assert key_int != Cache.compute_request_key("s", "c", {}, {"n": 1.0}, normalize_settings=False)
    assert key_int != Cache.compute_request_key("s", "c", {}, {"n": 1}, output_specs={"out": ".txt"})


# ------------------------------------------------------------------------------ cache modes


@pytest.mark.parametrize(
    "mode, warm, expect_status, executes, stored_after",
    [
        ("use", False, "MISS", True, True),
        ("use", True, "HIT", False, True),
        ("read_only", False, "MISS", True, False),
        ("read_only", True, "HIT", False, True),
        ("refresh", False, "MISS", True, True),
        ("refresh", True, "MISS", True, True),
        ("off", False, "MISS", True, False),
        ("off", True, "MISS", True, True),
    ],
)
def test_cache_modes(kit: StageKit, mode: str, warm: bool, expect_status: str, executes: bool,
                     stored_after: bool) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "m"})
    if warm:
        run_experiment(pipe, cache=cache)
    runs_before = len(kit.runs())

    report = run_experiment(pipe, cache=cache, cache_mode=mode)
    trace = report.branches[0].stages[0]
    assert trace.status == expect_status
    assert (len(kit.runs()) - runs_before == 1) is executes
    assert trace.outputs["out"].path.read_text() == "m"
    assert (cache.stats().request_count == 1) is stored_after
    if not CacheModeWrites[mode] and executes:
        # A non-writing execution keeps its output outside the object store.
        assert trace.request_key is None
        assert trace.outputs["out"].path.parent != cache.objects_dir


CacheModeWrites = {"use": True, "refresh": True, "read_only": False, "off": False}


def test_refresh_replaces_the_entry_and_later_runs_hit_it(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "r"})
    first = run_experiment(pipe, cache=cache).branches[0].stages[0]
    stored_at = StageKit.request_records(cache)[first.request_key]["execution"]["stored_at_utc"]
    time.sleep(0.01)
    run_experiment(pipe, cache=cache, cache_mode="refresh")
    record = StageKit.request_records(cache)[first.request_key]
    assert record["execution"]["stored_at_utc"] != stored_at
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"]]
    assert len(kit.runs()) == 2


def test_cache_mode_precedence(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    default_off = kit.stage("gen", default_cache="off")
    run_experiment(lambda run: run.run_stage(default_off, settings={"tag": "p"}, cache="use"), cache=cache)
    assert cache.stats().request_count == 1  # per-call beats the stage default

    def status(**kw) -> str:
        call_mode = kw.pop("call", None)
        extra = {} if call_mode is None else {"cache": call_mode}
        r = run_experiment(lambda run: run.run_stage(default_off, settings={"tag": "p"}, **extra), cache=cache, **kw)
        return r.branches[0].stages[0].status

    assert status() == "MISS"  # stage default "off" never reads
    assert status(cache_mode="use") == "HIT"  # experiment-wide beats the stage default
    assert status(cache_mode="use", stage_cache_modes={"gen": "off"}) == "MISS"  # per-stage beats experiment
    assert status(stage_cache_modes={"gen": "off"}, call="use") == "HIT"  # per-call beats per-stage
    assert status(call=True) == "HIT" and status(call=False) == "MISS"  # bool shorthands
    assert status(call="refresh", force_cache_mode="read_only") == "HIT"  # force beats every layer


def test_one_request_runs_once_per_experiment_in_every_mode(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    prefix, leaf = kit.stage("prefix"), kit.stage("leaf")

    def pipe(run: RunContext) -> Artifact:
        shared = run.run_stage(prefix, settings={"tag": "shared"})
        k = compare("k", ["a", "b", "c"])
        return run.run_stage(leaf, inputs={"inp": shared}, settings={"tag": k})

    # Modes that don't read the cache still run a shared request only once per experiment.
    for mode in ("off", "refresh"):
        before = len(kit.runs("prefix"))
        report = run_experiment(pipe, cache=cache, stage_cache_modes={"prefix": mode})
        assert [b.stages[0].status for b in report.branches] == ["MISS", "REUSED", "REUSED"], mode
        assert len(kit.runs("prefix")) - before == 1, mode
        assert report.reused == 2
        assert len({b.stages[0].content_ids["out"] for b in report.branches}) == 1
    # A hit is looked up once and stays a hit for the later branches.
    report = run_experiment(pipe, cache=cache, stage_cache_modes={"prefix": "read_only"})
    assert [b.stages[0].status for b in report.branches] == ["HIT", "HIT", "HIT"]
    assert len(kit.runs("prefix")) == 2
    # A new experiment starts fresh: refresh runs the prefix exactly once again.
    run_experiment(pipe, cache=cache, stage_cache_modes={"prefix": "refresh"})
    assert len(kit.runs("prefix")) == 3
    # Leaves were stored on the first run and are hits since.
    assert len(kit.runs("leaf")) == 3


def test_request_record_is_valid_json_with_provenance(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    up, down = kit.stage("up"), kit.stage("down")
    report = run_experiment(_two_stage_pipe(up, down), cache=cache)
    u, d = report.branches[0].stages
    record = StageKit.request_records(cache)[d.request_key]
    assert record["inputs"] == {"inp": u.content_ids["out"]}
    assert record["settings"] == {"tag": "down"}
    assert isinstance(record["code_hash"], str) and len(record["code_hash"]) == 64
    assert json.loads(json.dumps(record)) == record


def test_cli_argument_order_matters_for_positional_and_repeated_flags():
    from praxic import Stage

    def stage_version(entries, **kwargs):
        return Stage.from_cli("combine", binary="sort", input_flags=dict(entries), **kwargs).version

    for flag in ("", "--input"):
        entries = [("a", flag), ("b", flag)]
        assert stage_version(entries) != stage_version(reversed(entries))
    names = [("a", "--a"), ("b", "--b")]
    assert stage_version(names) == stage_version(reversed(names))
    outputs = {"first": "", "second": ""}
    assert stage_version([], output_flags=outputs) != stage_version(
        [], output_flags=dict(reversed(list(outputs.items())))
    )

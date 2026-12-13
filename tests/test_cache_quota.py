"""The cache quota: stores below `max_bytes` extend a shared byte estimate instead of scanning
`objects/`, and any change the estimate cannot vouch for falls back to the full scan and eviction."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

import praxic.cache as cache_mod
from praxic import Cache


def _put(cache: Cache, key: str, size: int) -> Path:
    tmp = cache.make_temp_path()
    tmp.write_bytes(key.encode().ljust(size, b"."))
    arts = cache.store(request_key=key, stage_name="s", code_hash="c", inputs_spec={}, settings={"k": key},
                       temp_outputs={"out": (tmp, ".bin")}, info={}, execution={})
    return arts["out"].path


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count full scans: every call of `_evict_lru_unlocked`, which lists `objects/`."""
    calls: list[int] = []
    real = Cache._evict_lru_unlocked

    def counted(self: Cache, **kw):  # type: ignore[no-untyped-def]
        calls.append(1)
        return real(self, **kw)

    monkeypatch.setattr(Cache, "_evict_lru_unlocked", counted)
    return calls


def _countable_bytes(cache: Cache) -> int:
    return sum(p.stat().st_size for p in cache.objects_dir.iterdir() if p.stat().st_nlink == 1)


def _state(cache: Cache) -> dict:
    return json.loads((cache.root / "stats" / "quota.json").read_text())


def _external_change() -> None:
    # A directory timestamp can stay the same within one clock tick on older kernels; a real
    # foreign writer is never that close to the estimate, so tests step past the tick.
    time.sleep(0.02)


def test_stores_below_the_quota_scan_a_bounded_number_of_times(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1 << 30)
    for i in range(300):
        _put(cache, f"k{i}", 16)
    # The old behavior scanned after every store (300 scans visiting ~45,000 entries).
    assert len(scans) <= 12
    st = _state(cache)
    assert st["bytes"] == _countable_bytes(cache) == 300 * 16
    assert st["objects"] == 300


def test_the_store_crossing_the_quota_scans_and_evicts(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1000)
    for i in range(40):
        _put(cache, f"k{i}", 100)
        time.sleep(0.002)  # distinct mtimes for LRU order
        assert _countable_bytes(cache) <= 1000
    names = {p.name for p in cache.objects_dir.iterdir()}
    assert len(names) == 10 and _state(cache)["bytes"] == 1000


def test_reused_objects_do_not_inflate_the_estimate(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1 << 20)
    _put(cache, "a", 100)
    for i in range(20):
        tmp = cache.make_temp_path()
        tmp.write_bytes(b"a".ljust(100, b"."))  # same bytes as "a": the same object
        cache.store(request_key=f"r{i}", stage_name="s", code_hash="c", inputs_spec={}, settings={},
                    temp_outputs={"out": (tmp, ".bin")}, info={}, execution={})
    assert _state(cache)["bytes"] == 100


def test_objects_added_by_another_writer_force_a_scan(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=10_000)
    _put(cache, "a", 100)
    _put(cache, "b", 100)
    before = len(scans)
    _external_change()
    # An exchange import, an older Praxic version or a manual copy adds an object directly.
    foreign = cache.objects_dir / ("f" * 64 + ".bin")
    foreign.write_bytes(b"x" * 20_000)
    time.sleep(0.002)
    _put(cache, "c", 100)
    assert len(scans) == before + 1
    assert _countable_bytes(cache) <= 10_000
    assert not foreign.exists()  # least recently used and over the quota


def test_another_instance_shares_the_estimate(tmp_path: Path, scans: list[int]) -> None:
    a = Cache(tmp_path / "c", max_bytes=1 << 30)
    b = Cache(tmp_path / "c", max_bytes=1 << 30)
    _put(a, "first", 10)
    first = len(scans)
    for i in range(10):
        _put(a if i % 2 else b, f"k{i}", 10)
    assert len(scans) == first
    assert _state(a)["bytes"] == _countable_bytes(a) == 110


def test_a_missing_or_damaged_estimate_falls_back_to_a_scan(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1000)
    for i in range(5):
        _put(cache, f"k{i}", 100)
    state_path = cache.root / "stats" / "quota.json"
    negative = b'{"v": 1, "bytes": -5, "objects": 0, "stores": 0, "scanned_at": 0, "dir": [0, 0, 0, 0]}'
    for damage in (b"", b'{"v": 1, "bytes"', negative, b"NaN", None):
        if damage is None:
            state_path.unlink()
        else:
            state_path.write_bytes(damage)
        before = len(scans)
        _put(cache, f"d{len(scans)}", 100)
        assert len(scans) == before + 1
        assert _state(cache)["bytes"] == _countable_bytes(cache) <= 1000


def test_deleting_a_saved_run_keeps_the_estimate_conservative(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1000)
    saved = tmp_path / "saved"
    saved.mkdir()
    for i in range(8):
        obj = _put(cache, f"k{i}", 100)
        os.link(obj, saved / obj.name)  # a saved run shares the object: not counted
    assert _state(cache)["bytes"] == 800  # linking later leaves the estimate high, the safe side
    assert cache.evict_lru(max_bytes=0) == 0  # shares are never evicted
    assert _state(cache)["bytes"] == 800
    # Deleting the saved run makes 800 bytes countable without touching `objects/`.
    for p in saved.iterdir():
        p.unlink()
    _put(cache, "x", 100)  # within the reconcile window this store trusts the estimate
    assert _countable_bytes(cache) == 900
    before = len(scans)
    _put(cache, "y", 150)
    assert len(scans) == before + 1
    assert _countable_bytes(cache) <= 1000


def test_age_forces_a_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1000)
    _put(cache, "x", 10)
    monkeypatch.setattr(cache_mod, "_QUOTA_RECONCILE_S", 0.0)
    _put(cache, "y", 10)
    assert len(scans) == 2


@pytest.mark.parametrize("kind", ["hardlink", "symlink", "directory-link", "fifo"])
def test_estimate_never_writes_through_links_or_pipes(tmp_path: Path, kind: str) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1000)
    foreign = tmp_path / "quota.json"
    foreign.write_text("outside")
    state = cache.stats_dir / "quota.json"
    if kind == "directory-link":
        cache.stats_dir.symlink_to(tmp_path, target_is_directory=True)
    else:
        cache.stats_dir.mkdir(exist_ok=True)
        if kind == "hardlink":
            os.link(foreign, state)
        elif kind == "symlink":
            state.symlink_to(foreign)
        else:
            os.mkfifo(state)
    _put(cache, "x", 800)
    _put(cache, "y", 600)
    assert foreign.read_text() == "outside"
    assert _countable_bytes(cache) <= 1000


def test_store_budget_forces_a_scan(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1 << 30)
    for i in range(cache_mod._QUOTA_MIN_STORES_PER_SCAN + 2):
        _put(cache, f"k{i}", 10)
    assert len(scans) == 2  # the first store and the one past the budget


def test_near_the_quota_every_store_scans(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1600)
    for i in range(15):  # 1500 bytes: inside the 1/16 headroom
        _put(cache, f"k{i}", 100)
    before = len(scans)
    _put(cache, "last", 10)
    assert len(scans) == before + 1


def test_leased_objects_survive_the_scan_after_the_estimate(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1000)
    with cache.lease() as lease:
        tmp = cache.make_temp_path()
        tmp.write_bytes(b"pinned".ljust(600, b"."))
        pinned = cache.store(request_key="pinned", stage_name="s", code_hash="c", inputs_spec={}, settings={},
                             temp_outputs={"out": (tmp, ".bin")}, info={}, execution={}, lease=lease)["out"].path
        time.sleep(0.002)
        _put(cache, "a", 300)
        time.sleep(0.002)
        _put(cache, "b", 300)
        assert pinned.exists()
        assert _countable_bytes(cache) <= 1000


def test_a_live_pool_disables_the_estimate(tmp_path: Path, scans: list[int]) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1 << 30)
    _put(cache, "a", 10)
    live = cache.pools_dir / "run" / "live"
    live.parent.mkdir(parents=True)
    live.touch()
    state = _state(cache)
    for i in range(3):
        _put(cache, f"k{i}", 10)
    assert len(scans) == 4  # every store goes the old way, which does not evict under a pool
    assert _state(cache) == state  # and the estimate is left alone


def test_lock_mode_none_records_no_estimate(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c", lock_mode="none")
    _put(cache, "a", 10)
    assert cache.evict_lru(max_bytes=1 << 20) == 0
    assert not (cache.root / "stats" / "quota.json").exists()


def test_clean_and_evict_lru_refresh_the_estimate(tmp_path: Path) -> None:
    cache = Cache(tmp_path / "c", max_bytes=1 << 20)
    for i in range(4):
        _put(cache, f"k{i}", 100)
        time.sleep(0.002)
    assert cache.evict_lru(max_bytes=250) == 2
    assert _state(cache)["bytes"] == _countable_bytes(cache) == 200
    cache.clean(all_entries=True)
    assert _state(cache)["dir"] != cache_mod._dir_signature(cache.objects_dir)


def test_hash_memo_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache_mod, "_STAT_HASH_MEMO_MAX", 3)
    cache = Cache(tmp_path / "c")
    files = []
    for i in range(5):
        f = tmp_path / f"in{i}"
        f.write_text(str(i))
        files.append(f)
    digests = [cache.hash_file(f) for f in files]
    assert len(cache._stat_hash_memo) == 3
    assert cache.hash_file(files[0]) == digests[0]  # dropped entries are simply rehashed
    assert [cache.hash_file(f) for f in files] == digests
    assert len(cache._stat_hash_memo) == 3

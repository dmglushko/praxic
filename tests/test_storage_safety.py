"""Cache safeguards: never adopt or clean a directory that is not a cache, and only ever delete
entries the cache wrote itself."""

import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest

from praxic.cache import Cache, InvalidCacheError, LockMode

SRC = Path(__file__).resolve().parents[1] / "src"
HOST = socket.gethostname().replace("/", "_")
DEAD_PID = 999_999_999  # above any real pid_max


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("PRAXIC_CACHE_DIR", "PRAXIC_CACHE_LOCK_MODE", "PRAXIC_CACHE_MAX_GB", "SLURM_JOB_ID"):
        monkeypatch.delenv(name, raising=False)


def make_old(*paths):
    old = time.time() - 7200
    for p in paths:
        os.utime(p, (old, old), follow_symlinks=False)


def snapshot(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def store(cache, key, text, tmp_path):
    out = tmp_path / f"out_{key}.txt"
    out.write_text(text)
    return cache.store(
        request_key=key, stage_name="s", code_hash="c", inputs_spec={}, settings={},
        temp_outputs={"out": (out, ".txt")}, info={}, execution={},
    )["out"]


# ---------------------------------------------------------------- adoption


def test_new_and_empty_roots_become_caches(tmp_path):
    missing = Cache(tmp_path / "a" / "b")
    assert (missing.root / ".lock_mode").read_text().strip() == "flock"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert Cache(empty).lock_mode is LockMode.FLOCK
    assert (empty / "objects").is_dir()


@pytest.mark.parametrize("extra", ["notes.txt", "report.json", "src"])
def test_unrelated_directory_is_refused_untouched(tmp_path, extra):
    root = tmp_path / "project"
    root.mkdir()
    (root / extra).write_text("keep")
    # Layout-looking subdirectories with deletable-looking names must not tip the balance.
    for sub in ("tmp", "ephemeral", "objects", "requests"):
        (root / sub).mkdir()
    victims = [
        root / "tmp" / f"{HOST}_{DEAD_PID}_{'a' * 32}",
        root / "ephemeral" / f"{HOST}_{DEAD_PID}_{'b' * 32}.h5",
        root / "objects" / f"{'c' * 64}.h5",
        root / "requests" / f"{'d' * 64}.json",
    ]
    for v in victims:
        v.write_text("user data")
    make_old(*victims)
    before = snapshot(root)

    with pytest.raises(InvalidCacheError, match="not a cache"):
        Cache(root)
    with pytest.raises(InvalidCacheError):
        Cache.open_existing(root)

    assert snapshot(root) == before
    assert not (root / ".lock_mode").exists()
    assert all(v.read_text() == "user data" for v in victims)


def test_saved_run_directory_is_refused(tmp_path):
    run = tmp_path / "run"
    (run / "objects").mkdir(parents=True)
    (run / "objects" / f"{'e' * 64}.h5").write_text("bundled")
    (run / "report.json").write_text("{}")
    with pytest.raises(InvalidCacheError):
        Cache(run)
    assert (run / "objects" / f"{'e' * 64}.h5").exists()


def test_file_as_root_is_refused(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(InvalidCacheError, match="not a directory"):
        Cache(f)


def test_legacy_cache_without_marker_is_adopted(tmp_path, monkeypatch):
    root = tmp_path / "legacy"
    for sub in ("objects", "requests", "tmp", "leases", "stats"):
        (root / sub).mkdir(parents=True)
    (root / ".cache.lock").write_text("")
    obj = root / "objects" / f"{'1' * 64}.txt"
    obj.write_text("cached")
    cache = Cache.open_existing(root)
    assert (root / ".lock_mode").read_text().strip() == "flock"
    assert obj.read_text() == "cached"
    assert cache.lock_mode is LockMode.FLOCK


def test_marked_cache_with_extra_files_is_accepted(tmp_path):
    cache = Cache(tmp_path / "c", lock_mode="lockfile")
    (cache.root / "README").write_text("my cache")
    assert Cache(cache.root).lock_mode is LockMode.LOCKFILE
    assert Cache.open_existing(cache.root).lock_mode is LockMode.LOCKFILE


def test_corrupt_marker_is_refused_not_guessed(tmp_path):
    cache = Cache(tmp_path / "c", lock_mode="lockfile")
    marker = cache.root / ".lock_mode"
    marker.write_text("garbage\n")
    with pytest.raises(InvalidCacheError, match="corrupt"):
        Cache(cache.root)
    with pytest.raises(InvalidCacheError):
        Cache.open_existing(cache.root)
    assert marker.read_text() == "garbage\n"


def test_symlinked_layout_directory_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / f"{HOST}_{DEAD_PID}_{'f' * 32}"
    victim.write_text("elsewhere")
    cache = Cache(tmp_path / "c")
    cache.tmp_dir.rmdir()
    cache.tmp_dir.symlink_to(outside, target_is_directory=True)
    with pytest.raises(InvalidCacheError, match="symlink"):
        Cache(cache.root)
    assert victim.exists()


def test_symlinked_root_is_fine(tmp_path):
    real = Cache(tmp_path / "real")
    link = tmp_path / "link"
    link.symlink_to(real.root, target_is_directory=True)
    assert Cache(link).root == real.root


def test_partially_created_cache_is_accepted(tmp_path):
    # What a concurrent creator leaves before it publishes `.lock_mode`.
    root = tmp_path / "c"
    (root / "objects").mkdir(parents=True)
    (root / f".cache.lock.tmp.{'0' * 32}").write_text("flock\n")
    assert Cache(root).lock_mode is LockMode.FLOCK


def test_parallel_creation_agrees_on_one_lock_mode(tmp_path):
    root = tmp_path / "shared"
    code = (
        "import sys; from praxic.cache import Cache; "
        "print(Cache(sys.argv[1], lock_mode=sys.argv[2] if sys.argv[2] != '-' else None).lock_mode.value)"
    )
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    procs = [
        subprocess.Popen([sys.executable, "-c", code, str(root), "-"], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(8)
    ]
    results = [p.communicate(timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs), [err for _, err in results]
    assert {out.strip() for out, _ in results} == {"flock"}


# ---------------------------------------------------------------- open_existing


def test_open_existing_does_not_create(tmp_path):
    missing = tmp_path / "typo"
    with pytest.raises(FileNotFoundError):
        Cache.open_existing(missing)
    assert not missing.exists()

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(InvalidCacheError):
        Cache.open_existing(empty)
    assert list(empty.iterdir()) == []


def test_open_existing_resolves_env_and_default_root(tmp_path, monkeypatch):
    class MyCache(Cache):
        env_prefix = "MYTOOL_CACHE_"
        default_root = ".mytool_cache"

    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError):
        MyCache.open_existing()
    assert not (tmp_path / ".mytool_cache").exists()
    MyCache()
    opened = MyCache.open_existing()
    assert isinstance(opened, MyCache) and opened.root == (tmp_path / ".mytool_cache").resolve()

    other = MyCache(tmp_path / "other", lock_mode="lockfile")
    monkeypatch.setenv("MYTOOL_CACHE_DIR", str(other.root))
    assert MyCache.open_existing().root == other.root
    with pytest.raises(ValueError, match="conflicts"):
        MyCache.open_existing(lock_mode="flock")


# ---------------------------------------------------------------- cleanup only touches cache entries


def test_clean_all_spares_foreign_entries(tmp_path):
    cache = Cache(tmp_path / "c")
    art = store(cache, "k1", "data", tmp_path)

    foreign = [
        cache.tmp_dir / "keep.txt",
        cache.ephemeral_dir / "notes",
        cache.objects_dir / "README",
        cache.requests_dir / "notes.json",
        cache.requests_dir / "my notes.json",  # not a valid request key
        cache.requests_dir / ".hidden.tmp",
    ]
    for f in foreign:
        f.write_text("foreign")
    owned_dead = cache.tmp_dir / f"{HOST}_{DEAD_PID}_{'2' * 32}"
    owned_dead.mkdir()
    (owned_dead / "out.h5").write_text("staging")
    request_temp = cache.requests_dir / f".k1.{'3' * 32}.tmp"
    request_temp.write_text("{}")
    make_old(*foreign, owned_dead, request_temp)

    res = cache.clean(all_entries=True)

    assert all(f.read_text() == "foreign" for f in foreign)
    assert not owned_dead.exists() and not request_temp.exists()
    assert not art.path.exists()
    assert not (cache.requests_dir / "k1.json").exists()
    assert res["removed_objects"] == 1 and res["removed_requests"] == 1


def test_clean_unlinks_symlinked_entries_without_following(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_text("keep")
    precious_obj = tmp_path / "precious_obj"
    precious_obj.write_text("keep")
    cache = Cache(tmp_path / "c")
    link = cache.ephemeral_dir / f"{HOST}_{DEAD_PID}_{'4' * 32}"
    link.symlink_to(outside, target_is_directory=True)
    obj_link = cache.objects_dir / f"{'5' * 64}.txt"
    obj_link.symlink_to(precious_obj)

    cache.clean(all_entries=True)
    cache.evict_lru(max_bytes=0)

    assert not link.is_symlink()
    assert (outside / "precious").read_text() == "keep"
    assert obj_link.is_symlink() and precious_obj.read_text() == "keep"


def test_evict_only_removes_cache_objects(tmp_path):
    cache = Cache(tmp_path / "c")
    art = store(cache, "k1", "x" * 100, tmp_path)
    stray = cache.objects_dir / "user-file.bin"
    stray.write_text("y" * 1000)
    assert cache.evict_lru(max_bytes=0) == 1
    assert not art.path.exists()
    assert stray.exists()


def test_owner_parsing_handles_underscores_in_host(tmp_path, monkeypatch):
    import praxic.cache as cache_module

    cache = Cache(tmp_path / "c")
    live = cache.tmp_dir / f"node_a_{os.getpid()}_{'6' * 32}"
    live.write_text("in progress")
    make_old(live)
    monkeypatch.setattr(cache_module.socket, "gethostname", lambda: "node_a")
    cache.clean()
    assert live.exists()  # its owner (this process, on host "node_a") is alive


# ---------------------------------------------------------------- damaged records


def test_undecodable_request_record_is_a_miss_and_pruned(tmp_path):
    cache = Cache(tmp_path / "c")
    store(cache, "k1", "data", tmp_path)
    record = cache.requests_dir / "k1.json"
    record.write_bytes(b"\xff\xfe{not utf8")
    assert cache.probe("k1") is None
    assert cache.inspect() == []
    assert cache.lookup("k1") is None
    assert not record.exists()

    key = "a" * 64
    store(cache, key, "more", tmp_path)
    (cache.requests_dir / f"{key}.json").write_bytes(b"\xff")
    assert cache.clean()["removed_requests"] == 1


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions")
def test_unreadable_request_record_is_kept(tmp_path):
    cache = Cache(tmp_path / "c")
    store(cache, "k1", "data", tmp_path)
    record = cache.requests_dir / "k1.json"
    record.chmod(0)
    try:
        assert cache.lookup("k1") is None
        cache.clean()
        assert record.exists()
    finally:
        record.chmod(0o644)
    assert cache.lookup("k1") is not None


@pytest.mark.parametrize("operation", ["status", "clean", "inspect"])
def test_cache_command_does_not_create_directory(tmp_path, operation, capsys):
    from praxic.cli import main

    root = tmp_path / "typo"
    assert main(["cache", operation, "--cache-dir", str(root)]) == 2
    assert "No cache" in capsys.readouterr().err
    assert not root.exists()


def test_clean_leaves_unrelated_files_in_layout_directories(tmp_path):
    root = tmp_path / "ambiguous"
    for folder in ("tmp", "objects", "requests", "leases", "pools/work"):
        (root / folder).mkdir(parents=True)
    files = [root / name for name in ("tmp/notes", "objects/model.bin", "requests/a.json",
                                       "leases/work.pins", "leases/work.lease", "pools/work/data")]
    for path in files:
        path.write_text("data")
        os.utime(path, (1, 1))
    os.utime(root / "pools/work", (1, 1))
    cache = Cache.open_existing(root)
    cache.clean()
    cache.clean(all_entries=True)
    assert all(path.read_text() == "data" for path in files)


def test_request_key_is_a_single_token(tmp_path):
    cache = Cache(tmp_path / "c")
    with pytest.raises(ValueError, match="Invalid request key"):
        cache.lookup("a/b")
    assert cache.compute_request_key("s", "v", {}, {}) == cache.compute_request_key(
        "s", "v", {}, {}, {"out": ".bin"}
    )

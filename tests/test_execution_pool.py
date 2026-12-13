"""Worker pool mode end to end: plan a run, start two worker processes that share one cache
directory, check that every stage request ran exactly once across them (including branches found
while running), and collect the result as a sequential run would number it."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import Cache
from praxic.pool import pool_status
from stagekit import FIXTURES, StageKit, child_env, setup_kit


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="pool workers are tested on Linux")

EXPERIMENT = FIXTURES / "pool_experiment.py"


class Pool:
    def __init__(self, kit: StageKit) -> None:
        self.kit = kit
        kit.program("work")
        self.cache_dir = kit.root / "cache"
        self.env = child_env(
            PRAXIC_CACHE_DIR=str(self.cache_dir),
            PRAXIC_TEST_BIN_DIR=str(kit.bin_dir),
            PRAXIC_TEST_STAGE_LOG=str(kit.log),
            PRAXIC_POOL_NODE_LOCAL="",  # the test cache is under a temp dir: not node-local storage
            PRAXIC_POOL_POLL_S="0.05",
            PRAXIC_POOL_HEARTBEAT_S="0.3",
            PRAXIC_POOL_STALE_S="5",
            PRAXIC_POOL_CAPACITY_S="0.1",
            PRAXIC_POOL_IDLE_EXIT_S="60",
        )
        self.procs: list[subprocess.Popen[str]] = []

    def cli(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(EXPERIMENT), *args], env=self.env, cwd=str(self.kit.root), check=False,
                              capture_output=True, text=True, timeout=timeout)

    def worker(self, run_id: str, wid: int) -> subprocess.Popen[str]:
        cpus = sorted(os.sched_getaffinity(0))[:1]  # one core each, so the work must be shared
        proc = subprocess.Popen([sys.executable, str(EXPERIMENT), "--pool-worker", run_id],
                                env={**self.env, "PRAXIC_TEST_WORKER": str(wid)}, cwd=str(self.kit.root),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                preexec_fn=lambda: os.sched_setaffinity(0, cpus))  # noqa: PLW1509
        self.procs.append(proc)
        return proc

    def events(self, run_id: str) -> list[dict]:
        rows = []
        for f in sorted((self.cache_dir / "pools" / run_id / "log").glob("*.jsonl")):
            rows.extend(json.loads(x) for x in f.read_text().splitlines() if x.strip())
        return rows

    def close(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.communicate()
        for rec in self.kit.starts():
            try:
                os.kill(rec["pid"], signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


@pytest.fixture
def pool(kit: StageKit):
    p = Pool(kit)
    yield p
    p.close()


def test_two_workers_share_stages_and_find_dynamic_branches(kit: StageKit, pool: Pool) -> None:
    plan = pool.cli("--pool-plan", "r1", "--workers", "2")
    assert plan.returncode == 0, plan.stderr + plan.stdout

    workers = [pool.worker("r1", i) for i in range(2)]
    for w in workers:
        try:
            _, err = w.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            w.kill()
            _, err = w.communicate()
            raise AssertionError(f"pool worker did not finish:\n{err[-3000:]}")
        assert w.returncode == 0, err[-3000:]

    status = pool_status(Cache(pool.cache_dir), "r1")
    assert status["complete"]
    assert status["branches"] == {"done": 5}
    # Every stage request ran exactly once across both workers.
    assert sorted(kit.tags("work")) == ["a", "ax", "ay", "b", "bx", "by", "byp", "byq"]
    events = pool.events("r1")
    assert sum(1 for e in events if e["ev"] == "complete") == 1

    collect = pool.cli("--pool-collect", "r1", "--out", str(kit.root / "result"))
    assert collect.returncode == 0, collect.stderr
    report = json.loads((kit.root / "result" / "report.json").read_text())
    assert [(b["index"], b["choices"]) for b in report["branches"]] == [
        (0, {"mesh": "a", "solver": "x"}),
        (1, {"mesh": "a", "solver": "y"}),
        (2, {"mesh": "b", "solver": "x"}),
        (3, {"mesh": "b", "solver": "y", "late": "p"}),
        (4, {"mesh": "b", "solver": "y", "late": "q"}),
    ]
    assert len(kit.runs("work")) == 8  # collecting computed nothing
    # A complete pool no longer holds back cache cleaning.
    assert Cache(pool.cache_dir).live_pools_unlocked() == []


def test_pool_status_and_count_before_any_worker(kit: StageKit, pool: Pool) -> None:
    count = pool.cli("--count")
    assert count.returncode == 0, count.stderr
    assert "branches:" in count.stdout
    assert pool.cli("--pool-plan", "r2", "--workers", "1").returncode == 0
    status = pool_status(Cache(pool.cache_dir), "r2")
    assert not status["complete"]
    assert kit.runs() == []  # planning and counting run nothing

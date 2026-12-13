"""Pilot worker pool: many Slurm jobs run one experiment together through the shared filesystem.

A submission script plans a pool run (`plan_pool`: branch discovery, auto-capped worker count,
`manifest.json`) and submits worker array jobs plus one collect job. Every worker
(`PoolWorker.run`) runs the same dataflow engine as a local `cores=N` run (`engine.py`): it
claims branches, runs their pipelines in threads, and its stages share its cores and memory. The
workers coordinate only through files under `<cache_root>/pools/<run_id>/`:

    manifest.json                  the plan (seeds, settings, worker classes)
    live                           registered under the cache lock: blocks eviction and `clean`
    workers/<wid>.hb               heartbeat (mtime), one per worker
    log/<wid>.jsonl, submit.jsonl  append-only event logs, one writer each
    tasks/<tid[:2]>/<tid>.json     immutable task specs (what another worker needs to run a task)
    tmpl/<tid>/<uuid>/             the task's relocatable staging template
    claims/{branch,task,reserve}/<id[:2]>/<id>.e<k>   epoch claims
    control/abort, control/complete, control/exit.<n>

Events (envelope v1 `{"v":1,"seq","t","wid","ev",...}`) are single `O_APPEND` writes. Readers
poll about once a second, advance only past complete valid lines, retry a corrupt line for 30 s
before skipping it, and ignore a partial tail. Ownership is by epoch claims: a claim is an atomic
`link` of `{wid,k,t}` to `<id>.e<k>`; nothing is unlinked during a live run. Releasing is a log
event after which the next owner claims `e<k+1>`; a worker whose heartbeat stopped changing for
90 s (by the reader's own monotonic clock) without a `worker_exit` is dead, and its claims are
taken over at the next epoch. A zombie (alive but superseded) checks `e<k+1>` before any
ownership action and stops. `task_done` counts at any epoch once its objects exist; other events
below the current epoch are ignored.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import itertools
import json
import math
import os
import random
import shutil
import signal
import socket
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .benchmark import measure
from .cache import Artifact, Cache, file_signature
from .engine import EngineExecutor, MemoryFailure, TaskHandedOff, TaskReleased, TaskSlot, detect_gpus
from .executor import ExecutionRequest, Executor, LocalExecutor, StageCancelled
from .hashing import blake3_bytes, blake3_file, canonical_json
from .memory import GiB, MiB, parse_memory_size
from .topology import CpuTopology, format_cpulist

__all__ = [
    "PROTOCOL_VERSION",
    "PoolPaths",
    "PoolPlan",
    "PoolSettings",
    "PoolState",
    "PoolWorker",
    "WorkerClass",
    "branch_id",
    "collect_status",
    "parse_worker_class",
    "plan_pool",
    "pool_status",
    "resume_pool",
    "task_id",
]

PROTOCOL_VERSION = 1
SUBMIT_WID = "submit"


# ------------------------------------------------------------------------------------- settings


@dataclass(frozen=True)
class PoolSettings:
    """Protocol timers. `PRAXIC_POOL_<FIELD>` environment variables override them (tests)."""

    stale_s: float = 90.0
    heartbeat_s: float = 15.0
    poll_s: float = 1.0
    corrupt_retry_s: float = 30.0
    revalidate_s: float = 60.0
    idle_exit_s: float = 600.0
    drain_margin_s: float = 60.0
    drain_lead_s: float = 600.0
    capacity_s: float = 1.0

    @classmethod
    def from_env(cls, **overrides: Any) -> PoolSettings:
        values: dict[str, Any] = {}
        for f in dataclasses.fields(cls):
            raw = os.environ.get(f"PRAXIC_POOL_{f.name.upper()}")
            if raw is not None:
                try:
                    values[f.name] = float(raw)
                except ValueError:
                    pass
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)


@dataclass(frozen=True)
class WorkerClass:
    """One kind of worker job: `count` array tasks on `partition` with `cpus` cores each, `mem`
    (Slurm `--mem`, None: `mem_per_cpu * cpus`) and `gpus` GPUs."""

    name: str
    count: int
    partition: str | None = None
    cpus: int | None = None
    mem: str | None = None
    gpus: int = 0

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> WorkerClass:
        return cls(**{f.name: data.get(f.name) for f in dataclasses.fields(cls) if f.name in data})


def parse_worker_class(text: str, *, index: int = 0) -> WorkerClass:
    """`"6"`, `"6@cpu"`, `"1@gpu:gpus=2,cpus=16,mem=120G"`."""
    head, _, opts = text.partition(":")
    count_text, _, partition = head.partition("@")
    try:
        count = int(count_text)
    except ValueError:
        raise ValueError(f"--workers: expected N[@PARTITION][:gpus=G,cpus=C,mem=M], got {text!r}") from None
    if count < 1:
        raise ValueError(f"--workers: the worker count must be positive, got {text!r}")
    values: dict[str, Any] = {}
    for part in filter(None, (p.strip() for p in opts.split(","))):
        key, sep, value = part.partition("=")
        if not sep:
            raise ValueError(f"--workers: expected KEY=VALUE after ':', got {part!r}")
        key = key.strip().replace("-", "_")
        if key in ("gpus", "cpus"):
            if not value.strip().isdigit():
                raise ValueError(f"--workers: {key} must be a whole number, got {value!r}")
            values[key] = int(value)
        elif key == "mem":
            parse_memory_size(value)
            values["mem"] = value.strip().upper()
        else:
            raise ValueError(f"--workers: unknown worker option {key!r} (use gpus, cpus, mem)")
    name = partition.strip() or "default"
    if values.get("gpus"):
        name = f"{name}-gpu{values['gpus']}"
    return WorkerClass(name=f"c{index}-{name}", count=count, partition=partition.strip() or None, **values)


# ------------------------------------------------------------------------------------- ids, paths

_gen = itertools.count()


def make_wid() -> str:
    job = os.environ.get("SLURM_JOB_ID") or "local"
    host = socket.gethostname().split(".")[0] or "host"
    return f"{job}-{host}-{os.getpid()}-{next(_gen)}"


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def _path_json(path: Sequence[Any]) -> list[list[Any]]:
    """`[name, index, label, num_options, labels_digest, options_digest, value_digest]` per step
    (the digests may be null). Logs written before the digests existed hold only the first four."""
    return [
        [s.name, s.index, s.label, s.num_options, s.labels_digest, s.options_digest, s.value_digest]
        for s in path
    ]


def _path_from_json(data: Sequence[Sequence[Any]]) -> tuple[Any, ...]:
    """Decode `_path_json`, old four-field steps included (their digests stay None: unchecked)."""
    from .driver import _ChoiceStep

    def digest(s: Sequence[Any], i: int) -> str | None:
        v = s[i] if len(s) > i else None
        return v if isinstance(v, str) else None

    return tuple(
        _ChoiceStep(str(s[0]), int(s[1]), str(s[2]), int(s[3]), digest(s, 4), digest(s, 5), digest(s, 6))
        for s in data
    )


def branch_id(path: Sequence[Any]) -> str:
    """`blake3(canonical choice path)[:32]` (names and option indices)."""
    return blake3_bytes(canonical_json([[s.name, s.index] for s in path]).encode("utf-8"))[:32]


def task_id(request_key: str, writes: bool) -> str:
    return f"{request_key}.{'w' if writes else 'n'}"


class PoolPaths:
    def __init__(self, cache_root: str | os.PathLike[str], run_id: str) -> None:
        if not run_id or "/" in run_id or run_id.startswith("."):
            raise ValueError(f"not a pool run id: {run_id!r}")
        self.run_id = run_id
        self.dir = Path(cache_root) / "pools" / run_id
        self.manifest = self.dir / "manifest.json"
        self.live = self.dir / "live"
        self.workers = self.dir / "workers"
        self.logs = self.dir / "log"
        self.tasks = self.dir / "tasks"
        self.templates = self.dir / "tmpl"
        self.claims = self.dir / "claims"
        self.control = self.dir / "control"
        self.abort = self.control / "abort"
        self.complete = self.control / "complete"

    def hb(self, wid: str) -> Path:
        return self.workers / f"{wid}.hb"

    def log(self, wid: str) -> Path:
        return self.logs / f"{wid}.jsonl"

    def spec(self, tid: str) -> Path:
        return self.tasks / tid[:2] / f"{tid}.json"

    def claim(self, kind: str, ident: str, k: int) -> Path:
        return self.claims / kind / ident[:2] / f"{ident}.e{k}"

    def exit_token(self, n: int) -> Path:
        return self.control / f"exit.{n}"

    def mkdirs(self) -> None:
        for d in (self.workers, self.logs, self.tasks, self.templates, self.control,
                  self.claims / "branch", self.claims / "task", self.claims / "reserve"):
            d.mkdir(parents=True, exist_ok=True)


def _write_json_atomic(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write(json.dumps(data, indent=1, sort_keys=True) + "\n")
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(tmp, path)


def _link_json(path: Path, data: Any) -> bool:
    """Publish `data` at `path` only if nothing is there (atomic link). True if this call won."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write(json.dumps(data, sort_keys=True) + "\n")
        fp.flush()
        os.fsync(fp.fileno())
    try:
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _create_exclusive(path: Path, text: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    return True


# ------------------------------------------------------------------------------------- event log


def _last_seq(path: Path) -> int:
    last = 0
    try:
        with open(path, "rb") as fp:
            for line in fp:
                try:
                    rec = json.loads(line)
                    last = max(last, int(rec.get("seq", 0)))
                except (ValueError, AttributeError, TypeError):
                    continue
    except OSError:
        pass
    return last


class EventWriter:
    """Appends events to one log file; each event is one `write()` on an `O_APPEND` descriptor."""

    def __init__(self, path: Path, wid: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.wid = wid
        self._seq = _last_seq(path)
        self._lock = threading.Lock()
        self._fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)

    def emit(self, ev: str, **data: Any) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            rec = {"v": PROTOCOL_VERSION, "seq": self._seq, "t": round(time.time(), 3), "wid": self.wid, "ev": ev, **data}
            line = (json.dumps(rec, separators=(",", ":"), default=str) + "\n").encode("utf-8")
            written = os.write(self._fd, line)
            if written != len(line):  # never expected for a short line; keep the log parseable
                os.write(self._fd, b"\n")
        return rec

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self._fd)


def _parse_event(line: bytes) -> dict[str, Any] | None:
    try:
        rec = json.loads(line)
    except ValueError:
        return None
    if (
        not isinstance(rec, dict)
        or rec.get("v") != PROTOCOL_VERSION
        or not isinstance(rec.get("seq"), int)
        or not isinstance(rec.get("wid"), str)
        or not isinstance(rec.get("ev"), str)
    ):
        return None
    return rec


class LogReader:
    """Reads every `log/*.jsonl` incrementally (see the module docstring for the rules)."""

    def __init__(self, logs: Path, *, corrupt_retry_s: float = 30.0) -> None:
        self.logs = logs
        self.retry_s = corrupt_retry_s
        self.offsets: dict[Path, int] = {}
        self._bad_since: dict[tuple[Path, int], float] = {}
        self.skipped = 0

    def poll(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        try:  # the submit log (seed branches) first
            files = sorted(self.logs.glob("*.jsonl"), key=lambda p: (p.name != f"{SUBMIT_WID}.jsonl", p.name))
        except OSError:
            return events
        for path in files:
            off = self.offsets.get(path, 0)
            try:
                with open(path, "rb") as fp:
                    fp.seek(off)
                    data = fp.read()
            except OSError:
                continue
            pos = 0
            while True:
                nl = data.find(b"\n", pos)
                if nl < 0:
                    break  # partial tail: a writer is mid-append (or not yet visible)
                line = data[pos:nl]
                if not line.strip():
                    pos = nl + 1
                    continue
                rec = _parse_event(line)
                if rec is None:
                    key = (path, off + pos)
                    first = self._bad_since.setdefault(key, time.monotonic())
                    if time.monotonic() - first < self.retry_s:
                        break  # maybe not fully visible yet: read it again later
                    self._bad_since.pop(key, None)
                    self.skipped += 1
                    pos = nl + 1
                    continue
                events.append(rec)
                pos = nl + 1
            self.offsets[path] = off + pos
        return events


# ------------------------------------------------------------------------------------- state


@dataclass
class _Worker:
    wid: str
    host: str = ""
    cls: str = "default"
    cpus: int = 0
    gpus: int = 0
    mem_limit: int | None = None
    capacity: dict[str, Any] = field(default_factory=dict)
    draining: bool = False
    exited: bool = False
    hb_mtime: float | None = None
    hb_seen: float = field(default_factory=time.monotonic)


@dataclass
class _Branch:
    bid: str
    path: tuple[Any, ...] | None  # None until its branch_discovered event is read
    truncated: str | None = None
    status: str = "discovered"  # discovered | claimed | released | done | failed | deselected
    epoch: int = -1
    owner: str | None = None
    error: str | None = None

    @property
    def key(self) -> tuple[int, ...]:
        return tuple(s.index for s in self.path or ())

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed", "deselected")


@dataclass
class _Task:
    tid: str
    stage: str = ""
    status: str = "submitted"  # submitted | claimed | started | done | failed | released
    epoch: int = -1
    owner: str | None = None
    offer: tuple[int, str, dict[str, Any]] | None = None  # (epoch, offering worker, need)
    error: str | None = None
    kind: str | None = None
    objects: list[str] = field(default_factory=list)
    spec: bool = False


class PoolState:
    """Everything the logs say, folded in order. Thread-safe through `lock`."""

    def __init__(self, paths: PoolPaths, settings: PoolSettings) -> None:
        self.paths = paths
        self.settings = settings
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.workers: dict[str, _Worker] = {}
        self.branches: dict[str, _Branch] = {}
        self.tasks: dict[str, _Task] = {}
        self.aborted: str | None = None
        self.complete = False
        # Workers of the runs before a `resume`: their failures and aborts are void (logs are read
        # file by file, so such an event may be folded after the resume that voided it).
        self.fenced: set[str] = set()
        self._seen: dict[str, int] = {}
        self.events = 0

    # -- folding
    def apply(self, rec: Mapping[str, Any]) -> None:
        with self.lock:
            wid = str(rec["wid"])
            seq = int(rec["seq"])
            if seq <= self._seen.get(wid, 0):
                return
            self._seen[wid] = seq
            self.events += 1
            getattr(self, f"_on_{rec['ev']}", self._on_unknown)(wid, rec)
            self.changed.notify_all()

    def _on_unknown(self, wid: str, rec: Mapping[str, Any]) -> None:
        pass

    def _worker(self, wid: str) -> _Worker:
        w = self.workers.get(wid)
        if w is None:
            w = self.workers[wid] = _Worker(wid)
        return w

    def _on_worker_start(self, wid: str, rec: Mapping[str, Any]) -> None:
        w = self._worker(wid)
        w.host = str(rec.get("host", ""))
        w.cls = str(rec.get("cls", "default"))
        w.cpus = int(rec.get("cpus") or 0)
        w.gpus = int(rec.get("gpus") or 0)
        w.mem_limit = rec.get("mem_limit")

    def _on_capacity(self, wid: str, rec: Mapping[str, Any]) -> None:
        self._worker(wid).capacity = dict(rec.get("cap") or {})

    def _on_worker_drain(self, wid: str, rec: Mapping[str, Any]) -> None:
        self._worker(wid).draining = True

    def _on_worker_exit(self, wid: str, rec: Mapping[str, Any]) -> None:
        self._worker(str(rec.get("of") or wid)).exited = True

    def _on_branch_discovered(self, wid: str, rec: Mapping[str, Any]) -> None:
        b = self._branch(rec)
        if b.path is None:
            b.path = _path_from_json(rec.get("path") or [])
            b.truncated = rec.get("truncated")

    def _branch(self, rec: Mapping[str, Any]) -> _Branch:
        # Logs are read file by file, so a claim may arrive before the discovery it refers to.
        bid = str(rec.get("bid"))
        b = self.branches.get(bid)
        if b is None:
            b = self.branches[bid] = _Branch(bid, None)
        return b

    def _on_branch_claimed(self, wid: str, rec: Mapping[str, Any]) -> None:
        b = self._branch(rec)
        k = int(rec.get("k", 0))
        if b.finished or k < b.epoch:
            return
        b.epoch, b.owner, b.status = k, wid, "claimed"

    def _on_branch_released(self, wid: str, rec: Mapping[str, Any]) -> None:
        b = self._branch(rec)
        if b.finished or int(rec.get("k", -1)) != b.epoch:
            return
        b.status, b.owner = "released", None

    def _on_branch_done(self, wid: str, rec: Mapping[str, Any]) -> None:
        b = self._branch(rec)
        if b.finished or (rec.get("error") and wid in self.fenced):
            return
        if rec.get("deselected"):
            b.status = "deselected"
        else:
            b.status = "failed" if rec.get("error") else "done"
        b.error = rec.get("error")

    def _task(self, rec: Mapping[str, Any]) -> _Task:
        tid = str(rec["tid"])
        t = self.tasks.get(tid)
        if t is None:
            t = self.tasks[tid] = _Task(tid)
        return t

    def _on_task_submitted(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)
        t.stage = str(rec.get("stage", t.stage))
        t.spec = t.spec or bool(rec.get("spec"))

    def _on_task_claimed(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)
        k = int(rec.get("k", 0))
        if t.status == "done" or k < t.epoch:
            return
        t.epoch, t.owner, t.status, t.offer = k, wid, "claimed", None
        t.stage = str(rec.get("stage", t.stage))

    def _on_task_offered(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)
        k = int(rec.get("k", 0))
        if t.status == "done" or k != t.epoch:
            return
        t.offer = (k, wid, dict(rec.get("need") or {}))

    def _on_task_started(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)
        if t.status != "done" and int(rec.get("k", -1)) == t.epoch:
            t.status, t.offer = "started", None

    def _on_task_done(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)  # accepted at any epoch: its objects are checked before use
        t.status, t.objects, t.error, t.offer = "done", list(rec.get("objects") or []), None, None

    def _on_task_failed(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)
        if t.status == "done" or int(rec.get("k", -1)) < t.epoch or wid in self.fenced:
            return
        t.status, t.error, t.kind = "failed", str(rec.get("error") or "failed"), rec.get("kind")

    def _on_task_released(self, wid: str, rec: Mapping[str, Any]) -> None:
        t = self._task(rec)
        if t.status in ("done", "failed") or int(rec.get("k", -1)) != t.epoch:
            return
        t.status, t.owner, t.offer = "released", None, None

    def _on_abort(self, wid: str, rec: Mapping[str, Any]) -> None:
        if wid not in self.fenced:
            self.aborted = str(rec.get("error") or "aborted")

    def _on_resume(self, wid: str, rec: Mapping[str, Any]) -> None:
        self.fenced.update(str(w) for w in rec.get("workers") or ())
        self.aborted = None  # an older run's abort was moved aside by --resume
        for t in self.tasks.values():
            if t.status == "failed":
                t.status, t.owner = "released", None
        for b in self.branches.values():
            if b.status == "failed":
                b.status, b.owner, b.error = "released", None, None

    def _on_complete(self, wid: str, rec: Mapping[str, Any]) -> None:
        self.complete = True

    # -- liveness
    def refresh_heartbeats(self) -> None:
        now = time.monotonic()
        with self.lock:
            for w in self.workers.values():
                if w.exited:
                    continue
                try:
                    mtime = self.paths.hb(w.wid).stat().st_mtime
                except OSError:
                    mtime = None
                if mtime != w.hb_mtime:
                    w.hb_mtime, w.hb_seen = mtime, now

    def fresh(self, wid: str | None) -> bool:
        """Alive: no `worker_exit` and a heartbeat that changed within `stale_s` (our clock)."""
        if wid is None:
            return False
        with self.lock:
            w = self.workers.get(wid)
            if w is not None:
                return not w.exited and time.monotonic() - w.hb_seen <= self.settings.stale_s
        try:  # a worker we have no events of yet: fall back to the heartbeat's wall-clock age
            return time.time() - self.paths.hb(wid).stat().st_mtime <= self.settings.stale_s
        except OSError:
            return False

    def fresh_workers(self) -> list[_Worker]:
        with self.lock:
            return [w for w in self.workers.values() if self.fresh(w.wid)]

    def all_finished(self) -> bool:
        with self.lock:
            return bool(self.branches) and all(b.finished for b in self.branches.values())


# ------------------------------------------------------------------------------------- claims


def try_claim(paths: PoolPaths, kind: str, ident: str, k: int, wid: str) -> bool:
    return _link_json(paths.claim(kind, ident, k), {"wid": wid, "k": k, "t": round(time.time(), 3)})


def claim_owner(paths: PoolPaths, kind: str, ident: str, k: int) -> str | None:
    data = _read_json(paths.claim(kind, ident, k))
    return str(data["wid"]) if isinstance(data, dict) and "wid" in data else None


def superseded(paths: PoolPaths, kind: str, ident: str, k: int) -> bool:
    return paths.claim(kind, ident, k + 1).exists()


def claim_next(paths: PoolPaths, state: PoolState, kind: str, ident: str, k: int, wid: str) -> int | None:
    """Claim `e<k>`, skipping epochs whose claim file belongs to a dead worker (it claimed but
    died before logging). None if a live worker holds the epoch."""
    for _ in range(64):
        if try_claim(paths, kind, ident, k, wid):
            return k
        owner = claim_owner(paths, kind, ident, k)
        if owner is None or owner == wid or state.fresh(owner):
            return None
        k += 1
    return None


# ------------------------------------------------------------------------------------- plan


@dataclass
class PoolPlan:
    run_id: str
    paths: PoolPaths
    branches: int
    truncated: int
    workers: list[WorkerClass]
    requested: int
    needed: int | None
    max_stage_cpus: int = 1

    @property
    def total_workers(self) -> int:
        return sum(c.count for c in self.workers)


def _stage_resources_of(
    call: Mapping[str, Any], resources: Mapping[str, Any], stage_resources: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    from .resources import merge_resources, normalize_resources

    explicit = normalize_resources(call["resources"], where=f"Stage '{call['stage']}' resources") if call.get("resources") else {}
    return merge_resources(resources, stage_resources.get(call["stage"], {}), explicit)


def plan_pool(
    pipeline_fn: Callable[..., Any],
    *,
    cache: Cache,
    script: str | os.PathLike[str],
    workers: Sequence[WorkerClass],
    run_id: str | None = None,
    select: Mapping[str, Sequence[str]] | None = None,
    lazy: bool = False,
    continue_on_error: bool = False,
    resources: Mapping[str, Any] | None = None,
    stage_resources: Mapping[str, Mapping[str, Any]] | None = None,
    exclusive_stages: Sequence[str] = (),
    worker_cpus: int | None = None,
    worker_mem: str | None = None,
    idle_exit_s: float | None = None,
    script_args: Sequence[str] = (),
    run_options: Mapping[str, Any] | None = None,
) -> PoolPlan:
    """Discover the branches, size the pool and write its manifest (the submit step).

    Workers are auto-capped when no discovered branch is truncated: at most as many as the
    branches can keep busy (each branch runs one stage at a time unless lazy, needing the most
    cpus of its stages; a lazy branch may run all of its calls at once). With a truncated branch
    the requested count is kept, since the branch may fan out at run time. A stage whose `gpus`
    or `mem` no worker class can give is refused here."""
    import inspect

    from .resources import DEFAULT_RESOURCES, merge_resources
    from .driver import _discover_branch_paths, _make_config, _normalize_select, _select_paths

    if not workers:
        raise ValueError("plan_pool: no worker classes")
    run_id = run_id or new_run_id()
    paths = PoolPaths(cache.root, run_id)
    if paths.manifest.exists():
        raise ValueError(f"pool run {run_id!r} already exists; use --resume to continue it")
    selection = _normalize_select(select)
    opts = {k: v for k, v in (run_options or {}).items() if k in {
        "context_type", "executor", "build_dir", "cache_mode", "stage_cache_modes", "repeats", "warmup", "stage_repeats", "stage_warmup",
    }}
    config = _make_config(cache=cache, dry_run=True, **opts)
    takes_ctx = len(inspect.signature(pipeline_fn).parameters) > 0
    calls: list[dict[str, Any]] = []
    discovered = _discover_branch_paths(pipeline_fn, takes_ctx=takes_ctx, config=config, plan_calls=calls)
    selected = _select_paths(list(enumerate(discovered)), selection)
    chosen = {i for i, _ in selected}
    calls = [c for c in calls if c["branch"] in chosen]  # only the selected branches size the pool
    res = dict(resources or {})
    per_stage = {k: dict(v) for k, v in (stage_resources or {}).items()}

    # Refuse stages no worker class can run (static calls; later ones fail at run time).
    best_gpus = max(c.gpus for c in workers)
    gpu_stages = False
    for call in calls:
        r = _stage_resources_of(call, res, per_stage)
        gpus = int(r.get("gpus") or 0)
        gpu_stages = gpu_stages or gpus > 0
        if gpus > best_gpus:
            raise ValueError(
                f"Stage '{call['stage']}' asks for {gpus} GPU(s) but no worker class has that many; add one "
                "such as --workers 1@gpu:gpus=2"
            )
        if r.get("mem"):
            need = parse_memory_size(r["mem"])
            limits = [parse_memory_size(c.mem) if c.mem else None for c in workers]
            if worker_mem is not None:
                limits = [lim if lim is not None else parse_memory_size(worker_mem) for lim in limits]
            if all(lim is not None and need > lim for lim in limits):
                raise ValueError(
                    f"Stage '{call['stage']}' asks for mem={r['mem']} but every worker gets less; raise --mem"
                )

    # Auto-cap: the most cores the discovered branches can keep busy at once.
    requested = sum(c.count for c in workers)
    truncated = sum(1 for _, b in selected if b.truncated is not None)
    max_stage_cpus = 1
    for call in calls:
        r = merge_resources(DEFAULT_RESOURCES, _stage_resources_of(call, res, per_stage))
        max_stage_cpus = max(max_stage_cpus, int(r.get("cpus") or 1), int(call.get("threads") or 0))
    if worker_cpus is None:
        worker_cpus = max(max_stage_cpus, int(merge_resources(DEFAULT_RESOURCES, res).get("cpus") or 1))
    needed: int | None = None
    if truncated == 0 and selected:
        by_branch: dict[int, list[int]] = {}
        for call in calls:
            r = merge_resources(DEFAULT_RESOURCES, _stage_resources_of(call, res, per_stage))
            cpus = int(r.get("cpus") or 1)
            if call.get("threads"):
                cpus = max(cpus, int(call["threads"]))
            by_branch.setdefault(call["branch"], []).append(min(cpus, max(1, worker_cpus)))
        width = sum((sum(v) if lazy else max(v)) for v in by_branch.values()) if by_branch else len(selected)
        needed = max(1, math.ceil(width / max(1, worker_cpus)))
    capped: list[WorkerClass] = list(workers)
    if needed is not None and needed < requested:
        # Keep one worker of every GPU class when a stage needs GPUs; fill the rest in order.
        keep_gpu = [c for c in workers if c.gpus and gpu_stages]
        left = max(0, needed - len(keep_gpu))
        capped = []
        for c in workers:
            n = 1 if c in keep_gpu else 0
            extra = min(c.count - n, left)
            n += extra
            left -= extra
            if n > 0:
                capped.append(dataclasses.replace(c, count=n))
        if not capped:
            capped = [dataclasses.replace(workers[0], count=1)]

    paths.mkdirs()
    cache.register_pool(run_id)
    manifest = {
        "v": PROTOCOL_VERSION,
        "run_id": run_id,
        "created": time.time(),
        "script": str(Path(script).resolve()),
        "script_args": list(script_args),
        "select": selection or {},
        "lazy": bool(lazy),
        "continue_on_error": bool(continue_on_error),
        "resources": res,
        "stage_resources": per_stage,
        "exclusive_stages": sorted(exclusive_stages),
        "worker_cpus": worker_cpus,
        "worker_mem": worker_mem,
        "workers": [c.to_json() for c in capped],
        "requested_workers": requested,
        "idle_exit_s": idle_exit_s,
        "branches": len(selected),
        "truncated": truncated,
    }
    _write_json_atomic(paths.manifest, manifest)
    writer = EventWriter(paths.log(SUBMIT_WID), SUBMIT_WID)
    try:
        for _, b in selected:
            writer.emit("branch_discovered", bid=branch_id(b.path), path=_path_json(b.path), truncated=b.truncated)
    finally:
        writer.close()
    return PoolPlan(run_id, paths, len(selected), truncated, capped, requested, needed, max_stage_cpus)


def read_manifest(paths: PoolPaths) -> dict[str, Any]:
    data = _read_json(paths.manifest)
    if not isinstance(data, dict):
        raise RuntimeError(f"pool run {paths.run_id!r} has no readable manifest at {paths.manifest}")
    if data.get("v") != PROTOCOL_VERSION:
        raise RuntimeError(
            f"pool run {paths.run_id!r} was planned by protocol v{data.get('v')}; this runner speaks v{PROTOCOL_VERSION}"
        )
    return data


def load_state(paths: PoolPaths, settings: PoolSettings | None = None) -> PoolState:
    state = PoolState(paths, settings or PoolSettings.from_env())
    reader = LogReader(paths.logs, corrupt_retry_s=0.0)
    for rec in reader.poll():
        state.apply(rec)
    return state


# ------------------------------------------------------------------------------------- task specs

_NODE_LOCAL_ENV = ("TMPDIR", "SLURM_TMPDIR")


def _node_local_roots(cache: Cache) -> list[str]:
    """Paths only this node sees: `/tmp`, `/dev/shm`, `/var/tmp`, `$TMPDIR`, `$SLURM_TMPDIR` and the
    cache's ephemeral directory. `PRAXIC_POOL_NODE_LOCAL` (colon-separated) replaces the fixed
    ones (tests, whose shared cache lives under /tmp)."""
    override = os.environ.get("PRAXIC_POOL_NODE_LOCAL")
    if override is not None:
        roots = [str(Path(r).resolve()).rstrip("/") + "/" for r in override.split(":") if r]
    else:
        roots = ["/tmp/", "/dev/shm/", "/var/tmp/"]
        for key in _NODE_LOCAL_ENV:
            value = os.environ.get(key)
            if value:
                roots.append(str(Path(value).resolve()).rstrip("/") + "/")
    eph = getattr(cache, "ephemeral_dir", None)
    if eph is not None:
        roots.append(str(Path(eph).resolve()).rstrip("/") + "/")
    return roots


def _is_node_local(path: str, roots: Sequence[str]) -> bool:
    p = str(Path(path).resolve())
    return any(p.startswith(r) or p + "/" == r for r in roots)


def _input_paths(resolved: Any) -> list[str]:
    out: list[str] = []
    for value in resolved.artifacts.values():
        for art in value if isinstance(value, list) else [value]:
            out.append(str(art.path))
    return out


def _copy_template(src: Path, dst: Path, old: str, new: str) -> None:
    """Copy a staging template, replacing its own path in every text file."""
    shutil.copytree(src, dst, dirs_exist_ok=True)
    old_b, new_b = old.encode("utf-8"), new.encode("utf-8")
    for p in dst.rglob("*"):
        if p.is_file() and not p.is_symlink():
            try:
                data = p.read_bytes()
            except OSError:
                continue
            if old_b in data:
                p.write_bytes(data.replace(old_b, new_b))


def run_task_spec(
    spec: Mapping[str, Any],
    *,
    cache: Cache,
    engine: Executor,
    cancel_token: threading.Event | None,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Artifact]:
    """Execute a task another worker submitted, from its spec and template, and publish it."""
    from ._local import _oversubscription

    tmpl = str(spec["template"])
    stage_dir = cache.make_temp_path()
    try:
        _copy_template(Path(tmpl), stage_dir, tmpl, str(stage_dir))
        new = str(stage_dir)
        command = [str(a).replace(tmpl, new) for a in spec["command"]]
        env = {k: str(v).replace(tmpl, new) for k, v in (spec.get("env") or {}).items()} or None
        temp_outputs = {name: (stage_dir / rel, ext) for name, (rel, ext) in spec["outputs"].items()}
        info_path = stage_dir / "info.json"
        slot = TaskSlot(**spec["slot"], key=spec["tid"], on_event=on_event)
        request = ExecutionRequest(
            stage_name=spec["stage"],
            command=command,
            env=env,
            resources=dict(spec.get("resources") or {}),
            cancel_token=cancel_token,
            slot=slot,
        )
        m = measure(
            engine,
            request,
            repeats=int(spec["repeats"]),
            warmup=int(spec["warmup"]),
            outputs={n: p for n, (p, _) in temp_outputs.items()},
            info_path=info_path,
            hash_file=blake3_file,
        )
        over = _oversubscription(m.execution)
        if over is not None:
            m.execution.setdefault("warnings", []).append(
                f"Stage '{spec['stage']}' requested {over[0]} threads on {over[1]} usable CPUs; "
                "its timings are oversubscribed (give the job more CPUs, or fewer threads)"
            )
        objects_dir = cache.objects_dir.resolve()
        for path_text, before in spec.get("pre_signatures") or []:
            p = Path(path_text)
            if Path(before[0]).parent == objects_dir:
                if not p.is_file() or p.stat().st_size != before[2]:
                    raise RuntimeError(f"Cache object '{p}' disappeared while stage '{spec['stage']}' was running")
                continue
            if not p.is_file() or list(file_signature(p)) != list(before):
                raise RuntimeError(
                    f"File '{p}' changed while stage '{spec['stage']}' was running; "
                    "refusing to publish result under stale cache key"
                )
        return cache.store(
            request_key=spec["request_key"],
            stage_name=spec["stage"],
            code_hash=spec["code_hash"],
            inputs_spec=spec["inputs_spec"],
            settings=spec["settings"],
            temp_outputs=temp_outputs,
            info=m.info,
            execution=m.execution,
            history={"in_bytes": int(spec["slot"].get("input_bytes") or 0)},
        )
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


# ------------------------------------------------------------------------------------- worker

_CURRENT_BRANCH: contextvars.ContextVar[tuple[str, int] | None] = contextvars.ContextVar("praxic_pool_branch", default=None)


class _BranchSuperseded(BaseException):
    """This worker lost its branch claim (it was presumed dead): stop the branch quietly."""


class PoolCoordinator:
    """A worker's link to the pool, used by `RunContext._run_stage` (`state.coordinator`)."""

    def __init__(self, worker: PoolWorker) -> None:
        self.w = worker

    # -- branches found while running (RunContext.compare's sink)
    def discover(self, paths: list[tuple[Any, ...]]) -> None:
        w = self.w
        for path in paths:
            bid = branch_id(path)
            with w.state.lock:
                if bid in w.state.branches:
                    continue
            w.emit("branch_discovered", bid=bid, path=_path_json(path), truncated=None)
        w.wake()

    # -- shared stage execution
    def execute(
        self,
        ctx: Any,
        *,
        stage: Any,
        mode: Any,
        request_key: str,
        slot: TaskSlot,
        resolved: Any,
        settings: dict[str, Any],
        env: dict[str, str] | None,
        resources: Mapping[str, Any] | None,
        code_hash: str,
        repeats: int,
        warmup: int,
        pre_signatures: Mapping[Path, tuple[str, int, int, int, int]],
        local: Callable[[TaskSlot], dict[str, Artifact]],
    ) -> dict[str, Artifact]:
        w = self.w
        self._check_branch()
        roots = _node_local_roots(w.cache)
        local_only = (
            not mode.writes
            or any(_is_node_local(p, roots) for p in _input_paths(resolved))
            or any(_is_node_local(str(p), roots) for p in pre_signatures)
        )
        if local_only:
            w.engine.check_fits(slot)
            return local(slot)
        tid = task_id(request_key, mode.writes)
        if self._publish_spec(tid, ctx, stage, request_key, slot, resolved, settings, env, resources, code_hash,
                              repeats, warmup, pre_signatures):
            w.emit("task_submitted", tid=tid, stage=stage.name, spec=True)
        able_here = w.can_ever_run(slot)
        while True:
            self._check_branch()
            arts = self._wait(tid, stage, request_key, mode)
            if arts is not None:
                return arts
            with w.state.lock:
                t = w.state.tasks.get(tid)
                k0 = (t.epoch + 1) if t is not None else 0
            if not able_here:
                # Nobody here can run it: offer it at the current epoch and wait for a taker.
                if not w.class_can_run(slot):
                    raise ValueError(
                        f"Stage '{stage.name}' needs resources no worker class of this pool has "
                        f"(gpus={slot.gpus}, mem={slot.mem_bytes}); resubmit with a matching --workers class"
                    )
                k = claim_next(w.paths, w.state, "task", tid, k0, w.wid)
                if k is None:
                    continue
                w.emit("task_claimed", tid=tid, k=k, stage=stage.name)
                w.emit("task_offered", tid=tid, k=k, need=w.need_of(slot), forced=True)
                self._wait_epoch(tid, k)
                continue
            k = claim_next(w.paths, w.state, "task", tid, k0, w.wid)
            if k is None:
                continue  # someone else holds it: wait again
            w.emit("task_claimed", tid=tid, k=k, stage=stage.name)
            if mode.reads:
                try:
                    hit = w.cache.lookup(request_key, expected_outputs=stage.output_specs)
                except BaseException:
                    w.emit("task_released", tid=tid, k=k)
                    raise
                if hit is not None:  # published meanwhile (another run, or a worker we lost track of)
                    w.emit("task_done", tid=tid, k=k, objects=sorted(_object_names(hit)), cached=True)
                    return hit
            try:
                result = self._run_owned(tid, k, slot, local)
            except TaskHandedOff:
                continue  # a thief claimed e<k+1>: wait for its task_done
            if result is None:
                continue  # superseded while running: someone else has it now
            return result

    def _publish_spec(self, tid: str, ctx: Any, stage: Any, request_key: str, slot: TaskSlot, resolved: Any,
                      settings: dict[str, Any], env: dict[str, str] | None, resources: Mapping[str, Any] | None,
                      code_hash: str, repeats: int, warmup: int,
                      pre_signatures: Mapping[Path, tuple[str, int, int, int, int]]) -> bool:
        from ._local import _stage_files

        w = self.w
        spec_path = w.paths.spec(tid)
        if spec_path.exists():
            return False
        tmpl = w.paths.templates / tid[:2] / tid / uuid.uuid4().hex[:12]
        tmpl.mkdir(parents=True, exist_ok=True)
        try:
            command, temp_outputs, _ = _stage_files(stage, tmpl, tmpl, settings, resolved.artifacts)
        except Exception:
            shutil.rmtree(tmpl, ignore_errors=True)
            raise
        spec = {
            "v": PROTOCOL_VERSION,
            "tid": tid,
            "stage": stage.name,
            "request_key": request_key,
            "code_hash": code_hash,
            "inputs_spec": resolved.spec,
            "settings": settings,
            "env": env or {},
            "resources": dict(resources or {}),
            "repeats": repeats,
            "warmup": warmup,
            "template": str(tmpl),
            "command": command,
            "outputs": {n: [str(p.relative_to(tmpl)), ext] for n, (p, ext) in temp_outputs.items()},
            "pre_signatures": [[str(p), list(sig)] for p, sig in pre_signatures.items()],
            "slot": {
                "stage": slot.stage, "cpus": slot.cpus, "threads": slot.threads, "exclusive": slot.exclusive,
                "isolate": slot.isolate, "mem_bytes": slot.mem_bytes, "input_bytes": slot.input_bytes,
                "gpus": slot.gpus, "seniority": None, "est_time_s": slot.est_time_s,
            },
        }
        if _link_json(spec_path, spec):
            return True
        shutil.rmtree(tmpl, ignore_errors=True)
        return False

    def _check_branch(self) -> None:
        w = self.w
        cur = _CURRENT_BRANCH.get()
        if w.sched.cancelled:
            from .driver import _Cancelled

            raise _Cancelled()
        if w.draining:
            raise TaskReleased("the worker is draining")
        if cur is not None and cur in w.superseded_branches:
            raise _BranchSuperseded()

    def _wait(self, tid: str, stage: Any, request_key: str, mode: Any) -> dict[str, Artifact] | None:
        """Wait while a live worker owns the task. Returns its artifacts once done, or None when
        this worker should claim it (unclaimed, released, or its owner is dead)."""
        w = self.w
        with w.sched.waiting():
            while True:
                self._check_branch()
                with w.state.lock:
                    t = w.state.tasks.get(tid)
                    status = t.status if t is not None else None
                    owner = t.owner if t is not None else None
                    error, kind = (t.error, t.kind) if t is not None else (None, None)
                if status == "done":
                    hit = w.cache.lookup(request_key, expected_outputs=stage.output_specs)
                    if hit is not None:
                        return {k: dataclasses.replace(a, cached=False) for k, a in hit.items()}
                    with w.state.lock:  # its objects are gone: run it again
                        t = w.state.tasks[tid]
                        if t.status == "done":
                            t.status, t.owner = "released", None
                    return None
                if status == "failed":
                    msg = f"Stage '{stage.name}' (request {tid[:12]}) failed on another pool worker: {error}"
                    if kind == "memory":
                        raise MemoryFailure(msg)
                    raise RuntimeError(msg)
                if status is None or status == "released" or owner is None:
                    return None
                if owner != w.wid and not w.state.fresh(owner):
                    return None
                with w.state.changed:
                    w.state.changed.wait(0.25)

    def _wait_epoch(self, tid: str, k: int) -> None:
        w = self.w
        with w.sched.waiting():
            while True:
                self._check_branch()
                with w.state.lock:
                    t = w.state.tasks.get(tid)
                    if t is None or t.epoch > k or t.status in ("done", "failed", "released"):
                        return
                with w.state.changed:
                    w.state.changed.wait(0.25)

    def _run_owned(self, tid: str, k: int, slot: TaskSlot,
                   local: Callable[[TaskSlot], dict[str, Artifact]]) -> dict[str, Artifact] | None:
        w = self.w
        cur = {"k": k}  # the epoch this worker holds; it moves up when the worker takes back its offer
        offered = {"done": False, "last": 0.0}

        def on_wait() -> bool:
            with w.state.lock:
                t = w.state.tasks.get(tid)
                if t is not None and t.epoch > cur["k"]:
                    return True
            now = time.monotonic()
            if now - offered["last"] < 1.0:
                return False
            offered["last"] = now
            if superseded(w.paths, "task", tid, cur["k"]):
                return True
            if not offered["done"] and w.someone_can_run_need(w.need_of(slot)):
                offered["done"] = True
                w.emit("task_offered", tid=tid, k=cur["k"], need=w.need_of(slot))
            return False

        def on_grant() -> bool:
            """Cores are free here. An offered task may be taken by another worker at any moment
            (it links e<k+1>), so starting it here means winning that same link first: exactly
            one of the two runs it. A task never offered can't be stolen, so it just starts."""
            if not offered["done"]:
                return not superseded(w.paths, "task", tid, cur["k"])
            nxt = cur["k"] + 1
            if not try_claim(w.paths, "task", tid, nxt, w.wid):
                return False  # a thief won e<k+1>: wait for its task_done
            cur["k"] = nxt
            offered["done"] = False
            w.own_task(tid, nxt)
            w.emit("task_claimed", tid=tid, k=nxt, stage=slot.stage, reclaimed=True)
            return True

        def on_event(event: str, payload: dict[str, Any]) -> None:
            w.engine_event(tid, cur["k"])(event, payload)

        run_slot = dataclasses.replace(slot, key=tid, on_wait=on_wait, on_grant=on_grant, on_event=on_event)
        w.own_task(tid, k)
        try:
            arts = local(run_slot)
        except TaskHandedOff:
            raise
        except TaskReleased:
            if w.task_superseded(tid, cur["k"]):
                w.emit("superseded", kind="task", tid=tid, k=cur["k"])
                return None
            w.emit("task_released", tid=tid, k=cur["k"])
            raise
        except MemoryFailure as exc:
            w.emit("task_failed", tid=tid, k=cur["k"], error=str(exc), kind="memory")
            raise
        except (StageCancelled, KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:
            if type(exc).__name__ == "_Cancelled":
                raise
            w.emit("task_failed", tid=tid, k=cur["k"], error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            w.disown_task(tid)
        # Published either way; a worker that took the task over meanwhile publishes the same content.
        if superseded(w.paths, "task", tid, cur["k"]):
            w.emit("superseded", kind="task", tid=tid, k=cur["k"])
        w.emit("task_done", tid=tid, k=cur["k"], objects=sorted(_object_names(arts)))
        return arts


def _object_names(arts: Mapping[str, Artifact]) -> list[str]:
    return [Path(a.path).name for a in arts.values()]


class PoolWorker:
    """One pilot worker (see the module docstring)."""

    def __init__(
        self,
        pipeline_fn: Callable[..., Any],
        *,
        cache: Cache,
        run_id: str,
        worker_class: str | None = None,
        time_limit_s: float | None = None,
        settings: PoolSettings | None = None,
        executor: Executor | None = None,
        engine: EngineExecutor | None = None,
        run_options: Mapping[str, Any] | None = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.pipeline_fn = pipeline_fn
        self.cache = cache
        self.paths = PoolPaths(cache.root, run_id)
        self.manifest = read_manifest(self.paths)
        self.settings = settings or PoolSettings.from_env(idle_exit_s=self.manifest.get("idle_exit_s"))
        self.worker_class = worker_class or (self.manifest["workers"][0]["name"] if self.manifest.get("workers") else "default")
        self.time_limit_s = time_limit_s
        self.run_options = dict(run_options or {})
        self.wid = make_wid()
        self.state = PoolState(self.paths, self.settings)
        self._log = log or (lambda msg: print(f"[pool {self.wid}] {msg}", file=sys.stderr, flush=True))
        self._executor = executor
        self._engine = engine
        self.draining = False
        self.superseded_branches: set[tuple[str, int]] = set()
        self._owned_tasks: dict[str, int] = {}
        self._owned_branches: dict[str, int] = {}
        self._threads: list[threading.Thread] = []
        self._live_branches = 0
        self._live_tasks = 0
        self._wake = threading.Event()
        self._hb_written = time.monotonic()
        self._stop_hb = threading.Event()
        self._writer: EventWriter | None = None
        self._start = time.monotonic()
        self._exit_token: int | None = None
        self._last_cap: tuple[Any, ...] | None = None
        self._last_cap_t = 0.0
        self._idle_since: float | None = None
        self._failures: list[str] = []
        self._emit_lock = threading.Lock()
        self._reserved: tuple[str, int, dict[str, Any]] | None = None  # (tid, reserve epoch, spec)
        self._stats: dict[str, int] = {
            "branches_done": 0,
            "branches_failed": 0,
            "tasks_done": 0,
            "tasks_stolen": 0,
            "tasks_failed": 0,
            "preemptions": 0,
        }

    # -- helpers used by the coordinator
    def emit(self, ev: str, **data: Any) -> dict[str, Any]:
        assert self._writer is not None
        with self._emit_lock:  # seq order == apply order (state.apply skips seq <= seen)
            rec = self._writer.emit(ev, **data)
            self.state.apply(rec)
            if ev == "branch_done" and not data.get("deselected"):
                self._stats["branches_failed" if data.get("error") else "branches_done"] += 1
            elif ev == "task_claimed" and data.get("stolen_from"):
                self._stats["tasks_stolen"] += 1
            elif ev == "task_done" and not data.get("cached"):
                self._stats["tasks_done"] += 1
            elif ev == "task_failed":
                self._stats["tasks_failed"] += 1
            elif ev in ("task_preempted", "task_oom"):
                self._stats["preemptions"] += 1
        return rec

    def wake(self) -> None:
        self._wake.set()

    def need_of(self, slot: TaskSlot) -> dict[str, Any]:
        mem, dur = self.engine.estimates(slot)
        return {"cpus": slot.cpus, "exclusive": slot.exclusive, "gpus": slot.gpus, "mem": mem,
                "mem_contract": slot.mem_bytes, "est_s": dur}

    def can_ever_run(self, slot: TaskSlot) -> bool:
        if not self.engine.fits_worker(slot):
            return False
        left = self.time_left()
        if left is not None:
            _, dur = self.engine.estimates(slot)
            if dur is not None and dur > left - self.settings.drain_margin_s:
                return False
        return True

    def class_can_run(self, slot: TaskSlot) -> bool:
        for c in self.manifest.get("workers") or []:
            if int(c.get("gpus") or 0) >= slot.gpus:
                mem = c.get("mem") or self.manifest.get("worker_mem")
                if slot.mem_bytes is None or mem is None or parse_memory_size(mem) >= slot.mem_bytes:
                    return True
        return False

    def someone_can_run_need(self, need: Mapping[str, Any]) -> bool:
        for other in self.state.fresh_workers():
            if other.wid == self.wid or other.draining:
                continue
            cap = other.capacity
            if not cap:
                continue
            cpus_needed = cap.get("cpus", 0) if need.get("exclusive") else min(int(need.get("cpus") or 1), cap.get("cpus", 0))
            if cap.get("cpus_free", 0) < cpus_needed or cap.get("gpus_free", 0) < int(need.get("gpus") or 0):
                continue
            mem = need.get("mem_contract") or need.get("mem")
            if mem and cap.get("mem_free") is not None and cap["mem_free"] < mem:
                continue
            est, left = need.get("est_s"), cap.get("time_left")
            if est is not None and left is not None and est > left - self.settings.drain_margin_s:
                continue
            return True
        return False

    def engine_event(self, tid: str, k: int) -> Callable[[str, dict[str, Any]], None]:
        def on_event(event: str, payload: dict[str, Any]) -> None:
            if event == "task_started":
                if superseded(self.paths, "task", tid, k):
                    self.engine.release_running(lambda s, _e: s.key != tid)
                    return
                self.emit("task_started", tid=tid, k=k, cpus=payload.get("cpus"), attempt=payload.get("attempt"))
            elif event in ("task_preempted", "task_oom"):
                self.emit(event, tid=tid, k=k, **{key: v for key, v in payload.items() if key not in ("stage", "key", "session")})
        return on_event

    def own_task(self, tid: str, k: int) -> None:
        with self.state.lock:
            self._owned_tasks[tid] = k

    def disown_task(self, tid: str) -> None:
        with self.state.lock:
            self._owned_tasks.pop(tid, None)

    def task_superseded(self, tid: str, k: int) -> bool:
        return superseded(self.paths, "task", tid, k)

    def time_left(self) -> float | None:
        if self.time_limit_s is None:
            return None
        return self.time_limit_s - (time.monotonic() - self._start)

    # -- main
    def run(self) -> int:
        from .driver import _BranchConfig, _ExperimentState, _make_config, _normalize_select, _Scheduler

        self.paths.mkdirs()
        if self.paths.complete.exists():
            self._log("this pool run is already complete")
            return 0
        self.cache.register_pool(self.paths.run_id, worker=self.wid)
        self.cache.enter_pool(self.paths.run_id, self.wid)
        for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            os.environ[key] = "1"  # the worker's own glue: stages get their own counts
        if self._engine is None:
            topo = CpuTopology.detect()
            slurm_cpus = os.environ.get("SLURM_CPUS_PER_TASK")
            if slurm_cpus and slurm_cpus.isdigit() and 0 < int(slurm_cpus) < topo.size:
                self._log(f"Restricting {topo.size} available CPUs to SLURM_CPUS_PER_TASK={slurm_cpus}")
                topo = topo.restricted(topo.cpus[:int(slurm_cpus)])
            self._engine = EngineExecutor(
                self._executor or LocalExecutor(), topology=topo, history=self.cache.stage_history, gpus=detect_gpus()
            )
        self.engine = self._engine
        m = self.manifest
        self.selection = _normalize_select(m.get("select") or None)
        opts = {k: v for k, v in self.run_options.items() if k in {
            "context_type", "executor", "build_dir", "cache_mode", "stage_cache_modes", "repeats", "warmup", "stage_repeats",
            "stage_warmup", "force_cache_mode",
        }}
        self.config: _BranchConfig = _make_config(cache=self.cache, **opts)
        self.continue_on_error = bool(m.get("continue_on_error"))
        self.sched = _Scheduler(
            self.engine.cores,
            resources=m.get("resources") or {},
            stage_resources=m.get("stage_resources") or {},
            exclusive_stages=frozenset(m.get("exclusive_stages") or ()),
            executor=self.config.executor,
            engine=self.engine,
        )
        self.exp_state = _ExperimentState(lazy=bool(m.get("lazy")))
        self.exp_state.scheduler = self.sched
        self.coordinator = PoolCoordinator(self)
        self.exp_state.coordinator = self.coordinator
        self._writer = EventWriter(self.paths.log(self.wid), self.wid)
        probe = self.engine.probe
        self.emit(
            "worker_start", host=socket.gethostname(), pid=os.getpid(), job=os.environ.get("SLURM_JOB_ID"),
            cls=self.worker_class, cpus=self.engine.cores, gpus=self.engine.gpus_total,
            mem_limit=probe.limit, mem_source=probe.source, time_limit_s=self.time_limit_s,
        )
        self._log(self._start_summary())
        hb = threading.Thread(target=self._heartbeat_loop, name="praxic-pool-heartbeat", daemon=True)
        hb.start()
        old_usr1 = None
        if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGUSR1"):
            old_usr1 = signal.signal(signal.SIGUSR1, lambda *_: self._request_drain("SIGUSR1"))
        reader = LogReader(self.paths.logs, corrupt_retry_s=self.settings.corrupt_retry_s)
        code = 0
        try:
            with self.cache.lease() as lease:
                self.lease = lease
                code = self._loop(reader)
        except BaseException:
            self.sched.cancel()
            self._join()
            raise
        finally:
            self._stop_hb.set()
            if old_usr1 is not None:
                signal.signal(signal.SIGUSR1, old_usr1)
            with contextlib.suppress(Exception):
                self._log(self._exit_summary(code))
            with contextlib.suppress(Exception):
                self.emit("worker_exit", code=code)
            self.engine.shutdown()
            if self._writer is not None:
                self._writer.close()
        return code

    def _start_summary(self) -> str:
        topo = self.engine.topology
        if topo.pinnable and topo.nodes:
            numa = ", ".join(f"node{n}:{format_cpulist(cpus)}" for n, cpus in sorted(topo.nodes.items()))
            cpu_part = f"cpus={self.engine.cores} ({numa})"
        else:
            cpu_part = f"cpus={self.engine.cores} (virtual)"
        probe = self.engine.probe
        if probe.limit is not None:
            mem_part = f"mem={probe.limit / GiB:.1f} GiB ({probe.source})"
        else:
            mem_part = f"mem=none ({probe.source})"
        parts = [f"start: class={self.worker_class}", f"host={socket.gethostname()}", cpu_part]
        if self.engine.gpus_total:
            parts.append(f"gpus={self.engine.gpus_total}")
        parts.append(mem_part)
        if self.time_limit_s is not None:
            parts.append(f"wall={int(round(self.time_limit_s))}s")
        return " ".join(parts)

    def _exit_summary(self, code: int) -> str:
        elapsed = time.monotonic() - self._start
        with self._emit_lock:
            s = dict(self._stats)
        parts = [
            f"done: code={code}",
            f"elapsed={elapsed:.1f}s",
            f"branches={s['branches_done']}" + (f" ({s['branches_failed']} failed)" if s["branches_failed"] else ""),
            f"tasks={s['tasks_done']} (stolen={s['tasks_stolen']}"
            + (f", failed={s['tasks_failed']}" if s["tasks_failed"] else "")
            + ")",
        ]
        if s["preemptions"]:
            parts.append(f"preemptions={s['preemptions']}")
        peak_ws = self.engine.peak_working_set
        if peak_ws is not None:
            parts.append(f"peak_ws={peak_ws / GiB:.2f} GiB")
        return " ".join(parts)

    def _heartbeat_loop(self) -> None:
        while not self._stop_hb.wait(self.settings.heartbeat_s):
            try:
                self.paths.hb(self.wid).write_text(f"{time.time():.3f}\n", encoding="utf-8")
                self._hb_written = time.monotonic()
            except OSError:
                pass

    def _request_drain(self, why: str) -> None:
        if self.draining:
            return
        self.draining = True
        self.wake()
        self._drain_reason = why

    def _do_drain(self) -> None:
        self.emit("worker_drain", reason=getattr(self, "_drain_reason", "walltime"))
        self.engine.stop_admitting()
        left = self.time_left()

        def keep(slot: TaskSlot, elapsed: float) -> bool:
            if left is None:
                return False
            rest = self.engine.time_left_estimate(slot, elapsed)
            return rest is not None and rest <= left - self.settings.drain_margin_s

        n = self.engine.release_running(keep)
        self._log(f"draining: released {n} running task(s), stop claiming")

    def _join(self) -> None:
        for t in list(self._threads):
            while t.is_alive():
                t.join(0.25)

    def _loop(self, reader: LogReader) -> int:
        drained = False
        while True:
            for rec in reader.poll():
                self.state.apply(rec)
            self.state.refresh_heartbeats()
            self._threads = [t for t in self._threads if t.is_alive()]
            if self.state.aborted is not None or self.paths.abort.exists():
                self._log(f"abort: {self.state.aborted or 'control/abort exists'}")
                self.sched.cancel()
                self._join()
                return 1
            if self.state.complete or self.paths.complete.exists():
                self._join()
                return 0
            if time.monotonic() - self._hb_written > self.settings.revalidate_s:
                self._revalidate()
            left = self.time_left()
            if left is not None and left <= self.settings.drain_lead_s and not self.draining:
                self._request_drain("walltime")
            if self.draining and not drained:
                drained = True
                self._do_drain()
            if self.draining:
                with self.state.lock:
                    busy = self._live_branches + self._live_tasks
                if busy == 0:
                    return 0
            else:
                self._claim_branches()
                self._steal_tasks()
            self._advertise()
            if self._check_complete():
                continue
            if not self.draining and self._idle_exit():
                return 0
            self._wake.wait(self.settings.poll_s * random.uniform(0.8, 1.2))
            self._wake.clear()

    def _revalidate(self) -> None:
        with self.state.lock:
            branches = dict(self._owned_branches)
            tasks = dict(self._owned_tasks)
        for bid, k in branches.items():
            if superseded(self.paths, "branch", bid, k):
                self.superseded_branches.add((bid, k))
                self.emit("superseded", kind="branch", bid=bid, k=k)
        for tid, k in tasks.items():
            if superseded(self.paths, "task", tid, k):
                self.engine.release_running(lambda s, _e, tid=tid: s.key != tid)
                self.emit("superseded", kind="task", tid=tid, k=k)
        self._hb_written = time.monotonic()  # re-checked; the heartbeat thread takes over again

    def _claimable_branches(self) -> list[_Branch]:
        with self.state.lock:
            out = []
            for b in self.state.branches.values():
                if b.finished or b.path is None or b.bid in self._owned_branches:
                    continue
                if b.status in ("discovered", "released") or (b.status == "claimed" and not self.state.fresh(b.owner)):
                    out.append(b)
            return sorted(out, key=lambda b: b.key)

    def _claim_branches(self) -> None:
        if self._reserved is not None:
            return  # holding cores free for a reserved task of another worker
        for b in self._claimable_branches():
            with self.state.lock:
                busy = self._live_branches - self.sched.idle
            if busy >= self.sched.cores or self._live_branches >= 512:
                return
            k = claim_next(self.paths, self.state, "branch", b.bid, b.epoch + 1, self.wid)
            if k is None:
                continue
            self.emit("branch_claimed", bid=b.bid, k=k)
            with self.state.lock:
                self._owned_branches[b.bid] = k
                self._live_branches += 1
            t = threading.Thread(target=contextvars.copy_context().run, args=(self._branch_thread, b, k),
                                 name=f"praxic-pool-branch-{b.bid[:8]}", daemon=True)
            self._threads.append(t)
            t.start()

    def _branch_thread(self, b: _Branch, k: int) -> None:
        from .driver import _Cancelled, _run_branch, _SharedStageError

        _CURRENT_BRANCH.set((b.bid, k))
        try:
            result = _run_branch(
                self.pipeline_fn,
                takes_ctx=self._takes_ctx(),
                config=self.config,
                lease=self.lease,
                state=self.exp_state,
                index=-1,
                path=b.path,
                todo_stack=[],
                planned=True,
                continue_on_error=self.continue_on_error,
                truncation_reason=b.truncated,
                parallel=True,
                branch_sink=self.coordinator.discover,
                selection=self.selection,
            )
            if (b.bid, k) in self.superseded_branches or superseded(self.paths, "branch", b.bid, k):
                self.emit("superseded", kind="branch", bid=b.bid, k=k)
            elif result is None:
                self.emit("branch_done", bid=b.bid, k=k, deselected=True)
            else:
                self.emit("branch_done", bid=b.bid, k=k, error=result.error, labels=result.choice_labels)
        except TaskReleased:
            self.emit("branch_released", bid=b.bid, k=k)
        except _BranchSuperseded:
            self.emit("superseded", kind="branch", bid=b.bid, k=k)
        except _Cancelled:
            pass
        except BaseException as exc:  # noqa: BLE001 - fail fast for the whole pool
            cause = exc.cause if isinstance(exc, _SharedStageError) else exc
            error = f"{type(cause).__name__}: {cause}"
            if isinstance(cause, TaskReleased) or (self.draining and isinstance(cause, StageCancelled)):
                self.emit("branch_released", bid=b.bid, k=k)
            else:
                self.emit("branch_done", bid=b.bid, k=k, error=error)
                self._abort(f"branch {list(b.key)} failed: {error}")
        finally:
            with self.state.lock:
                self._owned_branches.pop(b.bid, None)
                self._live_branches -= 1
            self.wake()

    def _takes_ctx(self) -> bool:
        import inspect

        return len(inspect.signature(self.pipeline_fn).parameters) > 0

    def _abort(self, error: str) -> None:
        if _create_exclusive(self.paths.abort, error + "\n"):
            self.emit("abort", error=error)
        self.sched.cancel()
        self.wake()

    def _steal_tasks(self) -> None:
        """Take tasks other workers offered (they can't start them). A task that fits this worker
        but not yet its free cores is reserved (`claims/reserve`, one worker per task): this
        worker then starts no new branches until the task fits, and runs it ahead of its own
        queue (cross-worker EASY reservation)."""
        if self._reserved is not None:
            tid, _, spec = self._reserved
            with self.state.lock:
                t = self.state.tasks.get(tid)
                gone = t is None or t.offer is None or t.status in ("done", "failed")
            if gone:
                self._reserved = None
            else:
                slot = dataclasses.replace(TaskSlot(**spec["slot"], key=tid), seniority=-1.0)
                if self.engine.can_start_now(slot, ignore_queue=True):
                    self._reserved = None
                    self._take(tid, t.offer, spec, slot)  # type: ignore[union-attr]
            return
        with self.state.lock:
            offers = [
                (t.tid, t.offer) for t in self.state.tasks.values()
                if t.offer is not None and t.offer[1] != self.wid and t.owner != self.wid
                and t.status not in ("done", "failed", "started")
                and t.tid not in self._owned_tasks
            ]
        for tid, offer in offers:
            spec = _read_json(self.paths.spec(tid))
            if not isinstance(spec, dict):
                continue
            slot = TaskSlot(**spec["slot"], key=tid)
            if not self.can_ever_run(slot):
                continue
            if self.engine.can_start_now(slot):
                self._take(tid, offer, spec, slot)
                continue
            if slot.exclusive or slot.cpus > max(1, self.engine.cores // 2) or slot.gpus:
                # A big task nobody has room for: reserve this worker for it.
                if not self.someone_can_run_need(offer[2]) and claim_next(
                    self.paths, self.state, "reserve", tid, 0, self.wid
                ) is not None:
                    self._reserved = (tid, 0, spec)
                    self.emit("task_reserved", tid=tid, k=offer[0])
                    return

    def _take(self, tid: str, offer: tuple[int, str, dict[str, Any]], spec: dict[str, Any], slot: TaskSlot) -> None:
        k_off, offerer, _ = offer
        k = claim_next(self.paths, self.state, "task", tid, k_off + 1, self.wid)
        if k is None:
            return
        with self.state.lock:
            self._live_tasks += 1
            self._owned_tasks[tid] = k
        self.emit("task_claimed", tid=tid, k=k, stage=spec["stage"], stolen_from=offerer)
        spec = dict(spec, slot=dict(spec["slot"], seniority=slot.seniority))
        t = threading.Thread(target=self._run_stolen, args=(spec, k), name=f"praxic-pool-task-{tid[:8]}", daemon=True)
        self._threads.append(t)
        try:
            t.start()
        except BaseException:
            with self.state.lock:
                self._live_tasks -= 1
                self._owned_tasks.pop(tid, None)
            self.emit("task_released", tid=tid, k=k)
            raise

    def _run_stolen(self, spec: dict[str, Any], k: int) -> None:
        tid = spec["tid"]
        try:
            arts = run_task_spec(spec, cache=self.cache, engine=self.engine, cancel_token=self.sched.cancel_token,
                                 on_event=self.engine_event(tid, k))
            if superseded(self.paths, "task", tid, k):
                self.emit("superseded", kind="task", tid=tid, k=k)
            self.emit("task_done", tid=tid, k=k, objects=sorted(_object_names(arts)))
        except TaskReleased:
            self.emit("task_released", tid=tid, k=k)
        except MemoryFailure as exc:
            self.emit("task_failed", tid=tid, k=k, error=str(exc), kind="memory")
        except StageCancelled:
            pass
        except BaseException as exc:  # noqa: BLE001 - reported to the task's waiters
            if type(exc).__name__ != "_Cancelled":
                self.emit("task_failed", tid=tid, k=k, error=f"{type(exc).__name__}: {exc}")
        finally:
            with self.state.lock:
                self._live_tasks -= 1
                self._owned_tasks.pop(tid, None)
            self.wake()

    def _advertise(self) -> None:
        now = time.monotonic()
        if now - self._last_cap_t < self.settings.capacity_s:
            return
        cap = self.engine.capacity()
        left = self.time_left()
        mem_free = cap.get("mem_free")
        if mem_free is not None:
            mem_free = int(mem_free // (256 * MiB)) * 256 * MiB  # quantized: no event per byte
        payload = {
            "cpus": cap["cpus"], "cpus_free": cap["cpus_free"] if not self.draining else 0, "mem_free": mem_free,
            "gpus_free": cap["gpus_free"], "queued": cap["queued"],
            "time_left": None if left is None else int(left // 60) * 60,
        }
        key = tuple(sorted(payload.items()))
        if key == self._last_cap:
            return
        self._last_cap, self._last_cap_t = key, now
        self.emit("capacity", cap=payload)

    def _check_complete(self) -> bool:
        if not self.state.all_finished():
            return False
        with self.state.lock:
            failed = [b for b in self.state.branches.values() if b.status == "failed"]
        if failed and not self.continue_on_error:
            return False  # an abort is on its way
        if _create_exclusive(self.paths.complete, f"{time.time():.3f} {self.wid}\n"):
            self.emit("complete", branches=len(self.state.branches), failed=len(failed))
        self.state.complete = True
        return True

    def _idle_exit(self) -> bool:
        with self.state.lock:
            busy = self._live_branches + self._live_tasks
        idle = busy == 0 and not self._claimable_branches()
        now = time.monotonic()
        if not idle:
            self._idle_since = None
            return False
        if self._idle_since is None:
            self._idle_since = now
        if now - self._idle_since < self.settings.idle_exit_s:
            return False
        tokens = self._exit_tokens()
        mine = next((n for n, wid in tokens.items() if wid == self.wid), None)
        if mine is None:
            n = 0
            while not _create_exclusive(self.paths.exit_token(n), self.wid):
                n += 1
            tokens[n] = self.wid
            mine = n
        holders = {wid: n for n, wid in tokens.items()}
        for other in self.state.fresh_workers():
            if other.wid == self.wid:
                continue
            theirs = holders.get(other.wid)
            if theirs is None or theirs > mine:
                self._log(f"idle for {self.settings.idle_exit_s:.0f} s with nothing to claim: exiting (token {mine})")
                return True
        return False

    def _exit_tokens(self) -> dict[int, str]:
        out: dict[int, str] = {}
        try:
            entries = list(self.paths.control.glob("exit.*"))
        except OSError:
            return out
        for p in entries:
            try:
                out[int(p.name.split(".", 1)[1])] = p.read_text(encoding="utf-8").strip()
            except (OSError, ValueError):
                continue
        return out


# ------------------------------------------------------------------------------------- status, collect, resume


def pool_status(cache: Cache, run_id: str) -> dict[str, Any]:
    paths = PoolPaths(cache.root, run_id)
    manifest = read_manifest(paths)
    state = load_state(paths)
    state.refresh_heartbeats()
    branches: dict[str, int] = {}
    for b in state.branches.values():
        branches[b.status] = branches.get(b.status, 0) + 1
    tasks: dict[str, int] = {}
    for t in state.tasks.values():
        tasks[t.status] = tasks.get(t.status, 0) + 1
    workers = []
    now = time.time()
    for w in state.workers.values():
        if w.wid == SUBMIT_WID:
            continue
        try:
            age = now - paths.hb(w.wid).stat().st_mtime
        except OSError:
            age = None
        workers.append({"wid": w.wid, "cls": w.cls, "exited": w.exited, "heartbeat_age_s": age, "draining": w.draining})
    return {
        "run_id": run_id,
        "manifest": manifest,
        "branches": branches,
        "tasks": tasks,
        "workers": workers,
        "complete": paths.complete.exists(),
        "aborted": (paths.abort.read_text(encoding="utf-8").strip() if paths.abort.exists() else None),
    }


def collect_status(cache: Cache, run_id: str) -> tuple[bool, str]:
    """Whether the collect job may collect: `complete` exists and no `abort`."""
    paths = PoolPaths(cache.root, run_id)
    if paths.abort.exists():
        reason = paths.abort.read_text(encoding="utf-8", errors="replace").strip()
        return False, f"the pool run was aborted: {reason}"
    if not paths.complete.exists():
        st = pool_status(cache, run_id)
        return False, f"the pool run is not complete (branches: {st['branches']})"
    return True, "complete"


def resume_pool(cache: Cache, run_id: str, *, force: bool = False, settings: PoolSettings | None = None) -> dict[str, Any]:
    """Prepare a pool run for fresh workers: refuse while workers are alive (unless `force`),
    move `control/abort` aside, mark dead workers exited, and garbage-collect claims (new claims
    continue from the highest epoch in the logs)."""
    settings = settings or PoolSettings.from_env()
    paths = PoolPaths(cache.root, run_id)
    read_manifest(paths)
    if paths.complete.exists():
        raise ValueError(f"pool run {run_id!r} is already complete; collect it instead")
    state = load_state(paths, settings)
    now = time.time()
    alive = []
    for w in state.workers.values():
        if w.wid == SUBMIT_WID or w.exited:
            continue
        try:
            age = now - paths.hb(w.wid).stat().st_mtime
        except OSError:
            age = math.inf
        if age <= settings.stale_s:
            alive.append(w.wid)
    if alive and not force:
        raise ValueError(f"pool run {run_id!r} still has live workers ({', '.join(alive)}); wait or pass --force")
    moved = None
    if paths.abort.exists():
        moved = paths.control / f"abort.{int(now)}"
        os.replace(paths.abort, moved)
    writer = EventWriter(paths.log(SUBMIT_WID), SUBMIT_WID)
    try:
        for w in state.workers.values():
            if w.wid != SUBMIT_WID and not w.exited:
                writer.emit("worker_exit", of=w.wid, reason="resume")
        writer.emit("resume", moved_abort=str(moved) if moved else None,
                    workers=sorted(w for w in state.workers if w != SUBMIT_WID))
    finally:
        writer.close()
    removed = 0
    for kind in ("branch", "task", "reserve"):
        d = paths.claims / kind
        if d.is_dir():
            removed += sum(1 for _ in d.rglob("*.e*"))
            shutil.rmtree(d, ignore_errors=True)
    for token in paths.control.glob("exit.*"):
        token.unlink(missing_ok=True)
    cache.register_pool(run_id)
    paths.live.touch()
    return {"run_id": run_id, "dead_workers": [w for w in state.workers if w != SUBMIT_WID],
            "claims_removed": removed, "abort_moved_to": str(moved) if moved else None}

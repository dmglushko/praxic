"""Loop-free Compare(...) replay driver: branch exploration, cached stage execution, the dataflow
scheduler shared by parallel local runs and pool workers, and scoped lazy stage futures."""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import functools
import inspect
import os
import re
import shutil
import signal
import threading
import time
from collections import deque
from collections.abc import Collection, Hashable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Generic, Optional, TypeVar, Union

from .benchmark import measure
from .cache import (
    Artifact,
    Cache,
    CacheLease,
    CacheMode,
    DryRunPlaceholderError,
    _PlaceholderMapping,
    _PlaceholderPath,
    file_signature,
    normalize_cache_mode,
)
from .engine import EngineExecutor, TaskHandedOff, TaskReleased, TaskSlot, detect_gpus
from .executor import ExecutionRequest, Executor, LocalExecutor, StageCancelled
from .hashing import blake3_file, blake3_json, canonical_json, normalize_integral_floats
from .memory import parse_memory_size
from .report import BranchResult, ExperimentReport, StageTrace
from .stages import Stage, StageCall

__all__ = [
    "BranchResult",
    "CacheMissError",
    "Compare",
    "DryRunPlaceholderError",
    "ExperimentReport",
    "PendingArtifact",
    "RunContext",
    "StageTrace",
    "compare",
    "run_experiment",
]


class CacheMissError(RuntimeError):
    """Raised when `require_cached=True` and a stage output is not found in the cache."""

    def __init__(self, stage_name: str, request_key: str) -> None:
        self.stage_name = stage_name
        self.request_key = request_key
        super().__init__(
            f"Stage '{stage_name}' (request {request_key[:12]}) is not in the cache and execution is disabled"
        )


_SAFE_OUT_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")

T = TypeVar("T")

_ACTIVE_RUN: contextvars.ContextVar[RunContext | None] = contextvars.ContextVar("praxic_active_run", default=None)

# The label `run.stage_group(...)` attaches to the stage traces recorded inside its block. A
# ContextVar (not a RunContext attribute) so branch threads and lazy calls each see their own.
_STAGE_GROUP: contextvars.ContextVar[str | None] = contextvars.ContextVar("praxic_stage_group", default=None)

_PathLike = Union[Artifact, str, "os.PathLike[str]"]
InputValue = Optional[Union[_PathLike, Sequence[_PathLike]]]


@dataclass(frozen=True)
class _ChoiceStep:
    """Recorded choice-site expectation used to detect non-deterministic replays."""

    name: str
    index: int
    label: str
    num_options: int


class Compare(Generic[T]):
    """Declarative choice object for branching without writing explicit loops.

    Examples:
        Compare(["P1", "P2"], name="assembly")
        Compare({"coarse": ("coarse.msh", 1e-4), "fine": ("fine.msh", 1e-6)}, name="case")
    """

    def __init__(self, options: Sequence[T] | Mapping[str, T], *, name: str | None = None) -> None:
        self.name = name
        if isinstance(options, Mapping):
            self.labels = [str(k) for k in options.keys()]
            self.values: list[T] = list(options.values())
        else:
            if isinstance(options, (str, bytes)):
                raise TypeError("Compare options must be a sequence of choices, not a single string/bytes")
            self.values = list(options)
            self.labels = [str(v) for v in self.values]
        if not self.values:
            raise ValueError("Compare requires at least one option")


class _Cancelled(BaseException):
    """Stops a branch of a parallel run once another branch failed or the run was interrupted
    (a `BaseException`, so a pipeline's `except Exception:` can't swallow it)."""


def _stage_files(
    stage: Stage,
    stage_dir: Path,
    out_root: Path,
    settings: Mapping[str, Any],
    inputs: Mapping[str, Any],
) -> tuple[list[str], dict[str, tuple[Path, str]], Path]:
    """Lay out one stage execution in `stage_dir`: output paths (in `out_root`), `info.json`,
    the optional `config.json`, and the command (`Stage.build_command` may write more files
    there, e.g. a Python stage's call file). Returns `(command, temp_outputs, info_path)`."""
    temp_outputs: dict[str, tuple[Path, str]] = {}
    for idx, (name, ext) in enumerate(stage.output_specs.items()):
        safe_name = _SAFE_OUT_NAME_RE.sub("_", name).strip("._") or "out"
        temp_outputs[name] = (out_root / f"{idx}_{safe_name}{ext}", ext)
    info_tmp = stage_dir / "info.json"
    config_tmp: Path | None = None
    if stage.uses_config_file:
        config_tmp = stage_dir / "config.json"
        config_tmp.write_text(canonical_json(settings) + "\n", encoding="utf-8")
    call = StageCall(
        executable=stage.executable,
        inputs=inputs,
        outputs={name: p for name, (p, _) in temp_outputs.items()},
        info_path=info_tmp,
        settings=dict(settings),
        config_path=config_tmp,
    )
    return list(stage.build_command(call)), temp_outputs, info_tmp


class _Deselected(BaseException):
    """A branch reached a selected `compare()` (`select=`) with none of the selected labels."""


class _SharedStageError(RuntimeError):
    """A shared stage failed in the branch (or pool worker) that executed it, or an input of a lazy
    stage call failed; carries the producer's original error."""

    def __init__(self, message: str, cause: BaseException) -> None:
        super().__init__(message)
        self.cause = cause


@dataclass
class _InFlight:
    """A stage request one branch of a parallel run is executing; others wait on `done`.

    `writes`: the execution publishes to the cache (`use`/`refresh`). Only such an execution
    satisfies a caller whose mode writes; any satisfies one that doesn't."""

    writes: bool
    done: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None


class _Scheduler:
    """Branch dispatch and cancellation of a parallel run (`cores=N` locally, or a pool worker).

    Cores, NUMA placement and memory are the engine's (`engine.EngineExecutor`): a stage's
    `ExecutionRequest` carries a `TaskSlot` and the engine admits it (EASY backfill, memory
    gating), pins it and supervises it. `cancel()` stops new stages, wakes every waiter and kills
    the running stages through the engine; `fail(exc)` records the error that stops the run first
    and cancels it. `idle` counts branch threads waiting for another branch's stage (holding no
    cores), so the dispatcher can start more branches in their place.
    """

    def __init__(
        self,
        cores: int,
        *,
        resources: Mapping[str, Any],
        stage_resources: Mapping[str, Mapping[str, Any]],
        exclusive_stages: frozenset[str],
        executor: Executor,
        engine: EngineExecutor | None = None,
        history: Callable[[str], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.engine = engine if engine is not None else EngineExecutor(
            executor, cores=cores, history=history, gpus=detect_gpus()
        )
        self.cores = self.engine.cores
        self.error: BaseException | None = None
        self.resources = resources
        self.stage_resources = stage_resources
        self.exclusive_stages = exclusive_stages
        self.executor = executor
        self.cancel_token = threading.Event()
        self.dispatch = threading.Condition()  # guards `idle` and the dispatcher's own counters
        self.idle = 0

    @property
    def cancelled(self) -> bool:
        return self.cancel_token.is_set()

    def fail(self, exc: BaseException) -> None:
        """Cancel the run, keeping `exc` as its error unless it was already stopped."""
        with self.dispatch:
            if self.error is None and not self.cancelled:
                self.error = exc
        self.cancel()

    def cancel(self) -> None:
        if self.cancel_token.is_set():
            return
        self.cancel_token.set()
        with self.dispatch:
            self.dispatch.notify_all()
        self.engine.cancel(self.cancel_token)

    @contextlib.contextmanager
    def waiting(self) -> Iterator[None]:
        """Count this branch thread as idle (waiting for work another branch or worker does)."""
        with self.dispatch:
            self.idle += 1
            self.dispatch.notify_all()
        try:
            yield
        finally:
            with self.dispatch:
                self.idle -= 1
                self.dispatch.notify_all()

    def wait_for(self, flight: _InFlight, stage_name: str, request_key: str) -> None:
        """Wait, holding no cores, until another branch finished executing the same request."""
        with self.waiting():
            while not flight.done.wait(0.25):
                if self.cancelled:
                    raise _Cancelled()
        err = flight.error
        if err is None:
            return
        if self.cancelled or isinstance(err, (_Cancelled, StageCancelled, KeyboardInterrupt, SystemExit)):
            raise _Cancelled()
        raise _SharedStageError(
            f"Stage '{stage_name}' (request {request_key[:12]}) failed in another branch running the same "
            f"request: {type(err).__name__}: {err}",
            err,
        ) from err


@dataclass
class _ExperimentState:
    """State shared by every branch of one `run_experiment` call (or one pool worker).

    - `executed`: outputs of every stage request executed (or planned, in a dry run) during this
      experiment, keyed by `request_key`. Later branches reuse them instead of re-running a shared
      prefix stage under `refresh` / `off` / `read_only`-miss.
    - `stages`: `Stage` objects built by the project helpers in `stages.py`, keyed by helper key.
    - `in_flight`, `scheduler`: only in a parallel run: the requests being executed right now
      (keyed by request key and whether the execution writes the cache), and the dispatcher.
    - `coordinator`: a pool worker's link to the other workers (`pool.PoolCoordinator`): shared
      tasks, offered tasks and dynamically discovered branches go through it.
    - `hits`: cache hits already looked up during this experiment, keyed by `request_key`. A
      later call of the same request reuses the hit instead of another `Cache.lookup` (lock, JSON
      read, stats, touches): a shared prefix (an AMR reference chain) used by every branch is
      looked up once per experiment, not once per branch. The experiment lease pins the objects.
    - `lazy`: wrap every branch in `run.lazy()` (`run_experiment(lazy=True)`).
    `lock` guards the dicts, since a parallel run's branches share them across threads.
    """

    executed: dict[str, dict[str, Artifact]] = field(default_factory=dict)
    hits: dict[str, dict[str, Artifact]] = field(default_factory=dict)
    stages: dict[Hashable, Stage] = field(default_factory=dict)
    in_flight: dict[tuple[str, bool], _InFlight] = field(default_factory=dict)  # (request_key, writes)
    scheduler: _Scheduler | None = None
    coordinator: Any = None
    lazy: bool = False
    plan_calls: list[dict[str, Any]] | None = None  # stage calls seen by a pool's planning discovery
    plan_branch: int = 0  # the discovery branch those calls belong to
    lock: threading.RLock = field(default_factory=threading.RLock)


# ---------------------------------------------------------------------------------- lazy futures

_PENDING_FIELDS = frozenset({"path", "content_id", "request_key", "cached", "size_bytes", "info", "execution"})


class _LazyNode:
    """One deferred stage call of a lazy scope: resolves once its parents did and it ran."""

    def __init__(self, stage_name: str, step: int) -> None:
        self.stage_name = stage_name
        self.step = step
        self.done = threading.Event()
        self.outputs: dict[str, Artifact] | None = None
        self.error: BaseException | None = None
        self.thread: threading.Thread | None = None

    def result(self) -> dict[str, Artifact]:
        while not self.done.wait(0.25):
            pass
        if self.error is not None:
            raise self.error
        assert self.outputs is not None
        return self.outputs


class PendingArtifact(Artifact):
    """An output of a stage call made inside `run.lazy()`, before the stage finished.

    `name`, `stage` and `ext` are known at once; reading `path`, `content_id`, `info`,
    `execution`, `size_bytes`, `cached` or `request_key` (or `os.fspath(artifact)`) blocks until
    the stage finished and raises its error if it failed. Passing it to another `run_stage` call
    defers that call until this one resolved. `resolve()` returns the plain `Artifact`."""

    def __init__(self, node: _LazyNode, name: str, stage: str, ext: str | None) -> None:
        super().__init__(path=Path("<pending>"), content_id=f"pending:{stage}:{name}", name=name, stage=stage, ext=ext)
        object.__setattr__(self, "_node", node)

    def __getattribute__(self, attr: str) -> Any:
        if attr in _PENDING_FIELDS:
            return getattr(object.__getattribute__(self, "resolve")(), attr)
        return object.__getattribute__(self, attr)

    def resolve(self) -> Artifact:
        node: _LazyNode = object.__getattribute__(self, "_node")
        name = object.__getattribute__(self, "name")
        return node.result()[name]

    @property
    def ready(self) -> bool:
        return object.__getattribute__(self, "_node").done.is_set()

    def __fspath__(self) -> str:
        return os.fspath(self.resolve().path)

    def __repr__(self) -> str:
        node: _LazyNode = object.__getattribute__(self, "_node")
        state = "failed" if node.error is not None else ("done" if node.done.is_set() else "pending")
        return f"<PendingArtifact {object.__getattribute__(self, 'stage')}:{object.__getattribute__(self, 'name')} {state}>"

    def __eq__(self, other: object) -> bool:
        return self is other or (isinstance(other, Artifact) and self.resolve() == (
            other.resolve() if isinstance(other, PendingArtifact) else other))

    def __hash__(self) -> int:
        return hash(self.resolve())


def _resolve_pending(value: Any) -> Any:
    """`value` with every `PendingArtifact` (in dicts, lists and tuples) replaced by its result."""
    if isinstance(value, PendingArtifact):
        return value.resolve()
    if isinstance(value, dict):
        return {k: _resolve_pending(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_pending(v) for v in value]
    if isinstance(value, tuple) and not hasattr(value, "_fields"):
        return tuple(_resolve_pending(v) for v in value)
    return value


def _pending_in(value: Any) -> list[PendingArtifact]:
    out: list[PendingArtifact] = []

    def walk(v: Any) -> None:
        if isinstance(v, PendingArtifact):
            out.append(v)
        elif isinstance(v, Mapping):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(value)
    return out


@dataclass(frozen=True)
class _BranchConfig:
    """Experiment-wide settings handed to every `RunContext`."""

    context_type: type[RunContext]
    cache: Cache
    executor: Executor
    build_dir: Path | str | None
    cache_mode: CacheMode | None
    stage_cache_modes: Mapping[str, CacheMode]
    repeats: int
    warmup: int
    stage_repeats: Mapping[str, int]
    stage_warmup: Mapping[str, int]
    dry_run: bool
    require_cached: bool = False
    force_cache_mode: CacheMode | None = None
    skip_cache_lookup: bool = False
    probe_cache: bool = False


class _NullLease:
    """No-op lease for cache-free discovery and read-only counting."""

    @property
    def object_names(self) -> frozenset[str]:
        return frozenset()

    def pin(self, names: Any, *, _locked: bool = False) -> None:
        pass

    def begin_ephemeral_scope(self) -> None:
        pass


@dataclass(frozen=True)
class _DiscoveredBranch:
    """One branch path found by discovery, plus why it stopped early if it hit a placeholder read."""

    path: tuple[_ChoiceStep, ...]
    truncated: str | None = None


@dataclass(frozen=True)
class _ResolvedInputs:
    artifacts: dict[str, Artifact | list[Artifact]]
    spec: dict[str, Any]
    watched_paths: list[Path]
    has_placeholder: bool


def _validate_repeats(repeats: int, warmup: int, where: str = "") -> None:
    if repeats < 1:
        raise ValueError(f"repeats{where} must be >= 1, got {repeats}")
    if warmup < 0:
        raise ValueError(f"warmup{where} must be >= 0, got {warmup}")


def _single_or_dict(artifacts: dict[str, Artifact]) -> Artifact | dict[str, Artifact]:
    return artifacts["out"] if len(artifacts) == 1 and "out" in artifacts else artifacts


def _is_dry_run_placeholder(art: Artifact) -> bool:
    return art.content_id.startswith("dryrun:")


THREAD_ENV_KEYS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
"""The thread-count variables `run_stage(..., threads=N)` sets."""


def _thread_count(key: str, value: str) -> int:
    """A `*_NUM_THREADS` value as a thread count; `OMP_NUM_THREADS` may list nested levels (`4,2`),
    of which the first is the count started at once."""
    parts = [p.strip() for p in value.split(",")] if key == "OMP_NUM_THREADS" else [value.strip()]
    if not all(p.isdigit() and int(p) > 0 for p in parts):
        raise ValueError(f"Stage env {key} must be a positive integer, got {value!r}")
    return int(parts[0])


def _apply_threads(env: dict[str, str] | None, threads: int | None) -> tuple[dict[str, str] | None, int | None]:
    """Add `threads=` to a stage's env and return it with the most threads any of its
    `THREAD_ENV_KEYS` asks for (`None` when it sets none: the stage inherits the job's)."""
    if threads is not None:
        if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
            raise ValueError(f"threads must be a positive integer, got {threads!r}")
        env = dict(env or {})
        for key in THREAD_ENV_KEYS:
            if key in env and env[key].strip() != str(threads):
                raise ValueError(f"threads={threads} contradicts env {key}={env[key]!r}; set the thread count once")
            env[key] = str(threads)
    counts = [_thread_count(k, env[k]) for k in THREAD_ENV_KEYS if env and k in env]
    return env, (max(counts) if counts else None)


def _oversubscription(execution: Mapping[str, Any]) -> tuple[int, int] | None:
    """`(threads, cpus)` when the measured run started more threads than it had CPUs, from the
    executor's own host metadata (the stage's effective env, inherited or set)."""
    host = execution.get("environment")
    if not isinstance(host, Mapping):
        return None
    cpus = host.get("cpu_count")
    threading_env = host.get("threading")
    if not isinstance(cpus, int) or isinstance(cpus, bool) or cpus < 1 or not isinstance(threading_env, Mapping):
        return None
    counts = []
    for key in THREAD_ENV_KEYS:
        try:
            counts.append(_thread_count(key, str(threading_env[key])))
        except (KeyError, ValueError):
            continue
    threads = max(counts, default=0)
    return (threads, cpus) if threads > cpus else None


def _explicit_cpus(resources: Mapping[str, Any] | None) -> int | None:
    """The `cpus` a call's own `resources=` asks for, if it is a valid count (`resources.py` validates)."""
    value = (resources or {}).get("cpus")
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except ValueError:
        return None


class RunContext:
    """Execution context for a single branch inside `run_experiment`.

    Applications can subclass this to provide domain methods and a default cache.
    Pass the subclass as `context_type` for both discovery and execution.
    """

    cache_type = Cache

    def __init__(
        self,
        *,
        cache: Cache,
        executor: Executor,
        build_dir: Path | str | None,
        path: tuple[_ChoiceStep, ...],
        todo_stack: list[tuple[_ChoiceStep, ...]],
        lease: CacheLease | _NullLease,
        cache_mode: CacheMode | None = None,
        stage_cache_modes: Mapping[str, CacheMode] | None = None,
        default_repeats: int = 1,
        default_warmup: int = 0,
        stage_repeats: Mapping[str, int] | None = None,
        stage_warmup: Mapping[str, int] | None = None,
        dry_run: bool = False,
        require_cached: bool = False,
        state: _ExperimentState | None = None,
        force_cache_mode: CacheMode | None = None,
        skip_cache_lookup: bool = False,
        probe_cache: bool = False,
        planned: bool = False,
        truncation_reason: str | None = None,
        branch_sink: Callable[[list[tuple[_ChoiceStep, ...]]], None] | None = None,
        selection: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        self.cache = cache
        self.executor = executor
        self.build_dir = build_dir
        self._path = path
        self._prefix: list[_ChoiceStep] = []
        self._todo_stack = todo_stack
        self._step = 0
        self._lease = lease
        self._cache_mode = cache_mode
        self._stage_cache_modes: dict[str, CacheMode] = dict(stage_cache_modes) if stage_cache_modes else {}
        self._default_repeats = default_repeats
        self._default_warmup = default_warmup
        self._stage_repeats: dict[str, int] = dict(stage_repeats) if stage_repeats else {}
        self._stage_warmup: dict[str, int] = dict(stage_warmup) if stage_warmup else {}
        self.dry_run = dry_run
        self._require_cached = require_cached
        self._force_cache_mode = force_cache_mode
        self._skip_cache_lookup = skip_cache_lookup
        self._probe_cache = probe_cache
        self._planned = planned
        self._truncation_reason = truncation_reason
        self._last_placeholder_stage: str | None = None
        self._state = state if state is not None else _ExperimentState()
        self.choices: dict[str, Any] = {}
        self.choice_labels: dict[str, str] = {}
        self.trace: list[StageTrace] = []
        self._stage_calls = 0
        self._replay_hint = ""  # appended to replay errors of runs that plan their branches first
        # Where a planned branch (parallel, pool, `select=`) sends the sibling paths of a compare()
        # discovery didn't see; `selection` keeps only selected labels there.
        self._branch_sink = branch_sink
        self._selection: dict[str, list[str]] = {k: list(v) for k, v in (selection or {}).items()}
        self._lazy_scopes: list[list[_LazyNode]] = []
        self._trace_lock = threading.Lock()

    @classmethod
    def _for_branch(
        cls,
        config: _BranchConfig,
        *,
        path: tuple[_ChoiceStep, ...],
        todo_stack: list[tuple[_ChoiceStep, ...]],
        lease: CacheLease | _NullLease,
        state: _ExperimentState,
        planned: bool = False,
        truncation_reason: str | None = None,
        branch_sink: Callable[[list[tuple[_ChoiceStep, ...]]], None] | None = None,
        selection: Mapping[str, Sequence[str]] | None = None,
    ) -> RunContext:
        return cls(
            cache=config.cache,
            executor=config.executor,
            build_dir=config.build_dir,
            path=path,
            todo_stack=todo_stack,
            lease=lease,
            cache_mode=config.cache_mode,
            stage_cache_modes=config.stage_cache_modes,
            default_repeats=config.repeats,
            default_warmup=config.warmup,
            stage_repeats=config.stage_repeats,
            stage_warmup=config.stage_warmup,
            dry_run=config.dry_run,
            require_cached=config.require_cached,
            state=state,
            force_cache_mode=config.force_cache_mode,
            skip_cache_lookup=config.skip_cache_lookup,
            probe_cache=config.probe_cache,
            planned=planned,
            truncation_reason=truncation_reason,
            branch_sink=branch_sink,
            selection=selection,
        )

    # ------------------------------------------------------------------ choices

    def compare(
        self,
        name_or_options: str | Sequence[Any] | Mapping[str, Any] | Compare[Any],
        options: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Select one option on this branch and automatically schedule all remaining options."""
        if isinstance(name_or_options, Compare):
            if options is not None:
                raise TypeError("Expected compare(Compare(...)), compare(options), or compare(name, options)")
            spec = name_or_options
        elif isinstance(name_or_options, str) and options is not None:
            spec = Compare(options, name=name_or_options)
        elif options is None:
            spec = Compare(name_or_options)  # type: ignore[arg-type]
        else:
            raise TypeError("Expected compare(Compare(...)), compare(options), or compare(name, options)")

        choice_name = spec.name if spec.name is not None else f"choice_{self._step}"
        if choice_name in self.choices:
            raise ValueError(
                f"Duplicate compare() name '{choice_name}' in the same branch; use distinct names for each choice site"
            )

        if self._step < len(self._path):
            expected = self._path[self._step]
            if (
                choice_name != expected.name
                or len(spec.values) != expected.num_options
                or expected.index >= len(spec.values)
                or spec.labels[expected.index] != expected.label
            ):
                raise RuntimeError(
                    f"Non-deterministic compare() replay at step {self._step}: "
                    f"expected ({expected.name!r}, idx={expected.index}, label={expected.label!r}, n={expected.num_options}), "
                    f"got ({choice_name!r}, n={len(spec.values)}, labels={spec.labels!r}){self._replay_hint}"
                )
            idx = expected.index
            chosen_step = expected
        elif self._planned and self._branch_sink is not None:
            # A compare() the dry-run discovery didn't see (it follows a stage-output read): take
            # the first (selected) option here and queue the siblings as new branches.
            allowed = list(range(len(spec.values)))
            if choice_name in self._selection:
                allowed = [i for i, label in enumerate(spec.labels) if label in self._selection[choice_name]]
                if not allowed:
                    raise _Deselected()
            idx = allowed[0]
            chosen_step = _ChoiceStep(choice_name, idx, spec.labels[idx], len(spec.values))
            siblings = [
                tuple(self._prefix) + (_ChoiceStep(choice_name, i, spec.labels[i], len(spec.values)),)
                for i in allowed[1:]
            ]
            if siblings:
                self._branch_sink(siblings)
        elif self._planned:
            raise RuntimeError(
                f"Unplanned compare({choice_name!r}) at step {self._step}: the dry-run discovery of this "
                f"run didn't see it{self._replay_hint}"
            )
        else:
            idx = 0
            chosen_step = _ChoiceStep(choice_name, 0, spec.labels[0], len(spec.values))
            # Push remaining options in reverse order so DFS pops them in natural user order.
            for other_idx in range(len(spec.values) - 1, 0, -1):
                other_step = _ChoiceStep(choice_name, other_idx, spec.labels[other_idx], len(spec.values))
                self._todo_stack.append(tuple(self._prefix) + (other_step,))

        self._prefix.append(chosen_step)
        self._step += 1
        value = spec.values[idx]
        self.choices[choice_name] = value
        self.choice_labels[choice_name] = spec.labels[idx]
        return value

    # ------------------------------------------------------------------ helpers

    def raw_file(self, path: str | os.PathLike[str], *, name: str = "file") -> Artifact:
        """Wrap an external file on disk as a content-hashed Artifact."""
        return self.cache.raw_file(path, name=name)

    def get_stage(self, key: Hashable, factory: Callable[[Path | str | None], Stage]) -> Stage:
        """Return the experiment-wide `Stage` for `key`, building it once via `factory(build_dir)`."""
        with self._state.lock:
            stage = self._state.stages.get(key)
            if stage is None:
                stage = factory(self.build_dir)
                self._state.stages[key] = stage
            return stage

    def _pin_if_cached_object(self, art: Artifact) -> None:
        if art.path.parent == self.cache.objects_dir:
            self._lease.pin([art.path.name])

    def _resolve_cache_mode(
        self,
        stage: Stage,
        cache: CacheMode | str | bool | None,
        use_cache: bool | None,
    ) -> CacheMode:
        """`force_cache_mode` > per-call > `stage_cache_modes[stage]` > experiment `cache_mode` > `Stage.default_cache`."""
        if cache is not None and use_cache is not None:
            raise ValueError("Pass either 'cache' or 'use_cache', not both")
        if self._force_cache_mode is not None:
            return self._force_cache_mode
        if cache is not None:
            return normalize_cache_mode(cache)
        if use_cache is not None:
            return normalize_cache_mode(use_cache)
        if stage.name in self._stage_cache_modes:
            return self._stage_cache_modes[stage.name]
        if self._cache_mode is not None:
            return self._cache_mode
        return normalize_cache_mode(stage.default_cache)

    def _resolve_repeats(self, stage: Stage, repeats: int | None, warmup: int | None) -> tuple[int, int]:
        """Per-call > `stage_repeats` / `stage_warmup`[stage] > experiment `repeats` / `warmup`."""
        n_repeats = repeats if repeats is not None else self._stage_repeats.get(stage.name, self._default_repeats)
        n_warmup = warmup if warmup is not None else self._stage_warmup.get(stage.name, self._default_warmup)
        _validate_repeats(n_repeats, n_warmup, f" for stage '{stage.name}'")
        return n_repeats, n_warmup

    def _resolve_inputs(self, inputs: Mapping[str, InputValue]) -> _ResolvedInputs:
        artifacts: dict[str, Artifact | list[Artifact]] = {}
        spec: dict[str, Any] = {}
        watched: list[Path] = []
        has_placeholder = False

        def resolve_one(key: str, value: Any) -> Artifact:
            nonlocal has_placeholder
            if isinstance(value, Artifact):
                if _is_dry_run_placeholder(value):
                    has_placeholder = True
                else:
                    self._pin_if_cached_object(value)
                    watched.append(value.path)
                return value
            if isinstance(value, (str, os.PathLike)):
                art = self.raw_file(value, name=key)
                watched.append(art.path)
                return art
            raise TypeError(f"Unsupported input type for '{key}': {type(value).__name__}")

        for key, raw_val in dict(inputs).items():
            if raw_val is None:
                continue
            if isinstance(raw_val, (Artifact, str, os.PathLike)):
                art = resolve_one(key, raw_val)
                artifacts[key] = art
                spec[key] = art.content_id
            elif isinstance(raw_val, Sequence) and not isinstance(raw_val, (bytes, bytearray)):
                arts = [resolve_one(key, item) for item in raw_val]
                artifacts[key] = arts
                spec[key] = [a.content_id for a in arts]
            else:
                raise TypeError(f"Unsupported input type for '{key}': {type(raw_val).__name__}")
        return _ResolvedInputs(artifacts, spec, watched, has_placeholder)

    def _record(
        self,
        stage: Stage,
        artifacts: dict[str, Artifact],
        *,
        request_key: str | None,
        settings: dict[str, Any],
        identity: dict[str, Any],
        mode: CacheMode,
        cached: bool = False,
        reused: bool = False,
        trace_slot: int | None = None,
        group: str | None = None,
    ) -> Artifact | dict[str, Artifact]:
        first = next(iter(artifacts.values()))
        execution = first.execution if isinstance(first.execution, dict) else {}
        info = first.info if isinstance(first.info, dict) else {}
        is_placeholder = _is_dry_run_placeholder(first)

        time_s = execution.get("info_time_s")
        if not isinstance(time_s, (int, float)) or isinstance(time_s, bool):
            bench = execution.get("benchmark")
            i_stats = bench.get("info_time_s") if isinstance(bench, dict) else None
            time_s = i_stats.get("median") if isinstance(i_stats, dict) else info.get("time")
        if not isinstance(time_s, (int, float)) or isinstance(time_s, bool):
            time_s = None
        # Warnings the runner noticed (nondeterminism, oversubscription), then those the stage reported.
        runner_warnings = execution.get("warnings")
        warnings = [str(w) for w in runner_warnings] if isinstance(runner_warnings, list) else []
        stage_warnings = info.get("warnings")
        if isinstance(stage_warnings, list):
            warnings.extend(str(w) for w in stage_warnings)

        trace = (
            StageTrace(
                stage=stage.name,
                cached=cached,
                reused=reused,
                request_key=request_key,
                content_ids={k: a.content_id for k, a in artifacts.items()},
                settings=settings,
                time_s=float(time_s) if time_s is not None else None,
                wall_time_s=float(execution.get("wall_time_s", 0.0) or 0.0),
                max_rss_kb=execution.get("max_rss_kb"),
                info=info,
                execution=execution,
                warnings=warnings,
                dry_run=self.dry_run or is_placeholder,
                outputs=dict(artifacts),
                group=group,
                request_identity=identity,
                cache_mode=mode.value,
            )
        )
        with self._trace_lock:
            if trace_slot is None:
                self.trace.append(trace)
            else:
                self.trace[trace_slot] = trace  # a lazy call keeps its place in call order
        return _single_or_dict(artifacts)

    def _earlier_hit(self, request_key: str) -> dict[str, Artifact] | None:
        """A cache hit for `request_key` found earlier in this experiment, if its objects are still
        on disk. A request this experiment executed itself goes through the normal lookup, so a
        fresh publish (`refresh`) is never shadowed by an older hit."""
        with self._state.lock:
            if request_key in self._state.executed:
                return None
            prior = self._state.hits.get(request_key)
            if prior is None:
                return None
            if not all(art.path.is_file() for art in prior.values()):
                del self._state.hits[request_key]
                return None
            return prior

    def _reusable(
        self, request_key: str, *, placeholders: bool, published: bool = False
    ) -> dict[str, Artifact] | None:
        """Outputs of the same request executed earlier in this experiment, if still on disk.

        Dry-run placeholders count only when `placeholders` (a dry-run call); a call that really
        executes must never "reuse" a placeholder. `published`:
        only outputs that went to the cache count (a parallel run's call whose mode writes)."""
        with self._state.lock:
            prior = self._state.executed.get(request_key)
            if prior is None:
                return None
            if published and any(a.request_key is None for a in prior.values()):
                return None
            for art in prior.values():
                if _is_dry_run_placeholder(art):
                    if not placeholders:
                        return None
                    continue
                if not art.path.is_file():
                    del self._state.executed[request_key]
                    return None
        for art in prior.values():  # outside the state lock: pinning takes the cache lock
            if not _is_dry_run_placeholder(art):
                self._pin_if_cached_object(art)
        return prior

    # ------------------------------------------------------------------ stage execution

    def run_stage(
        self,
        stage: Stage,
        *,
        inputs: Mapping[str, InputValue] = (),  # type: ignore[assignment]
        settings: Mapping[str, Any] | None = None,
        cache: CacheMode | str | bool | None = None,
        use_cache: bool | None = None,
        repeats: int | None = None,
        warmup: int | None = None,
        env: Mapping[str, str] | None = None,
        resources: Mapping[str, Any] | None = None,
        threads: int | None = None,
        exclusive: bool = False,
        isolate: str | None = None,
        wait: bool = False,
    ) -> Artifact | dict[str, Artifact]:
        """Run a stage with content-addressed caching, 4-mode control, repeats, and dry-run.

        Lookup order: persistent cache (if the mode reads it) -> outputs of the same request
        already executed earlier in this experiment -> execute. A cache hit is used whatever
        `repeats` it was measured with; pass `cache="refresh"` to re-measure.

        `threads=N` sets `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS` and `MKL_NUM_THREADS` to N in
        the stage's `env`, so the thread count is part of the request key, and makes the task's
        cpus at least N. Without it (and without those keys in `env`) the stage inherits
        the job's thread count and its cache entry is reused whatever that count was. A call whose
        own `resources=` gives fewer cpus than its env's thread count is refused.

        In a parallel run (`run_experiment(cores=N)` or a pool worker), the stage holds
        `min(cpus, N)` cores while it runs (cpus from `resources` < `stage_resources` <
        this call's `resources=`, raised to `threads=`), pinned inside one NUMA node, and gets that
        many threads unless its env sets them; `exclusive=True` makes it hold all N cores, so it
        runs alone, and `isolate="numa"|"socket"|"node"` holds whole NUMA nodes / sockets / the
        node (for clean benchmarks). A thread count above N is refused there, even on a cache hit.

        Inside `with run.lazy():` (in a parallel run) the call returns `PendingArtifact`s at once
        and runs in the background as soon as its pending inputs resolved; `wait=True` runs it
        eagerly there.
        """
        if not isinstance(exclusive, bool):
            raise TypeError(f"exclusive must be True or False, got {exclusive!r}")
        if isolate is not None:
            from .topology import ISOLATE_LEVELS

            if isolate not in ISOLATE_LEVELS:
                raise ValueError(f"isolate must be one of {', '.join(ISOLATE_LEVELS)} or None, got {isolate!r}")
        options = dict(
            settings=settings, cache=cache, use_cache=use_cache, repeats=repeats, warmup=warmup, env=env,
            resources=resources, threads=threads, exclusive=exclusive, isolate=isolate,
        )
        if self._lazy_scopes and not wait and self._lazy_enabled():
            return self._run_stage_lazy(stage, inputs, options)
        if _pending_in(dict(inputs) if inputs else {}):
            inputs = _resolve_pending(dict(inputs))
        step = self._stage_calls
        self._stage_calls += 1
        return self._run_stage(stage, inputs=inputs, step=step, **options)

    @contextlib.contextmanager
    def stage_group(self, name: str) -> Iterator[RunContext]:
        """Label the stage traces recorded inside the block with `group=name`.

        Analysis tables sum grouped stage times under `group_<name>_time_s` instead of
        `stage_<stage>_time_s`, so e.g. a reference solve (`run.stage_group("reference")`) does
        not inflate the timed pipeline's Solve/Assemble columns. The group is a label on the
        trace only: it is not part of the request key, so cached results are shared with
        ungrouped calls. Blocks nest (the innermost name wins) and are safe across threads.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"stage_group name must be a non-empty string, got {name!r}")
        token = _STAGE_GROUP.set(name)
        try:
            yield self
        finally:
            _STAGE_GROUP.reset(token)

    # ------------------------------------------------------------------ lazy scopes

    def _lazy_enabled(self) -> bool:
        """Lazy calls run in the background only in a parallel run (elsewhere they run eagerly)."""
        return self._state.scheduler is not None and not self.dry_run

    @contextlib.contextmanager
    def lazy(self) -> Iterator[RunContext]:
        """Run the `run_stage` calls of the block as a dataflow graph.

        Inside the block a call returns `PendingArtifact` futures at once; a call whose inputs
        are pending runs when they resolved, so independent calls (e.g. the evaluations of every
        AMR cycle) run in parallel under the core budget. Reading a pending output blocks until it
        is ready. Leaving the block waits for every call made in it and raises the first error (in
        call order); a failed call's dependants fail with it. Stage traces keep call order.
        Outside a parallel run (and in dry runs) the calls simply run eagerly."""
        scope: list[_LazyNode] = []
        self._lazy_scopes.append(scope)
        failed = False
        try:
            yield self
        except BaseException:
            failed = True
            raise
        finally:
            self._lazy_scopes.remove(scope)
            first: BaseException | None = None
            for node in sorted(scope, key=lambda n: n.step):
                while not node.done.wait(0.25):
                    pass
                if node.error is not None and first is None:
                    first = node.error
            if first is not None and not failed:
                raise first

    def wait(self, value: Any) -> Any:
        """`value` with every `PendingArtifact` in it (dicts, lists, tuples) resolved; raises the
        error of a failed one."""
        return _resolve_pending(value)

    def _run_stage_lazy(self, stage: Stage, inputs: Mapping[str, InputValue], options: dict[str, Any]) -> Any:
        step = self._stage_calls
        self._stage_calls += 1
        with self._trace_lock:
            slot = len(self.trace)
            self.trace.append(None)  # type: ignore[arg-type]  # filled when the call finished
        # Raw file inputs are hashed now, so the call sees the file as it was when made; the
        # signature taken here is what the drift check before publishing compares against.
        raw_inputs: dict[str, Any] = {}
        raw_signatures: dict[Path, tuple[str, int, int, int, int]] = {}
        for key, value in dict(inputs).items():
            items = value if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)) else None
            def snap(v: Any) -> Any:
                if isinstance(v, (str, os.PathLike)) and not isinstance(v, Artifact):
                    art = self.raw_file(v, name=key)
                    raw_signatures[art.path] = file_signature(art.path)
                    return art
                return v
            raw_inputs[key] = [snap(v) for v in items] if items is not None else snap(value)
        node = _LazyNode(stage.name, step)
        self._lazy_scopes[-1].append(node)
        outputs = {
            name: PendingArtifact(node, name, stage.name, ext) for name, ext in stage.output_specs.items()
        }

        def run() -> None:
            try:
                parents = _pending_in(raw_inputs)
                for parent in parents:
                    try:
                        parent.resolve()
                    except BaseException as exc:  # noqa: BLE001 - the dependant fails with its input
                        if isinstance(exc, _Cancelled):
                            raise
                        cause = exc.cause if isinstance(exc, _SharedStageError) else exc
                        raise _SharedStageError(
                            f"Stage '{stage.name}' did not run: its input from stage "
                            f"'{object.__getattribute__(parent, 'stage')}' failed: {type(cause).__name__}: {cause}",
                            cause,
                        ) from exc
                resolved = _resolve_pending(raw_inputs)
                result = self._run_stage(
                    stage, inputs=resolved, step=step, trace_slot=slot,
                    raw_signatures=raw_signatures, **options,
                )
                node.outputs = result if isinstance(result, dict) else {next(iter(stage.output_specs)): result}
            except BaseException as exc:  # noqa: BLE001 - raised where the output is read
                node.error = exc  # its trace slot stays empty (an eager failure records none either)
            finally:
                node.done.set()

        t = threading.Thread(target=contextvars.copy_context().run, args=(run,),
                             name=f"praxic-lazy-{stage.name}-{step}", daemon=True)
        node.thread = t
        t.start()
        return _single_or_dict(outputs)  # type: ignore[arg-type]

    def _run_stage(
        self,
        stage: Stage,
        *,
        inputs: Mapping[str, InputValue],
        settings: Mapping[str, Any] | None,
        cache: CacheMode | str | bool | None,
        use_cache: bool | None,
        repeats: int | None,
        warmup: int | None,
        env: Mapping[str, str] | None,
        resources: Mapping[str, Any] | None,
        threads: int | None,
        step: int,
        exclusive: bool = False,
        isolate: str | None = None,
        trace_slot: int | None = None,
        raw_signatures: Mapping[Path, tuple[str, int, int, int, int]] | None = None,
    ) -> Artifact | dict[str, Artifact]:
        if self._state.scheduler is not None and self._state.scheduler.cancelled:
            raise _Cancelled()
        mode = self._resolve_cache_mode(stage, cache, use_cache)
        dry_run = self.dry_run
        n_repeats, n_warmup = self._resolve_repeats(stage, repeats, warmup)
        resolved = self._resolve_inputs(inputs)
        watched = resolved.watched_paths + stage.tracked_code_files()
        watched.extend(path for _, path in stage.tracked_shared_libs())
        pre_signatures = {p: file_signature(p) for p in watched}
        if raw_signatures:
            pre_signatures.update({p: sig for p, sig in raw_signatures.items() if p in pre_signatures})

        settings_dict = dict(settings) if settings is not None else {}
        env_dict, env_threads = _apply_threads(self._normalize_env(env), threads)
        cpus = _explicit_cpus(resources)
        if env_threads is not None and cpus is not None and cpus < env_threads:
            raise ValueError(
                f"Stage '{stage.name}' asks for {env_threads} threads but resources cpus={cpus}; "
                "give it at least as many cpus as threads"
            )
        code = stage.code_identity(self.cache)
        code_hash = blake3_json(code)
        request_key = Cache.compute_request_key(
            stage.name,
            code_hash,
            resolved.spec,
            settings_dict,
            output_specs=stage.output_specs,
            env=env_dict,
            normalize_settings=stage.normalize_settings,
        )

        # A parallel local run checks the stage's cores and threads before any cache hit, so a bad
        # declaration fails the same way on a cold and a warm cache.
        sched = self._state.scheduler
        local = (
            self._local_cost(sched, stage, resources, env_threads, threads is not None, exclusive)
            if sched is not None
            else None
        )
        # The group is read here, in the caller's context, and never enters the request key.
        identity = {
            "code": code,
            "inputs": resolved.spec,
            "settings_hash": blake3_json(normalize_integral_floats(settings_dict) if stage.normalize_settings else settings_dict),
            "output_specs": dict(stage.output_specs),
            "env_hash": blake3_json(env_dict or {}),
        }
        record = functools.partial(
            self._record, trace_slot=trace_slot, group=_STAGE_GROUP.get(),
            identity=identity, mode=mode,
        )

        # In a parallel run, a request another branch is executing and publishing wins over an
        # old cache entry: a `use` call joins a running `refresh` instead of reading stale data.
        joining = False
        if sched is not None and mode.reads:
            with self._state.lock:
                joining = (request_key, True) in self._state.in_flight
        if mode.reads and not self._skip_cache_lookup and not resolved.has_placeholder and not joining:
            hit = self._earlier_hit(request_key)
            if hit is None:
                if self._probe_cache:
                    hit = self.cache.probe(request_key, expected_outputs=stage.output_specs)
                else:
                    hit = self.cache.lookup(request_key, expected_outputs=stage.output_specs, lease=self._lease)
                if hit is not None:
                    with self._state.lock:
                        self._state.hits.setdefault(request_key, hit)
            if hit is not None:
                return record(stage, hit, request_key=request_key, settings=settings_dict, cached=True)

        # In a parallel run, a call whose mode writes reuses only published outputs, so it still
        # publishes when an `off` branch ran the same request first.
        prior = self._reusable(request_key, placeholders=dry_run, published=sched is not None and mode.writes)
        if prior is not None:
            first = next(iter(prior.values()))
            if _is_dry_run_placeholder(first):
                self._last_placeholder_stage = stage.name
            return record(stage, prior, request_key=first.request_key, settings=settings_dict, reused=True)

        if dry_run and self._state.plan_calls is not None:
            self._state.plan_calls.append({
                "branch": self._state.plan_branch,
                "stage": stage.name,
                "resources": dict(resources) if resources is not None else None,
                "threads": env_threads,
                "exclusive": bool(exclusive),
            })
        if dry_run:
            from .plan_preview import note_request
            note_request(request_key, stage.name, resources, env_threads, exclusive,
                         n_repeats + n_warmup, resolved.has_placeholder)
            artifacts = self._placeholders(stage, request_key)
            self._state.executed[request_key] = artifacts
            self._last_placeholder_stage = stage.name
            return record(stage, artifacts, request_key=request_key, settings=settings_dict)

        if self._require_cached:
            raise CacheMissError(stage.name, request_key)

        def execute(
            exec_env: dict[str, str] | None = env_dict,
            cancel_token: threading.Event | None = None,
            slot: TaskSlot | None = None,
        ) -> dict[str, Artifact]:
            return self._execute(
                stage,
                mode=mode,
                resolved=resolved,
                settings=settings_dict,
                env=exec_env,
                resources=resources,
                code_hash=code_hash,
                request_key=request_key,
                repeats=n_repeats,
                warmup=n_warmup,
                pre_signatures=pre_signatures,
                cancel_token=cancel_token,
                slot=slot,
            )

        if sched is not None:
            assert local is not None
            cost, n_threads = local
            # Runtime-only thread counts: kept out of the request key.
            exec_env = dict(env_dict or {})
            for key in THREAD_ENV_KEYS:
                exec_env.setdefault(key, str(n_threads))
            slot = self._task_slot(sched, stage, resources, cost, n_threads, exclusive, isolate, resolved, request_key)
            coordinator = self._state.coordinator

            def run_with_engine() -> dict[str, Artifact]:
                if coordinator is not None:
                    return coordinator.execute(
                        self, stage=stage, mode=mode, request_key=request_key, slot=slot, resolved=resolved,
                        settings=settings_dict, env=exec_env, resources=resources, code_hash=code_hash,
                        repeats=n_repeats, warmup=n_warmup, pre_signatures=pre_signatures,
                        local=lambda s=slot: execute(exec_env, sched.cancel_token, s),
                    )
                return execute(exec_env, sched.cancel_token, slot)

            artifacts, reused = self._execute_once(sched, stage, request_key, mode.writes, run_with_engine)
            if reused:
                first = next(iter(artifacts.values()))
                return record(stage, artifacts, request_key=first.request_key, settings=settings_dict, reused=True)
        else:
            artifacts = execute()
            with self._state.lock:
                self._state.executed[request_key] = artifacts
        return record(
            stage, artifacts, request_key=request_key if mode.writes else None, settings=settings_dict
        )

    @staticmethod
    def _local_cost(
        sched: _Scheduler,
        stage: Stage,
        resources: Mapping[str, Any] | None,
        env_threads: int | None,
        threads_floor: bool,
        exclusive: bool,
    ) -> tuple[int, int]:
        """`(cores held, threads)` of a stage in a parallel local run. Its cpus resolve as
        1 < `resources` < `stage_resources[stage]` < the call's `resources=`); `threads=`
        raises them unless the call's own `resources=` sets cpus. It gets `min(cpus, cores)`
        threads and holds as many cores, or all of them when exclusive. An explicit thread count
        (`threads=` or an env `*_NUM_THREADS`) above `cores` is refused: it is part of the request
        key, so it can't be lowered to fit."""
        from .resources import normalize_resources

        if env_threads is not None and env_threads > sched.cores:
            raise ValueError(
                f"Stage '{stage.name}' asks for {env_threads} threads (threads= or *_NUM_THREADS in its env) "
                f"but this parallel run has cores={sched.cores}; raise cores or lower the thread count"
            )

        explicit = normalize_resources(resources, where=f"Stage '{stage.name}' resources") if resources else {}
        if "cpus" in explicit:
            cpus = explicit["cpus"]  # at least the env's thread count (checked by the caller)
        else:
            configured = sched.stage_resources.get(stage.name, {}).get("cpus", sched.resources.get("cpus"))
            cpus = configured if configured is not None else 1
            if env_threads is not None and env_threads > cpus:
                if threads_floor or configured is None:
                    cpus = env_threads
                else:
                    raise ValueError(
                        f"Stage '{stage.name}' asks for {env_threads} threads but resources cpus={cpus}; "
                        "give it at least as many cpus as threads"
                    )
        n_threads = min(cpus, sched.cores)
        if exclusive or stage.name in sched.exclusive_stages:
            return sched.cores, n_threads
        return n_threads, n_threads

    @staticmethod
    def _task_slot(
        sched: _Scheduler,
        stage: Stage,
        resources: Mapping[str, Any] | None,
        cost: int,
        n_threads: int,
        exclusive: bool,
        isolate: str | None,
        resolved: _ResolvedInputs,
        request_key: str,
    ) -> TaskSlot:
        """The engine's view of a stage call. A memory contract is only an explicit `mem` (or a
        `mem_per_cpu` times cpus) of the stage's `stage_resources` or the call's `resources=`: the
        experiment-wide `resources` size the workers, never a single task."""
        from .resources import merge_resources, normalize_resources

        explicit = normalize_resources(resources, where=f"Stage '{stage.name}' resources") if resources else {}
        merged = merge_resources(sched.stage_resources.get(stage.name, {}), explicit)
        mem: int | None = None
        if merged.get("mem") is not None:
            mem = parse_memory_size(merged["mem"])
        elif merged.get("mem_per_cpu") is not None:
            mem = parse_memory_size(merged["mem_per_cpu"]) * max(1, n_threads)
        input_bytes = 0
        for value in resolved.artifacts.values():
            for art in value if isinstance(value, list) else [value]:
                if not _is_dry_run_placeholder(art):
                    input_bytes += int(art.size_bytes or 0)
        return TaskSlot(
            stage=stage.name,
            cpus=n_threads,
            threads=n_threads,
            exclusive=exclusive or stage.name in sched.exclusive_stages,
            isolate=isolate if isolate is not None else merged.get("isolate"),
            mem_bytes=mem,
            input_bytes=input_bytes,
            gpus=int(merged.get("gpus") or 0),
            key=request_key,
        )

    def _execute_once(
        self,
        sched: _Scheduler,
        stage: Stage,
        request_key: str,
        writes: bool,
        run: Callable[[], dict[str, Artifact]],
    ) -> tuple[dict[str, Artifact], bool]:
        """Execute a request once across the branches of a parallel local run.

        Returns `(outputs, reused)`. A branch making a request another branch is executing waits
        for it, holding no cores, then reuses its outputs; if that execution failed, the error
        is raised here too (or `_Cancelled`, when the run is being stopped). A call whose mode
        `writes` waits only for (and reuses only) an execution that publishes to the cache."""
        state = self._state
        while True:
            if sched.cancelled:
                raise _Cancelled()
            prior = self._reusable(request_key, placeholders=False, published=writes)
            if prior is not None:
                return prior, True
            with state.lock:
                published = state.executed.get(request_key)
                if published is not None and not (writes and any(a.request_key is None for a in published.values())):
                    continue  # published meanwhile: check it again
                flight = state.in_flight.get((request_key, True))
                if flight is None and not writes:
                    flight = state.in_flight.get((request_key, False))
                owner = flight is None
                if flight is None:
                    flight = state.in_flight[(request_key, writes)] = _InFlight(writes)
            if not owner:
                sched.wait_for(flight, stage.name, request_key)
                continue
            try:
                artifacts = run()
                with state.lock:
                    existing = state.executed.get(request_key)
                    if writes or existing is None or any(a.request_key is None for a in existing.values()):
                        state.executed[request_key] = artifacts
            except BaseException as exc:
                if isinstance(exc, StageCancelled) and sched.cancelled:
                    flight.error = _Cancelled()
                    raise _Cancelled() from None
                flight.error = exc
                raise
            finally:
                with state.lock:
                    state.in_flight.pop((request_key, writes), None)
                flight.done.set()
            return artifacts, False

    @staticmethod
    def _normalize_env(env: Mapping[str, str] | None) -> dict[str, str] | None:
        if env is None:
            return None
        out: dict[str, str] = {}
        for k, v in env.items():
            if not isinstance(k, str):
                raise TypeError(f"Stage env keys must be str, got {type(k).__name__}")
            out[k] = str(v)
        return out

    @staticmethod
    def _placeholders(stage: Stage, request_key: str) -> dict[str, Artifact]:
        """Synthetic outputs for a dry run: deterministic ids so downstream request keys are stable."""
        return {
            out_name: Artifact(
                path=_PlaceholderPath("<dry-run>", stage.name, f"{out_name}{ext}"),
                content_id=f"dryrun:{request_key}:{out_name}",
                name=out_name,
                stage=stage.name,
                request_key=request_key,
                cached=False,
                size_bytes=0,
                info=_PlaceholderMapping(stage.name, out_name, "info"),
                execution=_PlaceholderMapping(stage.name, out_name, "execution"),
                ext=ext,
            )
            for out_name, ext in stage.output_specs.items()
        }

    def _execute(
        self,
        stage: Stage,
        *,
        mode: CacheMode,
        resolved: _ResolvedInputs,
        settings: dict[str, Any],
        env: dict[str, str] | None,
        resources: Mapping[str, Any] | None,
        code_hash: str,
        request_key: str,
        repeats: int,
        warmup: int,
        pre_signatures: Mapping[Path, tuple[str, int, int, int, int]],
        cancel_token: threading.Event | None = None,
        slot: TaskSlot | None = None,
    ) -> dict[str, Artifact]:
        """Run warmup + measured repeats, then publish to the cache (or keep as ephemeral outputs).

        `env` is what the process gets, which in a parallel run may hold more than the request
        key's env (runtime thread counts). `slot` routes the execution through the engine."""
        # Runner-owned staging directory ensures sibling temp files created by stage binaries
        # (for instance, intermediate files) are wiped together if the stage fails or gets SIGTERM.
        stage_dir = self.cache.make_temp_path()
        ephemeral_dir: Path | None = None if mode.writes else self.cache.make_ephemeral_path()
        try:
            stage_dir.mkdir(parents=True, exist_ok=False)
            if ephemeral_dir is not None:
                ephemeral_dir.mkdir(parents=True, exist_ok=False)
            out_root = stage_dir if mode.writes else ephemeral_dir
            assert out_root is not None
            command, temp_outputs, info_tmp = _stage_files(stage, stage_dir, out_root, settings, resolved.artifacts)
            output_paths = {name: p for name, (p, _) in temp_outputs.items()}
            request = ExecutionRequest(
                stage_name=stage.name,
                command=command,
                env=env,
                resources=dict(resources) if resources is not None else {},
                cancel_token=cancel_token,
                slot=slot,
            )
            sched = self._state.scheduler
            m = measure(
                sched.engine if slot is not None and sched is not None else self.executor,
                request,
                repeats=repeats,
                warmup=warmup,
                outputs=output_paths,
                info_path=info_tmp,
                hash_file=blake3_file,
            )
            over = _oversubscription(m.execution)
            if over is not None:
                m.execution.setdefault("warnings", []).append(
                    f"Stage '{stage.name}' requested {over[0]} threads on {over[1]} usable CPUs; "
                    "its timings are oversubscribed (give the job more CPUs, or fewer threads)"
                )

            if not mode.writes:
                expected = {p.resolve() for p in output_paths.values()}
                assert ephemeral_dir is not None
                for stray in list(ephemeral_dir.iterdir()):
                    if stray.resolve() not in expected:
                        if stray.is_dir() and not stray.is_symlink():
                            shutil.rmtree(stray, ignore_errors=True)
                        else:
                            stray.unlink(missing_ok=True)
                return self._ephemeral_artifacts(stage, output_paths, m.info, m.execution)

            # Refuse to publish under a stale key if an input or the binary changed mid-run.
            # A cache object is named by its content, but other processes touch it (LRU) or
            # re-publish identical content, which changes its mtime, ctime or inode; for those
            # only its presence and size are checked.
            objects_dir = self.cache.objects_dir.resolve()
            for p, before in pre_signatures.items():
                if Path(before[0]).parent == objects_dir:
                    if not p.is_file() or p.stat().st_size != before[2]:
                        raise RuntimeError(f"Cache object '{p}' disappeared while stage '{stage.name}' was running")
                    continue
                if not p.is_file() or file_signature(p) != before:
                    raise RuntimeError(
                        f"File '{p}' changed while stage '{stage.name}' was running; "
                        "refusing to publish result under stale cache key"
                    )
            return self.cache.store(
                request_key=request_key,
                stage_name=stage.name,
                code_hash=code_hash,
                inputs_spec=resolved.spec,
                settings=settings,
                temp_outputs=temp_outputs,
                info=m.info,
                execution=m.execution,
                lease=self._lease,
                history={"in_bytes": sum(int(a.size_bytes or 0) for v in resolved.artifacts.values()
                                         for a in (v if isinstance(v, list) else [v]))},
            )
        except BaseException:  # also SystemExit from SIGTERM: don't leave staged/ephemeral outputs behind
            if ephemeral_dir is not None:
                shutil.rmtree(ephemeral_dir, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    def _ephemeral_artifacts(
        self,
        stage: Stage,
        output_paths: Mapping[str, Path],
        info: dict[str, Any],
        execution: dict[str, Any],
    ) -> dict[str, Artifact]:
        artifacts: dict[str, Artifact] = {}
        for out_name, out_path in output_paths.items():
            if not out_path.is_file():
                raise RuntimeError(f"Stage '{stage.name}' did not produce expected output '{out_name}' at {out_path}")
            artifacts[out_name] = Artifact(
                path=out_path,
                content_id=self.cache.hash_file(out_path),
                name=out_name,
                stage=stage.name,
                request_key=None,
                cached=False,
                size_bytes=out_path.stat().st_size,
                info=info,
                execution=execution,
                ext=stage.output_specs.get(out_name),
            )
        return artifacts


def compare(
    name_or_options: str | Sequence[Any] | Mapping[str, Any] | Compare[Any],
    options: Sequence[Any] | Mapping[str, Any] | None = None,
) -> Any:
    """Module-level `compare(...)` usable inside any function executed by `run_experiment`."""
    ctx = _ACTIVE_RUN.get()
    if ctx is None:
        raise RuntimeError("compare() can only be called inside run_experiment(...)")
    return ctx.compare(name_or_options, options)


def _normalize_select(select: Mapping[str, str | Sequence[str]] | None) -> dict[str, list[str]]:
    """`{"mesh": "fine"}` / `{"mesh": ["coarse", "fine"]}` -> `{"mesh": ["fine"]}` / both labels."""
    if not select:
        return {}
    out: dict[str, list[str]] = {}
    for name, labels in select.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"select names must be non-empty strings, got {name!r}")
        values = [labels] if isinstance(labels, str) else list(labels)
        if not values or not all(isinstance(v, str) for v in values):
            raise ValueError(f"select[{name!r}] must be a label or a non-empty list of labels, got {labels!r}")
        out[name] = list(dict.fromkeys(values))
    return out


def _select_paths(
    indexed: list[tuple[int, _DiscoveredBranch]],
    selection: Mapping[str, Sequence[str]],
) -> list[tuple[int, _DiscoveredBranch]]:
    """Keep branches whose every selected choice has an allowed label; reject unknown names/labels.

    A branch that never reaches a selected choice (it sits behind an `if`) is left out. A branch
    that discovery truncated at a stage-output read before a selected choice is kept: it is run,
    and its `compare()` is filtered when the run reaches it (dynamic discovery).
    """
    if not selection:
        return indexed
    seen: dict[str, list[str]] = {}
    truncated_branches = [(idx, b.truncated) for idx, b in indexed if b.truncated is not None]
    for _, branch in indexed:
        for step in branch.path:
            labels = seen.setdefault(step.name, [])
            if step.label not in labels:
                labels.append(step.label)
    for name, labels in selection.items():
        if name not in seen:
            if truncated_branches:
                continue  # may sit behind a stage-output read: checked when the run reaches it
            known = ", ".join(repr(n) for n in seen) or "none"
            raise ValueError(f"select: this experiment has no compare() named {name!r} (choices: {known})")
        unknown = [label for label in labels if label not in seen[name]]
        if unknown and not truncated_branches:
            raise ValueError(
                f"select: compare({name!r}) has no option labelled {', '.join(map(repr, unknown))} "
                f"(labels: {', '.join(map(repr, seen[name]))})"
            )
    kept = []
    for index, branch in indexed:
        labels = {step.name: step.label for step in branch.path}
        if all(labels[name] in allowed for name, allowed in selection.items() if name in labels) and (
            branch.truncated is not None or all(name in labels for name in selection)
        ):
            kept.append((index, branch))
    if not kept:
        raise ValueError(f"select: no branch matches {dict(selection)!r}")
    return kept


def _call_pipeline(pipeline_fn: Callable[..., Any], ctx: RunContext, takes_ctx: bool, path: tuple[_ChoiceStep, ...]) -> Any:
    token = _ACTIVE_RUN.set(ctx)
    try:
        if ctx._state.lazy and ctx._lazy_enabled():
            with ctx.lazy():
                result = pipeline_fn(ctx) if takes_ctx else pipeline_fn()
            result = _resolve_pending(result)
        else:
            result = pipeline_fn(ctx) if takes_ctx else pipeline_fn()
            if _pending_in(result):
                result = _resolve_pending(result)
        with ctx._trace_lock:
            ctx.trace[:] = [t for t in ctx.trace if t is not None]  # slots of failed lazy calls
        if ctx._step < len(path):
            raise RuntimeError(
                f"Non-deterministic compare() replay: branch returned early at step {ctx._step} "
                f"without reaching queued choice '{path[ctx._step].name}'{ctx._replay_hint}"
            )
        return result
    finally:
        _ACTIVE_RUN.reset(token)


def _call_dry_run_pipeline(
    pipeline_fn: Callable[..., Any],
    ctx: RunContext,
    takes_ctx: bool,
    path: tuple[_ChoiceStep, ...],
) -> tuple[Any, str | None]:
    """Run one branch in dry-run mode, stopping cleanly on a `DryRunPlaceholderError` after replay."""
    try:
        return _call_pipeline(pipeline_fn, ctx, takes_ctx, path), None
    except DryRunPlaceholderError as exc:
        if ctx._step < len(path):
            raise RuntimeError(
                f"Non-deterministic compare() replay: dry run hit {exc.summary} at step {ctx._step} "
                f"before reaching queued choice '{path[ctx._step].name}'"
            ) from exc
        return None, exc.summary
    except Exception as exc:
        if ctx._last_placeholder_stage is not None:
            exc.add_note(
                f"raised during dry run after stage '{ctx._last_placeholder_stage}' returned a placeholder; "
                "if this code reads its output via str(path) or a subprocess, guard it with `if not run.dry_run:`"
            )
        raise


def _discover_branch_paths(
    pipeline_fn: Callable[..., Any],
    *,
    takes_ctx: bool,
    config: _BranchConfig,
    plan_calls: list[dict[str, Any]] | None = None,
) -> list[_DiscoveredBranch]:
    """Discover all branch choice paths via a cache-free, zero-execution dry-run pass.

    Skips cache lookups and leases so every pool worker and the submit step see the exact same
    branches regardless of cache state, and avoids lock contention at startup. A branch that reads
    a stage output stops there (`truncated`); its later `compare()`s are found when it runs.
    """
    discovery = dataclasses.replace(
        config,
        cache_mode=CacheMode.READ_ONLY,
        dry_run=True,
        require_cached=False,
        skip_cache_lookup=True,
    )
    state = _ExperimentState(plan_calls=plan_calls)
    null_lease = _NullLease()
    todo_stack: list[tuple[_ChoiceStep, ...]] = [()]
    discovered: list[_DiscoveredBranch] = []
    while todo_stack:
        path = todo_stack.pop()
        state.plan_branch = len(discovered)
        ctx = discovery.context_type._for_branch(discovery, path=path, todo_stack=todo_stack, lease=null_lease, state=state)
        _, stopped = _call_dry_run_pipeline(pipeline_fn, ctx, takes_ctx, path)
        discovered.append(_DiscoveredBranch(tuple(ctx._prefix), truncated=stopped))
    return discovered


@contextlib.contextmanager
def _sigterm_as_exit() -> Iterator[None]:
    """Turn SIGTERM into `SystemExit` while the block runs, so `finally:` cleanup still happens.

    SLURM sends SIGTERM when a job hits its time limit or is cancelled (SIGKILL follows after a
    grace period). Python's default action kills the process at once, leaving the cache lockfile,
    leases and temp files behind for other jobs to wait out. Only installed from the main thread
    and only when no other handler is set; out-of-memory kills (SIGKILL) can't be caught.
    """
    if threading.current_thread() is not threading.main_thread() or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL:
        yield
        return

    def _handler(signum: int, _frame: Any) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)  # a second SIGTERM kills outright
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _run_branch(
    pipeline_fn: Callable[..., Any],
    *,
    takes_ctx: bool,
    config: _BranchConfig,
    lease: CacheLease | _NullLease,
    state: _ExperimentState,
    index: int,
    path: tuple[_ChoiceStep, ...],
    todo_stack: list[tuple[_ChoiceStep, ...]],
    planned: bool,
    continue_on_error: bool,
    truncation_reason: str | None = None,
    parallel: bool = False,
    branch_sink: Callable[[list[tuple[_ChoiceStep, ...]]], None] | None = None,
    selection: Mapping[str, Sequence[str]] | None = None,
) -> BranchResult | None:
    """Execute one branch. A `planned` branch (parallel run, pool, `select=`) sends the siblings
    of a `compare()` discovery didn't see to `branch_sink`. Returns None for a branch that turned
    out not to match `selection` (it reached a selected compare() with none of its labels, or
    ended without reaching one)."""
    ctx = config.context_type._for_branch(
        config,
        path=path,
        todo_stack=todo_stack,
        lease=lease,
        state=state,
        planned=planned,
        truncation_reason=truncation_reason,
        branch_sink=branch_sink,
        selection=selection,
    )
    if parallel:
        ctx._replay_hint = _PARALLEL_REPLAY_HINT
    start = time.perf_counter()
    result: Any = None
    error: str | None = None
    dry_run_stopped: str | None = None
    try:
        if config.dry_run:
            result, dry_run_stopped = _call_dry_run_pipeline(pipeline_fn, ctx, takes_ctx, path)
        else:
            result = _call_pipeline(pipeline_fn, ctx, takes_ctx, path)
    except _Deselected:
        return None
    except Exception as exc:
        cause = exc.cause if isinstance(exc, _SharedStageError) else exc
        if not continue_on_error or isinstance(cause, (TaskReleased, TaskHandedOff)):
            raise  # a pool worker draining (or handing a task over) is not a branch failure
        error = f"{type(exc).__name__}: {exc}"
    if selection and error is None and dry_run_stopped is None and not all(n in ctx.choices for n in selection):
        return None  # never reached a selected compare()
    with ctx._trace_lock:
        stages = [t for t in ctx.trace if t is not None]
    branch = BranchResult(
        index=index,
        choices=dict(ctx.choices),
        choice_labels=dict(ctx.choice_labels),
        stages=stages,
        result=result,
        error=error,
        wall_time_s=time.perf_counter() - start,
        dry_run_stopped=dry_run_stopped,
    )
    object.__setattr__(branch, "_path", tuple(ctx._prefix))  # for ordering dynamic branches
    return branch


_PARALLEL_REPLAY_HINT = (
    ". A parallel run replays each branch's compare() choices in order, so they must not depend on "
    "anything but earlier choices and stage outputs"
)

# Most branch threads a parallel run keeps at once. Threads waiting for another branch's stage
# hold no cores, so the dispatcher starts more branches in their place, up to this bound.
_MAX_BRANCH_THREADS = 512


def _validate_local_options(
    *,
    cores: int,
    resources: Mapping[str, Any] | None,
    stage_resources: Mapping[str, Mapping[str, Any]] | None,
    exclusive_stages: Collection[str] | None,
    where: str = "run_experiment",
) -> tuple[int, dict[str, Any], dict[str, dict[str, Any]], frozenset[str]]:
    """Validate `cores`, `resources`, `stage_resources` and `exclusive_stages`."""
    from .resources import normalize_resources

    if isinstance(cores, bool) or not isinstance(cores, int) or cores < 1:
        raise ValueError(f"{where}: cores must be a positive integer, got {cores!r}")
    if resources is not None and not isinstance(resources, Mapping):
        raise ValueError(f"{where}: resources must be a dict, got {resources!r}")
    if stage_resources is not None and not isinstance(stage_resources, Mapping):
        raise ValueError(f"{where}: stage_resources must be a dict of dicts, got {stage_resources!r}")
    per_stage: dict[str, dict[str, Any]] = {}
    for name, res in (stage_resources or {}).items():
        if not isinstance(res, Mapping):
            raise ValueError(f"{where}: stage_resources[{name!r}] must be a dict, got {res!r}")
        per_stage[str(name)] = normalize_resources(res, where=f"{where} stage_resources[{name!r}]")
    if exclusive_stages is None:
        exclusive: frozenset[str] = frozenset()
    else:
        if isinstance(exclusive_stages, (str, bytes)) or not isinstance(exclusive_stages, Collection):
            raise ValueError(
                f"{where}: exclusive_stages must be a list of stage names such as ['solve'], got {exclusive_stages!r}"
            )
        names = list(exclusive_stages)
        if not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError(f"{where}: exclusive_stages must hold non-empty stage names, got {exclusive_stages!r}")
        exclusive = frozenset(n.strip() for n in names)
    return cores, normalize_resources(resources or {}, where=f"{where} resources"), per_stage, exclusive


def _path_key(path: tuple[_ChoiceStep, ...]) -> tuple[int, ...]:
    """A branch's position in sequential DFS order (the order `cores=1` runs branches in)."""
    return tuple(step.index for step in path)


class _BranchQueue:
    """Branches of a planned run: the discovered seeds plus siblings of `compare()`s found while
    running (pushed by `RunContext.compare` through `push`). Thread-safe."""

    def __init__(self, seeds: list[tuple[int, _DiscoveredBranch]], notify: threading.Condition | None = None) -> None:
        self._lock = threading.Lock()
        self._items: deque[tuple[int | None, _DiscoveredBranch]] = deque(seeds)
        self._seen: set[tuple[int, ...]] = {_path_key(b.path) for _, b in seeds}
        self._notify = notify
        self.dynamic = 0

    def push(self, paths: list[tuple[_ChoiceStep, ...]]) -> None:
        with self._lock:
            for path in paths:
                key = _path_key(path)
                if key in self._seen:
                    continue
                self._seen.add(key)
                self._items.append((None, _DiscoveredBranch(path)))
                self.dynamic += 1
        if self._notify is not None:
            with self._notify:
                self._notify.notify_all()

    def pop(self) -> tuple[int | None, _DiscoveredBranch] | None:
        with self._lock:
            return self._items.popleft() if self._items else None

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


def _order_branches(
    results: list[BranchResult], discovered: list[_DiscoveredBranch] | None, dynamic: bool
) -> list[BranchResult]:
    """Sort branches into sequential DFS order. Without dynamically found branches each keeps its
    discovery index (that of the full experiment); otherwise indices are ranks in DFS order among
    every known branch, as a sequential run would number them."""
    ordered = sorted(results, key=lambda b: _path_key(getattr(b, "_path", ())))
    if not dynamic:
        return ordered
    keys = {_path_key(getattr(b, "_path", ())) for b in ordered}
    for branch in discovered or ():
        key = _path_key(branch.path)
        if branch.truncated is None or not any(k[: len(key)] == key for k in keys):
            keys.add(key)
    # A truncated prefix that was run is replaced by the branches it expanded into.
    rank = {k: i for i, k in enumerate(sorted(k for k in keys if not any(
        o != k and o[: len(k)] == k for o in keys)))}
    return [dataclasses.replace(b, index=rank.get(_path_key(getattr(b, "_path", ())), b.index)) for b in ordered]


def _run_dataflow(
    pipeline_fn: Callable[..., Any],
    queue: _BranchQueue,
    *,
    takes_ctx: bool,
    config: _BranchConfig,
    lease: CacheLease,
    state: _ExperimentState,
    continue_on_error: bool,
    sched: _Scheduler,
    selection: Mapping[str, Sequence[str]] | None,
    max_branches: int | None,
) -> list[BranchResult]:
    """Run planned branches in threads under the engine's core budget (a parallel local run).

    A new branch starts while fewer than `cores` branch threads are busy (threads waiting for
    another branch's stage don't count). Branches found by a `compare()` discovery didn't see
    join the queue as they appear. The first failure (without `continue_on_error`) or an
    interrupt of this thread cancels the run: no new stage starts, running ones are killed and
    every thread is joined (so its staging files are gone) before the error is raised."""
    results: list[BranchResult] = []
    threads: list[threading.Thread] = []
    live = 0
    dispatch = sched.dispatch
    queue._notify = dispatch

    def work(index: int | None, branch: _DiscoveredBranch) -> None:
        nonlocal live
        try:
            r = _run_branch(
                pipeline_fn, takes_ctx=takes_ctx, config=config, lease=lease, state=state,
                index=index if index is not None else -1, path=branch.path, todo_stack=[], planned=True,
                truncation_reason=branch.truncated, continue_on_error=continue_on_error, parallel=True,
                branch_sink=queue.push, selection=selection,
            )
            if r is not None:
                with dispatch:
                    results.append(r)
        except _Cancelled:
            pass
        except BaseException as exc:  # noqa: BLE001 - re-raised by the dispatcher
            sched.fail(exc.cause if isinstance(exc, _SharedStageError) else exc)
        finally:
            with dispatch:
                live -= 1
                dispatch.notify_all()

    try:
        with dispatch:
            while not sched.cancelled:
                if max_branches is not None and len(threads) >= max_branches:
                    break
                if live - sched.idle < sched.cores and live < _MAX_BRANCH_THREADS:
                    item = queue.pop()
                    if item is not None:
                        index, branch = item
                        # Each branch runs in a copy of the caller's context, so its ContextVars reach it.
                        t = threading.Thread(
                            target=contextvars.copy_context().run, args=(work, index, branch),
                            name=f"praxic-branch-{index if index is not None else 'dyn'}", daemon=True,
                        )
                        live += 1
                        threads.append(t)
                        t.start()
                        continue
                if live == 0 and len(queue) == 0:
                    break
                dispatch.wait(0.25)
        for t in threads:
            while t.is_alive():
                t.join(0.25)
    except BaseException:
        sched.cancel()
        for t in threads:
            while t.is_alive():
                t.join(0.25)
        raise
    if sched.error is not None:
        raise sched.error
    return results


def _make_config(
    *,
    cache: Cache | None = None,
    context_type: type[RunContext] = RunContext,
    executor: Executor | None = None,
    build_dir: Path | str | None = None,
    cache_mode: CacheMode | str | bool | None = None,
    stage_cache_modes: Mapping[str, CacheMode | str | bool] | None = None,
    repeats: int = 1,
    warmup: int = 0,
    stage_repeats: Mapping[str, int] | None = None,
    stage_warmup: Mapping[str, int] | None = None,
    dry_run: bool = False,
    require_cached: bool = False,
    force_cache_mode: CacheMode | str | bool | None = None,
) -> _BranchConfig:
    """Validate the experiment-wide options shared by `run_experiment` and the pool mode."""
    _validate_repeats(repeats, warmup)
    stage_repeats = dict(stage_repeats) if stage_repeats else {}
    stage_warmup = dict(stage_warmup) if stage_warmup else {}
    for name, n in stage_repeats.items():
        _validate_repeats(n, 0, f" for stage '{name}'")
    for name, n in stage_warmup.items():
        _validate_repeats(1, n, f" for stage '{name}'")
    return _BranchConfig(
        context_type=context_type,
        cache=cache if cache is not None else context_type.cache_type(),
        executor=executor if executor is not None else LocalExecutor(),
        build_dir=build_dir,
        cache_mode=normalize_cache_mode(cache_mode) if cache_mode is not None else None,
        stage_cache_modes={n: normalize_cache_mode(m) for n, m in (stage_cache_modes or {}).items()},
        repeats=repeats,
        warmup=warmup,
        stage_repeats=stage_repeats,
        stage_warmup=stage_warmup,
        dry_run=dry_run,
        require_cached=require_cached,
        force_cache_mode=normalize_cache_mode(force_cache_mode) if force_cache_mode is not None else None,
    )


def run_experiment(
    pipeline_fn: Callable[..., Any],
    *,
    cache: Cache | None = None,
    context_type: type[RunContext] = RunContext,
    executor: Executor | None = None,
    build_dir: Path | str | None = None,
    cache_mode: CacheMode | str | bool | None = None,
    stage_cache_modes: Mapping[str, CacheMode | str | bool] | None = None,
    repeats: int = 1,
    warmup: int = 0,
    stage_repeats: Mapping[str, int] | None = None,
    stage_warmup: Mapping[str, int] | None = None,
    dry_run: bool = False,
    probe_cache: bool = False,
    require_cached: bool = False,
    select: Mapping[str, str | Sequence[str]] | None = None,
    continue_on_error: bool = False,
    max_branches: int | None = None,
    force_cache_mode: CacheMode | str | bool | None = None,
    cores: int = 1,
    resources: Mapping[str, Any] | None = None,
    stage_resources: Mapping[str, Mapping[str, Any]] | None = None,
    exclusive_stages: Collection[str] | None = None,
    lazy: bool = False,
) -> ExperimentReport:
    """Execute `pipeline_fn` across every combination of `compare(...)` choices without loops.

    Per-stage settings win over experiment-wide ones (and per-call arguments win over both):
    - cache mode: per-call `cache=` > `stage_cache_modes[name]` > `cache_mode` > `Stage.default_cache`
    - repeats/warmup: per-call `repeats=`/`warmup=` > `stage_repeats[name]`/`stage_warmup[name]` >
      `repeats`/`warmup`

    A stage request executed once in this call is reused by every later branch that makes the
    same request, even under `refresh`/`off`.
    `select={"mesh": "fine"}` (or `{"mesh": ["coarse", "fine"]}`) keeps only the branches whose
    choice has one of those labels. Several names must all match. Branches known at discovery
    keep their original indices. Later choices can be renumbered when selection skips paths,
    so use explicit choice labels or output values to match across runs.
    Pass `require_cached=True` to raise `CacheMissError` instead of executing any stage on miss.
    Pass `probe_cache=True` with `dry_run=True` to count cache hits without updating the cache.
    `force_cache_mode` overrides every cache mode, per-call ones included (the collect job uses
    `"read_only"`, so a call that asks for `refresh` still finds the result a worker published).

    `cores=N` (N > 1) runs branches in parallel on this machine through the execution engine
    (`engine.py`): at most N cores busy, each stage holding `min(cpus, N)` of them pinned inside
    one NUMA node, where `cpus` comes from `resources` < `stage_resources[stage]` < the call's
    `run_stage(..., resources=)` (default 1); stages named in `exclusive_stages`
    (or called with `exclusive=True`) hold all N and run alone, and memory is admitted against the
    machine's limit. A request two branches make runs once; the second waits for it. Branches are
    found by a dry run first; a `compare()` that follows a stage-output read is found when the
    branch reaches it, and its other options become new branches. `cores=1` (default) runs
    branches one after another; a dry run is always sequential.

    `lazy=True` runs every branch inside `run.lazy()` (see `RunContext.lazy`).
    """
    if probe_cache and not dry_run:
        raise ValueError("probe_cache requires dry_run")
    if not isinstance(lazy, bool):
        raise ValueError(f"lazy must be True or False, got {lazy!r}")
    cores, resources, stage_resources, exclusive = _validate_local_options(
        cores=cores, resources=resources, stage_resources=stage_resources, exclusive_stages=exclusive_stages
    )
    parallel = cores > 1 and not dry_run
    selection = _normalize_select(select)
    config = _make_config(
        cache=cache,
        context_type=context_type,
        executor=executor,
        build_dir=build_dir,
        cache_mode=cache_mode,
        stage_cache_modes=stage_cache_modes,
        repeats=repeats,
        warmup=warmup,
        stage_repeats=stage_repeats,
        stage_warmup=stage_warmup,
        dry_run=dry_run,
        require_cached=require_cached,
        force_cache_mode=force_cache_mode,
    )
    if probe_cache:
        config = dataclasses.replace(config, probe_cache=True)
    cache = config.cache
    takes_ctx = len(inspect.signature(pipeline_fn).parameters) > 0
    state = _ExperimentState(lazy=lazy)
    branches: list[BranchResult] = []
    overall_start = time.perf_counter()

    with _sigterm_as_exit():
        selected: list[tuple[int, _DiscoveredBranch]] | None = None
        all_paths: list[_DiscoveredBranch] | None = None
        if max_branches is not None and max_branches <= 0:
            selected = []  # nothing to run: skip the discovery too
        elif selection or parallel:
            all_paths = _discover_branch_paths(pipeline_fn, takes_ctx=takes_ctx, config=config)
            selected = _select_paths(list(enumerate(all_paths)), selection)
            if max_branches is not None:
                selected = selected[:max_branches]

        lease = contextlib.nullcontext(_NullLease()) if probe_cache else cache.lease()
        with lease as experiment_lease:
            common = dict(
                takes_ctx=takes_ctx,
                config=config,
                lease=experiment_lease,
                state=state,
                continue_on_error=continue_on_error,
            )
            if parallel:
                assert selected is not None
                state.scheduler = _Scheduler(
                    cores,
                    resources=resources,
                    stage_resources=stage_resources,
                    exclusive_stages=exclusive,
                    executor=config.executor,
                    history=cache.stage_history,
                )
                queue = _BranchQueue(selected)
                try:
                    results = _run_dataflow(pipeline_fn, queue, **common, sched=state.scheduler,  # type: ignore[arg-type]
                                            selection=selection, max_branches=max_branches)
                finally:
                    state.scheduler.engine.shutdown()
                branches = _order_branches(results, all_paths, queue.dynamic > 0)
            elif selected is not None:
                queue = _BranchQueue(selected)
                results = []
                while (item := queue.pop()) is not None:
                    if max_branches is not None and len(results) >= max_branches:
                        break
                    global_idx, branch = item
                    r = _run_branch(
                        pipeline_fn,
                        index=global_idx if global_idx is not None else -1,
                        path=branch.path,
                        todo_stack=[],
                        planned=True,
                        truncation_reason=branch.truncated,
                        branch_sink=queue.push,
                        selection=selection,
                        **common,  # type: ignore[arg-type]
                    )
                    if r is not None:
                        results.append(r)
                branches = _order_branches(results, all_paths, queue.dynamic > 0)
            else:
                todo_stack: list[tuple[_ChoiceStep, ...]] = [()]
                while todo_stack:
                    if max_branches is not None and len(branches) >= max_branches:
                        break
                    path = todo_stack.pop()
                    r = _run_branch(
                        pipeline_fn, index=len(branches), path=path, todo_stack=todo_stack, planned=False, **common  # type: ignore[arg-type]
                    )
                    if r is not None:
                        branches.append(r)

    return ExperimentReport(
        branches=branches,
        total_wall_time_s=time.perf_counter() - overall_start,
        dry_run=dry_run,
        cache_root=cache.root,
        selection=selection or None,
        branch_limit=max_branches,
    )

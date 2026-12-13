"""The local stage execution path shared by the standalone cache and the runner."""

from __future__ import annotations

import os
import re
import shutil
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _launch_control
from ._format import _OBJECT_NAME_RE
from .benchmark import measure
from .cache import (
    Artifact,
    Cache,
    CacheLease,
    CacheMode,
    FileSignature,
    file_signature,
    normalize_cache_mode,
)
from .executor import ExecutionRequest, Executor, LocalExecutor
from .hashing import blake3_file, blake3_json, normalize_integral_floats, settings_json
from .stages import Stage, StageCall

_PathLike = Artifact | str | os.PathLike[str]
InputValue = _PathLike | Sequence[_PathLike] | None


class CacheMissError(RuntimeError):
    """Raised when `require_cached=True` and a stage output is not found in the cache."""

    def __init__(self, stage_name: str, request_key: str) -> None:
        self.stage_name = stage_name
        self.request_key = request_key
        super().__init__(
            f"Stage '{stage_name}' (request {request_key[:12]}) is not in the cache and execution is disabled"
        )


_SAFE_OUT_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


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
        config_tmp.write_text(settings_json(settings) + "\n", encoding="utf-8")
    call = StageCall(
        executable=stage.executable,
        inputs=inputs,
        outputs={name: p for name, (p, _) in temp_outputs.items()},
        info_path=info_tmp,
        settings=dict(settings),
        config_path=config_tmp,
    )
    return list(stage.build_command(call)), temp_outputs, info_tmp


@dataclass(frozen=True)
class _ResolvedInputs:
    artifacts: dict[str, Artifact | list[Artifact]]
    spec: dict[str, Any]
    signatures: dict[Path, FileSignature]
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


def _is_cache_object_path(cache: Cache, path: Path) -> bool:
    return path.parent == cache.objects_dir and _OBJECT_NAME_RE.fullmatch(path.name) is not None


def _input_error(key: str, value: Any) -> TypeError:
    cls = type(value)
    if cls.__name__ == "Artifact" and cls.__module__ in {"praxic.cache", "praxic_cache.cache"}:
        return TypeError(
            f"Input '{key}' is a {cls.__module__}.Artifact. Use {Artifact.__module__}.Artifact "
            "with this runner or pass artifact.path to read the current file."
        )
    return TypeError(f"Unsupported input type for '{key}': {cls.__name__}")


def _resolve_inputs(cache: Cache, lease: CacheLease, inputs: Mapping[str, InputValue]) -> _ResolvedInputs:
    artifacts: dict[str, Artifact | list[Artifact]] = {}
    spec: dict[str, Any] = {}
    signatures: dict[Path, FileSignature] = {}
    has_placeholder = False

    def resolve_one(key: str, value: Any) -> Artifact:
        nonlocal has_placeholder
        if isinstance(value, Artifact):
            if _is_dry_run_placeholder(value):
                has_placeholder = True
                return value
            p = value.path
            if value.request_key is not None and _is_cache_object_path(cache, p) and p.name[:64] == value.content_id:
                # Local content-addressed outputs are immutable and may be touched for LRU.
                if p not in signatures:
                    lease.pin([p.name])
                    signatures[p] = file_signature(p)
                sig = signatures[p]
                if sig[0] != str(p) or sig[2] != value.size_bytes:
                    raise RuntimeError(f"Cache object '{p}' changed before use")
                return value
            digest, sig = cache._hash_with_signature(p)
            if digest != value.content_id:
                raise ValueError(f"Input '{key}' at '{p}' changed since its Artifact was created")
            art = value
        elif isinstance(value, (str, os.PathLike)):
            art, sig = cache._raw_file(value, key)
        else:
            raise _input_error(key, value)
        if signatures.setdefault(art.path, sig) != sig:
            raise RuntimeError(f"File '{art.path}' changed while resolving inputs")
        return art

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
            raise _input_error(key, raw_val)
    return _ResolvedInputs(artifacts, spec, signatures, has_placeholder)


def _normalize_env(env: Mapping[str, str] | None) -> dict[str, str] | None:
    if env is None:
        return None
    out: dict[str, str] = {}
    for k, v in env.items():
        if not isinstance(k, str):
            raise TypeError(f"Stage env keys must be str, got {type(k).__name__}")
        out[k] = str(v)
    return out


@dataclass(frozen=True)
class _Request:
    resolved: _ResolvedInputs
    signatures: dict[Path, FileSignature]
    settings: dict[str, Any]
    env: dict[str, str] | None
    threads: int | None
    code: dict[str, Any]
    code_hash: str
    key: str


def prepare_stage(
    cache: Cache,
    lease: CacheLease,
    stage: Stage,
    inputs: Mapping[str, InputValue],
    settings: Mapping[str, Any] | None,
    env: Mapping[str, str] | None,
    threads: int | None,
) -> _Request:
    watched = stage.tracked_code_files()
    watched.extend(path for _, path in stage.tracked_shared_libs())
    signatures = {p: file_signature(p) for p in watched}
    settings_dict = dict(settings) if settings is not None else {}
    if stage.normalize_settings:
        settings_dict = normalize_integral_floats(settings_dict)
    env_dict, env_threads = _apply_threads(_normalize_env(env), threads)
    code = stage.code_identity(cache)
    code_hash = blake3_json(code)
    resolved = _resolve_inputs(cache, lease, inputs)
    for path, sig in resolved.signatures.items():
        if signatures.setdefault(path, sig) != sig:
            raise RuntimeError(f"File '{path}' changed while preparing stage '{stage.name}'")
    key = cache.compute_request_key(
        stage.name, code_hash, resolved.spec, settings_dict, output_specs=stage.output_specs,
        env=env_dict,
    )
    return _Request(resolved, signatures, settings_dict, env_dict, env_threads, code, code_hash, key)


def _check_files(
    cache: Cache, stage: str, signatures: Mapping[Path, FileSignature], *, launching: bool = False,
) -> None:
    for p, before in signatures.items():
        # Immutable objects can be touched for LRU or republished under a new inode.
        if _is_cache_object_path(cache, p) and str(p) == before[0]:
            if not launching and (not p.is_file() or p.stat().st_size != before[2]):
                raise RuntimeError(f"Cache object '{p}' disappeared while stage '{stage}' was running")
        elif file_signature(p) != before:
            when = "waiting to start" if launching else "running"
            raise RuntimeError(f"File '{p}' changed while stage '{stage}' was {when}; refusing stale cache key")


def _before_start(cache: Cache, stage: str, signatures: Mapping[Path, FileSignature]) -> Callable[[], None]:
    """Check again after engine admission or a pool handoff, before charging the launch."""
    control = _launch_control.active
    reserve = control.before_start(stage) if control is not None else None

    def check() -> None:
        _check_files(cache, stage, signatures, launching=True)
        if reserve is not None:
            reserve()

    return check


def execute_stage(
    cache: Cache,
    lease: CacheLease,
    executor: Executor,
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
    pre_signatures: Mapping[Path, FileSignature],
    cancel_token: threading.Event | None = None,
    slot: Any = None,
    cpu_limit: int | None = None,
) -> dict[str, Artifact]:
    """Run warmup + measured repeats, then publish to the cache (or keep as ephemeral outputs).

    `env` is what the process gets, which in a parallel run may hold more than the request
    key's env (runtime thread counts). `slot` routes the execution through the engine."""
    # Runner-owned staging directory ensures sibling temp files created by stage binaries
    # (for instance, intermediate files) are wiped together if the stage fails or gets SIGTERM.
    stage_dir = cache.make_temp_path()
    ephemeral_dir: Path | None = None if mode.writes else cache.make_ephemeral_path()
    try:
        stage_dir.mkdir(parents=True, exist_ok=False)
        if ephemeral_dir is not None:
            ephemeral_dir.mkdir(parents=True, exist_ok=False)
        out_root = stage_dir if mode.writes else ephemeral_dir
        assert out_root is not None
        command, temp_outputs, info_tmp = _stage_files(stage, stage_dir, out_root, settings, resolved.artifacts)
        output_paths = {name: p for name, (p, _) in temp_outputs.items()}
        request = ExecutionRequest(
            before_start=_before_start(cache, stage.name, pre_signatures),
            stage_name=stage.name,
            command=command,
            env=env,
            resources=dict(resources) if resources is not None else {},
            cancel_token=cancel_token,
            slot=slot,
            cpu_limit=cpu_limit,
        )
        m = measure(
            executor,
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

        _check_files(cache, stage.name, pre_signatures)
        if not mode.writes:
            expected = {p.resolve() for p in output_paths.values()}
            assert ephemeral_dir is not None
            for stray in list(ephemeral_dir.iterdir()):
                if stray.resolve() not in expected:
                    if stray.is_dir() and not stray.is_symlink():
                        shutil.rmtree(stray, ignore_errors=True)
                    else:
                        stray.unlink(missing_ok=True)
            return _ephemeral_artifacts(cache, stage, output_paths, m.info, m.execution)

        return cache.store(
            request_key=request_key,
            stage_name=stage.name,
            code_hash=code_hash,
            inputs_spec=resolved.spec,
            settings=settings,
            temp_outputs=temp_outputs,
            info=m.info,
            execution=m.execution,
            lease=lease,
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
    cache: Cache,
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
            content_id=cache.hash_file(out_path),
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


def run_cached(
    cache: Cache,
    stage: Stage,
    *,
    inputs: Mapping[str, InputValue],
    settings: Mapping[str, Any] | None,
    env: Mapping[str, str] | None,
    threads: int | None,
    mode: CacheMode | str | bool | None,
    repeats: int,
    warmup: int,
    require_cached: bool,
    cpu_limit: int | None = None,
) -> Artifact | dict[str, Artifact]:
    """Run one local command without discovery, a scheduler or an experiment report."""
    _validate_repeats(repeats, warmup)
    policy = normalize_cache_mode(stage.default_cache if mode is None else mode)
    with cache.lease() as lease:
        request = prepare_stage(cache, lease, stage, inputs, settings, env, threads)
        if cpu_limit is not None:
            if type(cpu_limit) is not int or cpu_limit < 1:
                raise ValueError("cpu_limit must be a positive integer")
            if request.threads is not None and request.threads > cpu_limit:
                raise ValueError(f"Stage '{stage.name}' requests more than {cpu_limit} CPU threads")
        if request.resolved.has_placeholder:
            raise ValueError("A dry-run placeholder cannot be used as an input")
        if policy.reads:
            hit = cache.lookup(request.key, expected_outputs=stage.output_specs, lease=lease)
            if hit is not None:
                return _single_or_dict(hit)
        if require_cached:
            raise CacheMissError(stage.name, request.key)
        runtime_env = request.env
        if cpu_limit is not None:
            runtime_env = dict(runtime_env or {})
            for name in THREAD_ENV_KEYS:
                runtime_env.setdefault(name, str(request.threads or cpu_limit))
        artifacts = execute_stage(
            cache, lease, LocalExecutor(), stage, mode=policy, resolved=request.resolved,
            settings=request.settings, env=runtime_env, resources=None, code_hash=request.code_hash,
            cpu_limit=cpu_limit,
            request_key=request.key, repeats=repeats, warmup=warmup, pre_signatures=request.signatures,
        )
        return _single_or_dict(artifacts)

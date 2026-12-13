"""Bundling saved-run artifacts into `<run_dir>/objects/<content_id><ext>` via hard links or copies.

Bundles survive local eviction and cluster scratch purges.
- Same filesystem: `os.link` creates a zero-copy hard link. `cache clean --all` only unlinks the
  cache's name; deleting the run folder (`rm -rf results/old_run`) releases the inode automatically.
- Different filesystem (`EXDEV`/`EPERM`): copy from a single open file descriptor and verify BLAKE3.
- Ephemeral outputs (`cache="off"` or `--collect --allow-recompute`) are always materialized before
  `report.json` is committed so a saved run never points into `ephemeral/`.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import stat
import uuid
import warnings
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blake3 import blake3

from ._evidence import check_saved_report, load_json
from ._format import format_bytes as format_bytes
from .cache import Cache, _LINK_UNSUPPORTED_ERRNOS, _SAFE_EXT_RE, _validate_hex64

BUNDLE_MODES = ("link", "link_or_copy", "none")
BUNDLE_INCLUDES = ("outputs", "stages")

_COPY_CHUNK_BYTES = 1024 * 1024
_READONLY_ERRNOS = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})


@dataclass(frozen=True)
class BundleSummary:
    """Outcome of bundling a saved run's artifacts into `<run_dir>/objects/`."""

    linked: int = 0
    copied: int = 0
    already_present: int = 0
    left_in_cache: int = 0
    left_in_cache_bytes: int = 0
    missing: int = 0
    missing_objects: tuple[str, ...] = ()
    linked_bytes: int = 0
    copied_bytes: int = 0


@dataclass(frozen=True)
class RunArtifactStatus:
    """Where a saved run's referenced artifacts currently live."""

    total: int
    bundled: int
    bundled_bytes: int
    cache_only: int
    cache_only_bytes: int
    missing: int
    missing_objects: tuple[str, ...]
    external_missing: tuple[str, ...]
    corrupted: tuple[str, ...]


def validate_bundle_options(bundle: str, include: str) -> None:
    if bundle not in BUNDLE_MODES:
        raise ValueError(f"bundle must be one of {', '.join(BUNDLE_MODES)}, got {bundle!r}")
    if include not in BUNDLE_INCLUDES:
        raise ValueError(f"include must be one of {', '.join(BUNDLE_INCLUDES)}, got {include!r}")


def _walk_artifacts(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _walk_artifacts(item)
    elif isinstance(value, dict):
        if "$artifact" in value and len(value) == 1 and isinstance(value["$artifact"], dict):
            yield value["$artifact"]
            return
        for item in value.values():
            yield from _walk_artifacts(item)


def iter_report_artifacts(payload: Mapping[str, Any], *, include: str = "outputs") -> Iterator[dict[str, Any]]:
    """Yield every `$artifact` descriptor in `payload` within `include` (`outputs` or `stages`)."""
    for branch in payload.get("branches") or ():
        if not isinstance(branch, Mapping):
            continue
        yield from _walk_artifacts(branch.get("outputs"))
        yield from _walk_artifacts(branch.get("choice_values"))
        if include == "stages":
            for stage in branch.get("stages") or ():
                if not isinstance(stage, Mapping):
                    continue
                yield from _walk_artifacts(stage.get("outputs"))
                yield from _walk_artifacts(stage.get("settings"))
                yield from _walk_artifacts(stage.get("info"))
                yield from _walk_artifacts(stage.get("execution"))


def descriptor_object_name(desc: Mapping[str, Any]) -> str | None:
    """Return `<content_id><ext>` for a cache/ephemeral artifact descriptor, or None for external files."""
    if desc.get("location") == "external" or desc.get("stage") == "input":
        return None
    cid = desc.get("content_id")
    if not _validate_hex64(cid):
        raise ValueError("Invalid artifact content ID")
    obj = desc.get("object")
    if obj is not None:
        if not isinstance(obj, str) or not obj.startswith(cid) or not _SAFE_EXT_RE.fullmatch(obj[64:]) or ".." in obj:
            raise ValueError(f"Invalid object name for {cid}")
        return obj
    ext = desc.get("ext")
    if not isinstance(ext, str) or not _SAFE_EXT_RE.fullmatch(ext) or ".." in ext:
        suffix = Path(str(desc.get("path", ""))).suffix
        ext = suffix if suffix and _SAFE_EXT_RE.fullmatch(suffix) and ".." not in suffix else None
    if ext is None:
        raise ValueError(f"Missing artifact extension for {cid}")
    return f"{cid}{ext}"


def _descriptor_is_ephemeral(desc: Mapping[str, Any], cache_root: Path | None) -> bool:
    loc = desc.get("location")
    if loc == "ephemeral":
        return True
    if loc in ("cache", "external"):
        return False
    if cache_root is None or desc.get("stage") == "input":
        return False
    try:
        Path(str(desc.get("path", ""))).relative_to(cache_root / "ephemeral")
        return True
    except ValueError:
        return False


def collect_referenced_objects(payload: Mapping[str, Any]) -> set[str]:
    """All `<content_id><ext>` names referenced anywhere in `payload` (outputs and stages)."""
    names: set[str] = set()
    for desc in iter_report_artifacts(payload, include="stages"):
        obj = descriptor_object_name(desc)
        if obj is not None:
            names.add(obj)
    return names


def list_bundled_names(bundle_objects_dir: Path) -> set[str]:
    """Read `<run_dir>/objects` once into a set, ignoring dot-files (such as in-flight `.tmp-*`)."""
    if bundle_objects_dir.is_symlink():
        raise ValueError("Refusing a symlinked bundle directory")
    try:
        entries = os.listdir(bundle_objects_dir)
    except OSError:
        return set()
    return {name for name in entries if not name.startswith(".")}


def _size(desc: Mapping[str, Any]) -> int | None:
    size = desc.get("size_bytes")
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError("Invalid artifact size")
    return size


def _record_object(objects: dict[str, dict[str, Any]], desc: dict[str, Any]) -> None:
    """Check all size declarations before deduplicating repeated content."""
    name = descriptor_object_name(desc)
    if name is None:
        return
    size = _size(desc)
    previous = objects.get(name)
    if previous is None or previous.get("size_bytes") is None:
        objects[name] = desc
    elif size is not None and size != previous["size_bytes"]:
        raise ValueError(f"Conflicting artifact sizes for {name}")


@contextlib.contextmanager
def report_lock(directory: Path) -> Iterator[None]:
    """Lock the selected run without creating a file through a supplied link."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(directory / ".report.lock", flags, 0o600), "wb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid report lock")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"Another process is modifying the saved run at {directory}") from None
        except OSError as exc:
            if exc.errno not in (errno.ENOSYS, errno.EOPNOTSUPP):
                raise
        yield


def _check_object(path: Path, content_id: str, expected_size: int | None, *, verify: bool = True) -> int:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular object without symlinks: {path.name}")
    if expected_size is not None and info.st_size != expected_size:
        raise ValueError(f"Object size mismatch for {path.name}")
    if verify:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError(f"Object changed before verification: {path.name}")
            digest = hashlib.file_digest(stream, blake3).hexdigest()
            after = os.fstat(stream.fileno())
            if (digest != content_id or after.st_size != info.st_size or after.st_mtime_ns != info.st_mtime_ns
                    or not os.path.samestat(after, path.lstat())):
                raise ValueError(f"Object hash mismatch for {content_id}")
    return info.st_size


def _materialize_one(
    src: Path,
    dst: Path,
    *,
    content_id: str,
    expected_size: int | None,
    allow_copy: bool,
) -> tuple[str, int]:
    """Publish only verified bytes, even on a same-filesystem hard link."""
    if os.path.lexists(dst):
        return "already_present", _check_object(dst, content_id, expected_size)

    info = src.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular source object without symlinks: {src.name}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".tmp-{uuid.uuid4().hex}"
    created = False
    try:
        # Keep a private name until the exact inode to be published has
        # passed verification. Never share a writable inode between labs.
        linked = False
        if not info.st_mode & 0o222:
            try:
                os.link(src, tmp, follow_symlinks=False)
                linked = created = True
                if not os.path.samestat(info, tmp.lstat()):
                    raise ValueError(f"Object changed before linking: {src.name}")
            except OSError as exc:
                if exc.errno not in _LINK_UNSUPPORTED_ERRNOS:
                    raise
        if not linked:
            if not allow_copy:
                return "left_in_cache", _check_object(src, content_id, expected_size)
            with os.fdopen(os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
                if not os.path.samestat(info, os.fstat(source.fileno())):
                    raise ValueError(f"Object changed before copying: {src.name}")
                with tmp.open("xb") as target:
                    created = True
                    while chunk := source.read(_COPY_CHUNK_BYTES):
                        target.write(chunk)
                    os.fchmod(target.fileno(), 0o444)
        size = _check_object(tmp, content_id, expected_size)
        if os.path.lexists(dst):
            return "already_present", _check_object(dst, content_id, expected_size)
        os.replace(tmp, dst)
        created = False
        return ("linked" if linked else "copied"), size
    finally:
        if created:
            tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def _optional_cache_lease(cache_root: Path | None, cache: Cache | None) -> Iterator[Any]:
    """Acquire a lease when a writable cache exists; degrade gracefully on read-only/foreign roots."""
    if cache is None and (cache_root is None or not (cache_root / "objects").is_dir()):
        yield None
        return
    with contextlib.ExitStack() as stack:
        try:
            opened = cache if cache is not None else Cache.open_existing(cache_root)
            lease = stack.enter_context(opened.lease())
        except OSError as exc:
            if exc.errno not in _READONLY_ERRNOS:
                raise
            root = cache.root if cache is not None else cache_root
            warnings.warn(f"Cache at {root} is not writable for leasing ({exc}), bundling without a lease",
                          stacklevel=3)
            lease = None
        yield lease


def materialize_ephemeral_artifacts(
    payload: Mapping[str, Any],
    run_dir: Path,
    *,
    include: str = "outputs",
    cache_root: Path | None = None,
    allow_missing: bool = False,
) -> int:
    """Materialize ephemeral artifacts into `<run_dir>/objects/` before committing `report.json`."""
    bundle_objects_dir = _bundle_directory(run_dir)
    seen: dict[str, dict[str, Any]] = {}
    for desc in iter_report_artifacts(payload, include=include):
        if not _descriptor_is_ephemeral(desc, cache_root):
            continue
        _record_object(seen, desc)

    count = 0
    missing_names: list[str] = []
    for obj, desc in seen.items():
        dst = bundle_objects_dir / obj
        expected_size = _size(desc)
        if os.path.lexists(dst):
            _check_object(dst, desc["content_id"], expected_size)
            continue
        src = Path(str(desc["path"]))
        if not src.is_file():
            if allow_missing:
                missing_names.append(obj)
                continue
            raise FileNotFoundError(
                f"Cannot materialize ephemeral output {obj!r}: source file {src} no longer exists"
            )
        _materialize_one(
            src,
            dst,
            content_id=str(desc["content_id"]),
            expected_size=expected_size,
            allow_copy=True,
        )
        count += 1
    if missing_names:
        warnings.warn(
            f"{len(missing_names)} ephemeral artifact(s) were already missing and could not be bundled: "
            f"{', '.join(missing_names[:5])}",
            stacklevel=2,
        )
    return count


def bundle_report_objects(
    payload: Mapping[str, Any],
    run_dir: Path,
    *,
    mode: str = "link_or_copy",
    include: str = "outputs",
    cache_root: Path | None = None,
    cache: Cache | None = None,
    live_artifacts: bool = False,
) -> BundleSummary:
    """Bundle cache (and any remaining ephemeral) artifacts of `payload` into `<run_dir>/objects/`."""
    validate_bundle_options(mode, include)
    if mode == "none":
        return BundleSummary()

    bundle_objects_dir = _bundle_directory(run_dir)
    cache_objects_dir = cache.objects_dir if cache is not None else (cache_root / "objects" if cache_root else None)

    unique: dict[str, dict[str, Any]] = {}
    for desc in iter_report_artifacts(payload, include=include):
        _record_object(unique, desc)

    if not unique:
        return BundleSummary()

    linked = copied = already = left = left_bytes = linked_bytes = copied_bytes = 0
    missing: list[str] = []
    allow_copy = mode == "link_or_copy"

    with _optional_cache_lease(cache_root, cache) as lease:
        if lease is not None and cache_objects_dir is not None:
            lease.pin(list(unique.keys()))
        for obj, desc in unique.items():
            dst = bundle_objects_dir / obj
            expected_size = _size(desc)
            if os.path.lexists(dst):
                _check_object(dst, desc["content_id"], expected_size)
                already += 1
                continue

            # Only an in-memory report can carry an artifact from another
            # bundle. A received JSON file never chooses a source path.
            src = cache_objects_dir / obj if cache_objects_dir is not None else None
            if live_artifacts and (src is None or not os.path.lexists(src)):
                other = Path(str(desc["path"]))
                if other.name == obj and other.parent.name == "objects" and not other.parent.is_symlink():
                    src = other
            if src is None:
                missing.append(obj)
                continue

            is_eph = _descriptor_is_ephemeral(desc, cache_root)
            try:
                status, sz = _materialize_one(
                    src,
                    dst,
                    content_id=str(desc["content_id"]),
                    expected_size=expected_size,
                    allow_copy=allow_copy or is_eph,
                )
            except FileNotFoundError:
                missing.append(obj)
                continue

            if status == "already_present":
                already += 1
            elif status == "linked":
                linked += 1
                linked_bytes += sz
            elif status == "copied":
                copied += 1
                copied_bytes += sz
            elif status == "left_in_cache":
                left += 1
                left_bytes += sz

    return BundleSummary(
        linked=linked,
        copied=copied,
        already_present=already,
        left_in_cache=left,
        left_in_cache_bytes=left_bytes,
        missing=len(missing),
        missing_objects=tuple(missing),
        linked_bytes=linked_bytes,
        copied_bytes=copied_bytes,
    )


def _bundle_directory(run_dir: Path) -> Path:
    objects = run_dir / "objects"
    if objects.is_symlink():
        raise ValueError(f"Refusing a symlinked bundle directory at {objects}")
    return objects


def prune_replaced_objects(run_dir: Path, previous: set[str], current: set[str]) -> None:
    """Retire only content-addressed artifacts owned by the report we just replaced."""
    objects = _bundle_directory(run_dir)
    for name in previous - current:
        if _validate_hex64(name[:64]) and _SAFE_EXT_RE.fullmatch(name[64:]) and ".." not in name:
            path = objects / name
            if not path.is_symlink() and path.is_file():
                path.unlink(missing_ok=True)


def _load_saved_payload(directory: str | os.PathLike[str]) -> tuple[Path, dict[str, Any]]:
    path = Path(directory)
    report_json = path / "report.json" if path.is_dir() else path
    if report_json.is_symlink() or not report_json.is_file():
        raise ValueError("Expected a regular saved report without symlinks")
    payload = load_json(report_json.read_bytes())
    check_saved_report(payload, report_json)
    return report_json.parent, payload


def bundle_saved_run(
    directory: str | os.PathLike[str],
    *,
    mode: str = "link_or_copy",
    include: str = "outputs",
    cache_dir: str | os.PathLike[str] | None = None,
) -> BundleSummary:
    """Bundle from the selected local cache. Ignore cache paths embedded in the report."""
    validate_bundle_options(mode, include)
    path = Path(directory)
    run_dir = path if path.is_dir() else path.parent
    with report_lock(run_dir):
        _, payload = _load_saved_payload(directory)
        cache_root = Cache._resolve_root(cache_dir)
        summary = bundle_report_objects(payload, run_dir, mode=mode, include=include, cache_root=cache_root)
    return summary


def saved_run_status(
    directory: str | os.PathLike[str],
    *,
    include: str = "outputs",
    cache_dir: str | os.PathLike[str] | None = None,
    verify: bool = False,
) -> RunArtifactStatus:
    """Inspect where a saved run's artifacts live: bundled, in cache only, or missing."""
    run_dir, payload = _load_saved_payload(directory)
    return report_artifact_status(payload, run_dir, include=include, cache_dir=cache_dir, verify=verify)


def report_artifact_status(
    payload: Mapping[str, Any],
    run_dir: Path,
    *,
    include: str = "outputs",
    cache_dir: str | os.PathLike[str] | None = None,
    verify: bool = False,
) -> RunArtifactStatus:
    """Inspect artifact locations using an already parsed saved-run report."""
    validate_bundle_options("link", include)
    cache_objects_dir = Cache._resolve_root(cache_dir) / "objects"
    if cache_objects_dir.is_symlink():
        raise ValueError("Refusing a symlinked cache objects directory")
    bundle_objects_dir = _bundle_directory(run_dir)

    unique: dict[str, dict[str, Any]] = {}
    external_missing: list[str] = []
    seen_external: set[str] = set()

    for desc in iter_report_artifacts(payload, include=include):
        if desc.get("location") == "external" or desc.get("stage") == "input":
            raw_path = str(desc.get("path", ""))
            if raw_path and raw_path not in seen_external:
                seen_external.add(raw_path)
                if not Path(raw_path).is_file():
                    external_missing.append(raw_path)
            continue
        _record_object(unique, desc)

    bundled = bundled_bytes = cache_only = cache_only_bytes = 0
    missing: list[str] = []
    corrupted: list[str] = []

    for obj, desc in unique.items():
        expected_size = _size(desc)
        for directory in (bundle_objects_dir, cache_objects_dir):
            path = directory / obj
            try:
                size = _check_object(path, desc["content_id"], expected_size, verify=verify)
            except FileNotFoundError:
                continue
            except ValueError:
                corrupted.append(obj)
                break
            if directory == bundle_objects_dir:
                bundled += 1
                bundled_bytes += size
            else:
                cache_only += 1
                cache_only_bytes += size
            break
        else:
            missing.append(obj)

    return RunArtifactStatus(
        total=len(unique),
        bundled=bundled,
        bundled_bytes=bundled_bytes,
        cache_only=cache_only,
        cache_only_bytes=cache_only_bytes,
        missing=len(missing),
        missing_objects=tuple(missing),
        external_missing=tuple(external_missing),
        corrupted=tuple(corrupted),
    )

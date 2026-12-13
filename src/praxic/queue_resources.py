"""Cooperative Linux queue reservations on a trusted local filesystem."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ._evidence import load_json


@dataclass(frozen=True)
class _Pool:
    path: Path
    token: str


@contextmanager
def _locked(directory, mode, *, create=False):
    # Walk from / without following even intermediate links. All operations
    # inside the lock are relative to the very directory we locked.
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in directory.parts[1:]:
            info = os.fstat(fd)
            if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                raise ValueError(f"unsafe resource pool parent: {directory}")
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                # Never turn an existing pool into the parent of another pool.
                with suppress(FileNotFoundError):
                    os.stat("capacity.json", dir_fd=fd, follow_symlinks=False)
                    raise ValueError("use a separate directory for each resource pool")
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError(f"resource pool must be owned by you and not writable by others: {directory}")
        fcntl.flock(fd, mode)
        yield fd
    finally:
        os.close(fd)


def pool_path(path: str | Path) -> Path:
    """Normalize a local pool path without opening or creating any directories."""
    if not os.fspath(path).strip() or any(ord(char) < 32 for char in os.fspath(path)):
        raise ValueError("use a nonempty resource pool path without control characters")
    try:
        directory = Path(path).expanduser().absolute()
    except RuntimeError as exc:
        raise ValueError(f"unknown home directory in resource pool path: {path}") from exc
    if ".." in directory.parts or directory.parent == directory:
        raise ValueError("use a dedicated resource pool path without '..'")
    # pathlib preserves a leading //, which on Linux aliases /.
    return Path("/", *directory.parts[1:])


def _identity(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise ValueError(f"unsafe resource pool file: {name}")
    return info


@contextmanager
def _read(fd, name):
    expected = _identity(fd, name)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as file:
        info = os.fstat(file.fileno())
        if not os.path.samestat(expected, info):
            raise ValueError(f"resource pool file changed: {name}")
        data = load_json(file.read())
        if not isinstance(data, dict) or data.get("inode") != info.st_ino:
            raise ValueError(f"invalid resource pool file: {name}")
        yield file, data


def _publish(stack, fd, name, data, stale=None):
    # Write only to an unnamed, private inode. A crash before publication
    # leaves no partial record. linkat fails if the name is already in use.
    tmp = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o600, dir_fd=fd)
    stack.callback(os.close, tmp)
    fcntl.flock(tmp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    raw = json.dumps(dict(data, inode=os.fstat(tmp).st_ino)).encode()
    if os.write(tmp, raw) != len(raw):
        raise OSError("short resource pool write")
    if stale is not None:
        # Only retire a previously validated, unlocked lease in this pool.
        current = _identity(fd, name)
        if not os.path.samestat(stale, current) or current.st_ctime_ns != stale.st_ctime_ns:
            raise ValueError(f"resource pool lease changed: {name}")
        os.unlink(name, dir_fd=fd)
    os.link(f"/proc/self/fd/{tmp}", name, dst_dir_fd=fd)
    return tmp


def _distinct(values, kind):
    return (isinstance(values, list) and all(type(v) is kind for v in values)
            and len(set(values)) == len(values))


def _valid_capacity(capacity):
    if not isinstance(capacity, dict) or set(capacity) != {"cpu_ids", "gpu_ids", "memory_mb"}:
        return False
    cpus, gpus, memory = capacity["cpu_ids"], capacity["gpu_ids"], capacity["memory_mb"]
    return (_distinct(cpus, int) and bool(cpus) and cpus[0] >= 0 and sorted(cpus) == cpus
            and _distinct(gpus, str) and all(gpus) and type(memory) is int and memory >= 0)


def _metadata(fd):
    with _read(fd, "capacity.json") as (_, data):
        if (set(data) != {"format", "version", "directory", "inode", "token", "capacity"}
                or data["format"] != "praxic-queue-resource-pool" or type(data["version"]) is not int
                or data["version"] != 1 or data["directory"] != os.fstat(fd).st_ino
                or not isinstance(data["token"], str) or not re.fullmatch("[0-9a-f]{32}", data["token"])
                or not _valid_capacity(data["capacity"])):
            raise ValueError("invalid resource pool metadata")
        return data["token"], data["capacity"]


def _slot(cpu):
    # Every job uses at least one CPU. Its first CPU uniquely names its lease.
    return f"cpu-{cpu}.lease"


def _snapshot(fd, token, capacity):
    names = set(os.listdir(fd)) - {"capacity.json"}
    if names - {_slot(cpu) for cpu in capacity["cpu_ids"]}:
        raise ValueError("unrelated files in resource pool")
    active, stale = [], {}
    for cpu in capacity["cpu_ids"]:
        name = _slot(cpu)
        if name not in names:
            continue
        with _read(fd, name) as (slot, data):
            record = data.get("allocation")
            if (set(data) != {"token", "inode", "allocation"} or data["token"] != token
                    or not isinstance(record, dict)
                    or set(record) != {"out", "id", "attempt", "cpu_ids", "gpu_ids", "memory_mb"}
                    or not isinstance(record["out"], str) or not os.path.isabs(record["out"])
                    or not isinstance(record["id"], str) or not record["id"]
                    or type(record["attempt"]) is not int or record["attempt"] < 1
                    or not _valid_capacity({key: record[key] for key in capacity})
                    or record["cpu_ids"][0] != cpu or record["memory_mb"] > capacity["memory_mb"]
                    or not set(record["cpu_ids"]).issubset(capacity["cpu_ids"])
                    or not set(record["gpu_ids"]).issubset(capacity["gpu_ids"])):
                raise ValueError(f"invalid resource pool lease: {name}")
            try:
                fcntl.flock(slot, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                active.append(record)
            else:
                stale[name] = os.fstat(slot.fileno())
    return available(capacity, active), active, stale


def open_pool(path, capacity, *, exclude=()):
    """Initialize an empty directory or validate every existing record before use."""
    directory = pool_path(path)
    if not _valid_capacity(capacity):
        raise ValueError("invalid resource pool capacity")
    for location in exclude:
        path = Path(location)
        other = path.resolve()
        if (directory.is_relative_to(other) or other.is_relative_to(directory)
                or any(p.name == ".." and p.parent.resolve().is_relative_to(directory)
                       for p in (path, *path.parents))):
            raise ValueError(f"resource pool must be separate from {location}")
    with _locked(directory, fcntl.LOCK_EX, create=True) as fd:
        names = os.listdir(fd)
        if not names:
            if directory == Path.cwd():
                raise ValueError("use a dedicated resource pool outside the working directory itself")
            data = dict(format="praxic-queue-resource-pool", version=1, token=uuid4().hex,
                        directory=os.fstat(fd).st_ino, capacity=capacity)
            with ExitStack() as stack:
                _publish(stack, fd, "capacity.json", data)
        elif "capacity.json" not in names:
            raise ValueError(f"not an empty directory or a Praxic resource pool: {directory}")
        token, actual = _metadata(fd)
        if actual != capacity:
            raise ValueError(f"resource pool capacity mismatch: pool {actual}, queue {capacity}")
        _snapshot(fd, token, capacity)
    return _Pool(directory, token)


def available(capacity, allocations):
    cpus = capacity["cpu_ids"].copy()
    gpus = capacity["gpu_ids"].copy()
    memory = capacity["memory_mb"]
    for allocation in allocations:
        for cpu in allocation["cpu_ids"]:
            cpus.remove(cpu)
        for gpu in allocation["gpu_ids"]:
            gpus.remove(gpu)
        memory -= allocation["memory_mb"]
        if memory < 0:
            raise ValueError("invalid resource pool memory reservations")
    return dict(cpu_ids=cpus, gpu_ids=gpus, memory_mb=memory)


def _shortage(free, job):
    counts = dict(cores=len(free["cpu_ids"]), gpus=len(free["gpu_ids"]), memory_mb=free["memory_mb"])
    return [key for key, count in counts.items() if job[key] > count]


def pool_status(path):
    """Inspect an initialized pool without creating or changing any files."""
    directory = pool_path(path)
    with _locked(directory, fcntl.LOCK_SH) as fd:
        token, capacity = _metadata(fd)
        free, allocations, _ = _snapshot(fd, token, capacity)
        return dict(version=1, resource_pool=str(directory), capacity=capacity,
                    available=free, allocations=allocations)


@contextmanager
def reserve(pool, capacity, root, job, free):
    """Close our copy on every path. Never LOCK_UN a shared descriptor."""
    # A previous snapshot can rule out more jobs this pass. Refresh under
    # the directory lock before granting any shared reservation.
    short = _shortage(free, job)
    if pool is None or short:
        yield free, short, None
        return
    with ExitStack() as stack:
        with _locked(pool.path, fcntl.LOCK_EX) as fd:
            if _metadata(fd) != (pool.token, capacity):
                raise ValueError("resource pool changed during queue run")
            free, _, stale = _snapshot(fd, pool.token, capacity)
            lease = None
            short = _shortage(free, job)
            if not short:
                cpus = free["cpu_ids"][:job["cores"]]
                gpus = free["gpu_ids"][:job["gpus"]]
                record = dict(out=str(root), id=job["id"], attempt=job["attempts"] + 1,
                              cpu_ids=cpus, gpu_ids=gpus, memory_mb=job["memory_mb"])
                name = _slot(cpus[0])
                lease = _publish(stack, fd, name, dict(token=pool.token, allocation=record), stale.get(name))
        yield free, short, lease

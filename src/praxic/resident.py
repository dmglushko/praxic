"""Keep intermediate values in process memory (CPU or GPU) between pipeline steps.

A `ResidentSession` is an opt-in, in-process alternative to file stages for expensive pipelines
whose intermediates should stay where they are. It composes ordinary Python callables, hands out
`Handle`s to the objects they return and gives back the very same objects (`session.get(h) is
value`). It never serializes, hashes, copies, converts or moves a value, writes nothing to disk and
imports nothing beyond the standard library.

- Reuse is explicit and session-local: a call with `key=` is reused only when the key, the
  function object, the settings and the identity of every input handle all match. Inputs are
  identified by the session entry (and its version), never by content.
- Memory is budgeted per device label (`"cpu"`, `"cuda:0"`, ...) from declared byte sizes or a
  value's `.nbytes`. Released, unpinned cached values are evicted least recently used first when
  room is needed; when that is not enough the session refuses with `ResidentBudgetError`. It
  never spills to host memory or disk.
- The session never transfers data between devices. A call whose inputs live on another device
  is refused unless it says `cross_device=True`, meaning the callable does the transfer itself.

Accounting is of declared sizes, not of allocator state: see `docs/resident.md` for the limits.
A session is meant for one thread.
"""

from __future__ import annotations

import itertools
import re
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Self

from .memory import parse_memory_size

__all__ = [
    "Handle",
    "ResidentBudgetError",
    "ResidentError",
    "ResidentSession",
    "StaleHandleError",
    "WrongDeviceError",
]

_DEVICE_RE = re.compile(r"^[a-z][a-z0-9_.-]*(:[0-9]+)?$")
_SESSION_IDS = itertools.count(1)


class ResidentError(RuntimeError):
    """A resident session refused an operation."""


class ResidentBudgetError(ResidentError, MemoryError):
    """A value does not fit in its device budget, even after evicting released cached values."""


class StaleHandleError(ResidentError, LookupError):
    """The handle was released, its session closed, or it belongs to another session."""


class WrongDeviceError(ResidentError, ValueError):
    """A value or input is on a device the call did not declare, or the device has no budget."""


def _device_label(device: Any) -> str:
    if not isinstance(device, str):
        raise TypeError(f"a device label must be a string such as 'cpu' or 'cuda:0', got {device!r}")
    label = device.strip().lower()
    if not _DEVICE_RE.match(label):
        raise ValueError(f"not a device label: {device!r} (use names such as 'cpu', 'cuda:0', 'mps')")
    return label


def _budget_bytes(device: str, value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            raise ValueError(f"budget for {device}: give bytes as an int or a size with a unit such as '512M', not {value!r}")
        return parse_memory_size(text)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"budget for {device} must be a non-negative number of bytes, got {value!r}")
    return value


def _size(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if amount < 1024 or unit == "GiB":
            return f"{value} B" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{value} B"  # unreachable


def _freeze(value: Any, where: str) -> tuple:
    """A hashable, type-tagged copy of a plain settings value, so `1`, `1.0`, `True`, `0.0` and
    `-0.0` never collide. Only small plain values are accepted: payloads are never hashed."""
    if value is None or isinstance(value, (bool, str, bytes)):
        return (type(value).__name__, value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", repr(value))
    if isinstance(value, (list, tuple)):
        return (type(value).__name__, tuple(_freeze(v, where) for v in value))
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise TypeError(f"{where}: dict keys must be strings")
        return ("dict", tuple((k, _freeze(v, where)) for k, v in value.items()))
    if isinstance(value, Handle):
        raise TypeError(f"{where}: pass handles as positional inputs, not inside settings")
    raise TypeError(
        f"{where}: a keyed call needs plain settings (None, bool, int, float, str, bytes, list, tuple, dict), "
        f"got {type(value).__name__}; put arrays in the session and pass their handles"
    )


class _Identity:
    """Compares and hashes a callable by identity, so unhashable callables can be cache keys."""

    __slots__ = ("fn",)

    def __init__(self, fn: Any):
        self.fn = fn

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Identity) and other.fn is self.fn

    def __hash__(self) -> int:
        return id(self.fn)


class _Entry:
    """One object held by a session. `base` is set when the object is another entry's object."""

    __slots__ = (
        "base",
        "consumers",
        "dependents",
        "device",
        "holds",
        "index_key",
        "inputs",
        "label",
        "nbytes",
        "pinned",
        "serial",
        "sizer",
        "value",
        "version",
    )

    def __init__(self, serial: int, value: Any, device: str, nbytes: int, base: _Entry | None, label: str | None):
        self.serial = serial
        self.value = value
        self.device = device
        self.nbytes = nbytes
        self.base = base
        self.holds = 0  # live handles
        self.dependents = 0  # alias entries sharing this object
        self.index_key: tuple | None = None
        self.inputs: tuple[int, ...] = ()
        self.consumers: dict[int, None] = {}  # cached results indexed by this root
        self.sizer: Callable[[Any], int] | None = None
        self.pinned = False
        self.version = 0
        self.label = label

    @property
    def root(self) -> _Entry:
        return self.base if self.base is not None else self

    def retained(self) -> bool:
        return self.holds > 0 or self.dependents > 0 or self.index_key is not None

    def evictable(self) -> bool:
        return self.holds == 0 and self.dependents == 0 and self.index_key is not None and not self.pinned


class Handle:
    """A reference to a value held by a `ResidentSession`.

    It carries only metadata (`device`, `nbytes`, `key`); use `session.get(handle)` for the object.
    Handles refuse pickling and copying, so they cannot leak into a cache or another process.
    Dropping the last reference to a handle releases it at the session's next operation; a `with`
    block or `session.release` releases it at once."""

    __slots__ = ("__weakref__", "_entry", "_finalizer", "_session")

    def __init__(self, session: ResidentSession, entry: _Entry):
        self._session = session
        self._entry: _Entry | None = entry
        entry.holds += 1
        self._finalizer = weakref.finalize(self, session._dropped.append, entry)
        self._finalizer.atexit = False

    def _stale(self) -> None:
        self._finalizer.detach()
        self._entry = None

    @property
    def alive(self) -> bool:
        return self._entry is not None

    def _live(self) -> _Entry:
        if self._entry is None:
            raise StaleHandleError("this handle was released or its session was closed")
        return self._entry

    @property
    def device(self) -> str:
        return self._live().device

    @property
    def nbytes(self) -> int:
        """Bytes charged to the device for this value (0 for an object shared with another handle's
        entry, which is charged once)."""
        return self._live().nbytes

    @property
    def key(self) -> str | None:
        return self._live().label

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        if self._entry is not None:
            self._session.release(self)

    def __reduce__(self):
        raise TypeError("a resident Handle cannot be pickled: its value lives only in this process")

    def __copy__(self):
        raise TypeError("a resident Handle cannot be copied; call session.get(handle) for the value")

    def __deepcopy__(self, memo):
        self.__copy__()

    def __repr__(self) -> str:
        entry = self._entry
        if entry is None:
            return "<Handle released>"
        key = f" key={entry.label!r}" if entry.label else ""
        return f"<Handle #{entry.serial} {entry.device} {entry.nbytes} bytes{key}>"


class ResidentSession:
    """Run callables on in-memory values and keep the results resident between calls.

    `budgets` maps device labels to byte limits (an int, a size such as `"6G"`, or `None` for no
    limit). With budgets given, values on any other device are refused; with `budgets=None` every
    device is allowed and unbounded but still counted. `max_cached` bounds the number of released
    cached values kept for reuse. `device_of(value)`, if given, reports a value's actual device
    label (or `None` if unknown), and a value that disagrees with its declared device is refused.

    Use it as a context manager, or call `close()`, to drop every value and stale every handle."""

    def __init__(
        self,
        budgets: Mapping[str, int | str | None] | None = None,
        *,
        default_device: str = "cpu",
        max_cached: int | None = None,
        device_of: Callable[[Any], str | None] | None = None,
    ):
        if max_cached is not None and (isinstance(max_cached, bool) or not isinstance(max_cached, int) or max_cached < 0):
            raise ValueError(f"max_cached must be a non-negative int or None, got {max_cached!r}")
        self._budgets: dict[str, int | None] | None = None
        if budgets is not None:
            self._budgets = {}
            for name, limit in budgets.items():
                label = _device_label(name)
                if label in self._budgets:
                    raise ValueError(f"device {label!r} is listed twice in budgets")
                self._budgets[label] = _budget_bytes(label, limit)
        self.default_device = _device_label(default_device)
        self._check_device(self.default_device)
        self.max_cached = max_cached
        self.device_of = device_of
        self.id = next(_SESSION_IDS)
        self._serials = itertools.count(1)
        self._entries: dict[int, _Entry] = {}  # serial -> entry
        self._by_object: dict[int, _Entry] = {}  # id(value) -> root entry (the entry keeps the object alive)
        self._index: dict[tuple, _Entry] = {}
        self._lru: OrderedDict[int, _Entry] = OrderedDict()  # evictable entries, oldest first
        self._used: dict[str, int] = {}
        self._peak: dict[str, int] = {}
        self._handles: weakref.WeakSet[Handle] = weakref.WeakSet()
        self._dropped: deque[_Entry] = deque()  # entries whose handles were garbage collected
        self._closed = False
        self.hits = self.misses = self.uncached = self.evictions = self.refusals = self.errors = 0

    # -- context manager ----------------------------------------------------------------------

    def __enter__(self) -> Self:
        self._open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Stale every handle and drop every reference the session holds. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        for handle in list(self._handles):
            handle._stale()
        self._handles = weakref.WeakSet()
        self._dropped.clear()
        self._entries.clear()
        self._by_object.clear()
        self._index.clear()
        self._lru.clear()
        for device in self._used:
            self._used[device] = 0

    @property
    def closed(self) -> bool:
        return self._closed

    # -- public operations --------------------------------------------------------------------

    def put(self, value: Any, *, device: str | None = None, nbytes: int | Callable[[Any], int] | None = None) -> Handle:
        """Hold an existing object and return a handle to it. The object is not copied."""
        self._open()
        label = self._resolve_device(device, ())
        return self._admit([value], label, nbytes, None, (), modifies=False)

    def call(
        self,
        fn: Callable[..., Any],
        /,
        *inputs: Any,
        key: str | None = None,
        settings: Mapping[str, Any] | None = None,
        device: str | None = None,
        nbytes: int | Callable[[Any], int] | None = None,
        pin: bool = False,
        cross_device: bool = False,
    ) -> Handle:
        """Run `fn(*values, **settings)` and hold its result, where each handle in `inputs` is
        replaced by its object. Returns a handle to the result.

        With `key`, the result is cached in this session: a later call with the same key, function
        object, settings and input handles (same entries, not modified since) returns a new handle to
        the same object without running `fn`. Every other input must then be a plain value.
        `nbytes` (an int checked before `fn` runs, or a function of the result) overrides
        `result.nbytes`. `pin=True` keeps a cached result from eviction until `invalidate` or `close`.
        The call's device defaults to the first input handle's device, else `default_device`."""
        self._open()
        if not callable(fn):
            raise TypeError(f"call needs a callable, got {type(fn).__name__}")
        if key is not None and (not isinstance(key, str) or not key):
            raise TypeError("key must be a non-empty string")
        if pin and key is None:
            raise ValueError("pin=True needs a key: only cached results can be pinned")
        settings = dict(settings or {})
        for name, value in settings.items():
            if isinstance(value, Handle):
                raise TypeError(f"setting {name!r}: pass handles as positional inputs, not inside settings")
        entries = [self._entry(h) if isinstance(h, Handle) else None for h in inputs]
        label = self._resolve_device(device, [e for e in entries if e is not None])
        if not cross_device:
            for position, entry in enumerate(entries):
                if entry is not None and entry.device != label:
                    raise WrongDeviceError(
                        f"input {position} is on {entry.device} but the call runs on {label}; the session never "
                        "moves data: transfer it yourself in a call with cross_device=True"
                    )

        index_key = None
        if key is not None:
            where = f"call {key!r}"
            identity = tuple(
                ("handle", e.root.serial, e.root.version) if e is not None else _freeze(v, f"{where} input {i}")
                for i, (e, v) in enumerate(zip(entries, inputs))
            )
            index_key = (key, _Identity(fn), label, identity, _freeze(settings, f"{where} settings"))
            hit = self._index.get(index_key)
            if hit is not None:
                self.hits += 1
                self._lru.pop(hit.serial, None)
                if pin:
                    hit.pinned = True
                return self._issue(hit)
            self.misses += 1
        else:
            self.uncached += 1

        what = f"result of {self._name(fn, key)}"
        if isinstance(nbytes, int) and not isinstance(nbytes, bool):
            try:
                self._ensure_room(label, nbytes, what=what)  # refuse before fn allocates anything
            except ResidentError as exc:
                self.refusals += 1
                raise exc.with_traceback(None)
        args = [e.value if e is not None else v for e, v in zip(entries, inputs)]
        try:
            box = [fn(*args, **settings)]
        except BaseException:
            self.errors += 1
            raise
        finally:
            del args
        # `box` hands the only reference over, so a refused result is not kept alive by this frame.
        return self._admit(box, label, nbytes, index_key, entries, modifies=True, pin=pin, what=what, label=key)

    def get(self, handle: Handle, *, device: str | None = None) -> Any:
        """The object itself (not a copy). With `device`, refuse if it lives elsewhere."""
        entry = self._entry(handle)
        if device is not None and _device_label(device) != entry.device:
            raise WrongDeviceError(f"the value is on {entry.device}, not {_device_label(device)}")
        return entry.value

    def release(self, handle: Handle) -> None:
        """Stale this handle now. The value is dropped unless another handle holds it or it is cached."""
        entry = self._entry(handle)
        self._handles.discard(handle)
        handle._stale()
        self._unhold(entry)

    def invalidate(self, target: str | Handle | None = None) -> int:
        """Stop reusing cached results and return how many were dropped from the index.

        `target` is a key (forget every cached result under it), a handle (its object was changed
        in place: forget every cached result computed from it, and the handle's own cache entry), or
        `None` (forget all). Held values stay valid for their handles."""
        self._open()
        if isinstance(target, Handle):
            entry = self._entry(target)
            root = entry.root
            count = self._modified(root)
            for e in {entry, root}:
                if e.index_key is not None:
                    self._unindex(e)
                    count += 1
            return count
        if target is not None and not isinstance(target, str):
            raise TypeError(f"invalidate takes a key, a handle or None, got {type(target).__name__}")
        doomed = [e for k, e in self._index.items() if target is None or k[0] == target]
        for entry in doomed:
            self._unindex(entry)
        return len(doomed)

    def usage(self, device: str | None = None) -> int:
        """Bytes currently charged to `device` (default: `default_device`)."""
        if not self._closed:
            self._collect()
        return self._used.get(self._label(device), 0)

    def peak(self, device: str | None = None) -> int:
        """Highest number of bytes charged to `device` at once during this session."""
        return self._peak.get(self._label(device), 0)

    def budget(self, device: str | None = None) -> int | None:
        label = self._label(device)
        self._check_device(label)
        return None if self._budgets is None else self._budgets[label]

    def summary(self) -> dict[str, Any]:
        """Counters as plain JSON values, suitable for a Praxic stage's scalar result."""
        if not self._closed:
            self._collect()
        devices = sorted(set(self._used) | set(self._budgets or ()))
        return {
            "devices": {
                d: {"budget": None if self._budgets is None else self._budgets.get(d),
                    "used": self._used.get(d, 0), "peak": self._peak.get(d, 0)}
                for d in devices
            },
            "values": len(self._entries),
            "cached": len(self._index),
            "hits": self.hits,
            "misses": self.misses,
            "uncached": self.uncached,
            "evictions": self.evictions,
            "refusals": self.refusals,
            "errors": self.errors,
            "closed": self._closed,
        }

    def __repr__(self) -> str:
        state = "closed" if self._closed else f"{len(self._entries)} values"
        return f"<ResidentSession #{self.id} {state}>"

    def __reduce__(self):
        raise TypeError("a ResidentSession cannot be pickled: its values live only in this process")

    # -- internals ----------------------------------------------------------------------------

    @staticmethod
    def _name(fn: Callable[..., Any], key: str | None) -> str:
        return repr(key) if key else getattr(fn, "__qualname__", None) or type(fn).__name__

    def _open(self) -> None:
        if self._closed:
            raise ResidentError("this resident session is closed")
        self._collect()

    def _collect(self) -> None:
        while self._dropped:
            self._unhold(self._dropped.popleft())

    def _live_bytes(self, devices: Iterable[str]) -> dict[str, int]:
        """Snapshot held and pinned charges on normalized devices without evicting cache entries."""
        self._open()
        live = dict.fromkeys(devices, 0)
        # _by_object contains each root once, even when only aliases hold it.
        for root in self._by_object.values():
            if root.device in live and not root.evictable():
                live[root.device] += root.nbytes
        return live

    def _label(self, device: str | None) -> str:
        return self.default_device if device is None else _device_label(device)

    def _check_device(self, label: str) -> None:
        if self._budgets is not None and label not in self._budgets:
            raise WrongDeviceError(f"no budget declared for device {label!r} (known: {', '.join(sorted(self._budgets))})")

    def _resolve_device(self, device: str | None, entries) -> str:
        label = _device_label(device) if device is not None else (entries[0].device if entries else self.default_device)
        self._check_device(label)
        return label

    def _entry(self, handle: Any) -> _Entry:
        if not isinstance(handle, Handle):
            raise TypeError(f"expected a Handle, got {type(handle).__name__}")
        if handle._session is not self:
            raise StaleHandleError("this handle belongs to another resident session")
        if self._closed:
            raise StaleHandleError("this handle's session is closed")
        return handle._live()

    def _issue(self, entry: _Entry) -> Handle:
        handle = Handle(self, entry)
        self._handles.add(handle)
        return handle

    def _measure(self, value: Any, nbytes: int | Callable[[Any], int] | None, what: str,
                 fallback: int | None = None) -> int:
        declared = nbytes(value) if callable(nbytes) else nbytes
        reported = getattr(value, "nbytes", None)
        if isinstance(reported, bool) or not isinstance(reported, int):
            reported = fallback if nbytes is None else None
        size = reported if declared is None else declared
        if size is None:
            raise ResidentError(f"{what}: its size is unknown; pass nbytes= (it has no integer .nbytes)")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ResidentError(f"{what}: nbytes must be a non-negative int, got {size!r}")
        if reported is not None and declared is not None and declared < reported:
            raise ResidentError(f"{what}: declared nbytes={declared} is less than its .nbytes={reported}")
        return size

    def _admit(self, box: list, device: str, nbytes, index_key, inputs, *, modifies: bool,
               pin: bool = False, what: str = "value", label: str | None = None) -> Handle:
        value = box.pop()
        existing = self._by_object.get(id(value))
        if existing is not None:
            # Protect even a released cached root while invalidating and making room.
            existing.holds += 1
            self._lru.pop(existing.serial, None)
        try:
            if self.device_of is not None:
                actual = self.device_of(value)
                if actual is not None and _device_label(actual) != device:
                    raise WrongDeviceError(f"{what} is on {_device_label(actual)}, but the call declared {device}")
            if existing is not None:
                if existing.device != device:
                    raise WrongDeviceError(f"{what} is already held on {existing.device}, not {device}")
                if nbytes is None:
                    nbytes = existing.sizer
                size = self._measure(value, nbytes, what, existing.nbytes)
                delta = size - existing.nbytes
                if modifies or delta:
                    self._modified(existing)
                    self._unindex(existing)
                if delta > 0:
                    self._ensure_room(device, delta, what=what, resizing=True)
                existing.nbytes = size
                existing.sizer = nbytes if callable(nbytes) else None
                self._charge(device, delta)
                entry = _Entry(next(self._serials), value, device, 0, existing, label)
                existing.dependents += 1
                self._entries[entry.serial] = entry
                return self._issue(entry)
            size = self._measure(value, nbytes, what)
            self._ensure_room(device, size, what=what)
        except BaseException as exc:
            if existing is not None and (modifies or not isinstance(exc, WrongDeviceError)):
                # The mutation cannot be undone. No alias can safely retain the old charge.
                self._discard(existing)
            del value
            if isinstance(exc, ResidentError):
                self.refusals += 1
                raise exc.with_traceback(None)
            raise
        finally:
            if existing is not None:
                self._unhold(existing)
        entry = _Entry(next(self._serials), value, device, size, None, label)
        entry.sizer = nbytes if callable(nbytes) else None
        del value
        self._entries[entry.serial] = entry
        self._by_object[id(entry.value)] = entry
        self._charge(device, size)
        if index_key is not None:
            entry.index_key = index_key
            entry.inputs = tuple(e.root.serial for e in inputs if e is not None)
            for serial in entry.inputs:
                self._entries[serial].consumers[entry.serial] = None
            entry.pinned = pin
            self._index[index_key] = entry
        handle = self._issue(entry)
        self._trim()
        return handle

    def _discard(self, root: _Entry) -> None:
        self._unindex(root)
        for handle in list(self._handles):
            if handle._entry is not None and handle._entry.root is root:
                self.release(handle)
        self._collect()

    def _charge(self, device: str, delta: int) -> None:
        used = self._used.get(device, 0) + delta
        self._used[device] = used
        self._peak[device] = max(self._peak.get(device, 0), used)

    def _ensure_room(self, device: str, size: int, *, what: str, resizing: bool = False) -> None:
        budget = None if self._budgets is None else self._budgets[device]
        if budget is None:
            return
        if size > budget:
            raise ResidentBudgetError(f"{what} needs {_size(size)}, more than the whole {device} budget of {_size(budget)}")
        if resizing and self._used[device] + size > budget:
            # Avoid evicting unrelated values for a resize that cannot succeed.
            # Evicting a cache input can also orphan pinned or cross-device results.
            needed = self._used[device] + size - budget
            pending = [e for e in self._lru.values() if e.device == device and e.nbytes]
            seen = set()
            while pending and needed > 0:
                entry = pending.pop()
                if entry.serial in seen or entry.holds or entry.dependents:
                    continue
                seen.add(entry.serial)
                if entry.device == device:
                    needed -= entry.nbytes
                pending.extend(self._entries[serial] for serial in entry.consumers)
            if needed > 0:
                raise ResidentBudgetError(f"{what} cannot grow by {_size(size)} within the {device} budget of {_size(budget)}")
        while self._used.get(device, 0) + size > budget:
            victim = next((e for e in self._lru.values() if e.device == device and e.nbytes > 0), None)
            if victim is None:
                used = self._used.get(device, 0)
                raise ResidentBudgetError(
                    f"{what} needs {_size(size)} on {device}, but {_size(used)} of the {_size(budget)} budget is held "
                    "by live handles or pinned values. Release handles or raise the budget; the session does not "
                    "spill to host memory or disk."
                )
            self.evictions += 1
            self._unindex(victim)

    def _trim(self) -> None:
        if self.max_cached is None:
            return
        while len(self._lru) > self.max_cached:
            _, victim = next(iter(self._lru.items()))
            self.evictions += 1
            self._unindex(victim)

    def _unhold(self, entry: _Entry) -> None:
        entry.holds -= 1
        self._settle(entry)
        self._trim()

    def _settle(self, entry: _Entry) -> None:
        # A freed input can orphan an arbitrarily deep chain of cached results.
        pending = [entry]
        while pending:
            current = pending.pop()
            if current.evictable():
                self._lru[current.serial] = current
                self._lru.move_to_end(current.serial)
                continue
            self._lru.pop(current.serial, None)
            if current.retained():
                continue
            del self._entries[current.serial]
            if current.base is not None:
                current.base.dependents -= 1
                pending.append(current.base)
                current.base = None
            else:
                del self._by_object[id(current.value)]
                self._used[current.device] -= current.nbytes
                for serial in list(current.consumers):
                    other = self._entries[serial]
                    self._unlink(other)
                    pending.append(other)
            current.value = None
            current.sizer = None

    def _unlink(self, entry: _Entry) -> None:
        if entry.index_key is not None:
            del self._index[entry.index_key]
            entry.index_key = None
            for serial in entry.inputs:
                root = self._entries.get(serial)
                if root is not None:
                    root.consumers.pop(entry.serial, None)
            entry.inputs = ()

    def _unindex(self, entry: _Entry) -> None:
        if entry.index_key is not None:
            self._unlink(entry)
            self._settle(entry)

    def _modified(self, root: _Entry) -> int:
        """Forget results computed from the old contents of this object."""
        root.version += 1
        doomed = [self._entries[serial] for serial in root.consumers]
        for entry in doomed:
            self._unindex(entry)
        return len(doomed)

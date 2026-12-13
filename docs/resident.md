# Keep intermediates in memory

Praxic stages hand their results over as files, which is what makes them
cacheable and reproducible. For an expensive pipeline whose intermediate
arrays are large, or live on a GPU, that round trip can cost more than the
step itself. `praxic.resident` is an opt-in, in-process alternative for the
steps inside one stage: a `ResidentSession` runs ordinary Python callables,
keeps what they return as live objects in CPU or GPU memory and passes them
to the next step as they are. For a graph of connected operations with
planned transfers and last-use cleanup, see [ResidentGraph](resident-graph.md).
For a generated input larger than the device budget, use
[ResidentStream](resident-stream.md) to reduce one window at a time.

A session never serializes, hashes, copies, converts or moves a value. It
does not write to disk, does not open the network, and needs nothing beyond
the standard library: NumPy, CuPy, PyTorch and other array libraries are
used by your callables, not by the session. Nothing it holds survives the
process. Keep the stage's own result small and plain (scalars, short lists)
so Praxic can cache it as usual.

```python
from praxic.resident import ResidentSession

with ResidentSession(budgets={"cpu": "2G"}) as session:
    raw = session.put(load_samples())               # a handle to the object, not a copy
    clean = session.call(remove_outliers, raw, key="clean", settings={"z": 4.0})
    model = session.call(fit, clean, key="fit", settings={"degree": 3})
    score = evaluate(session.get(model))            # the object returned by `fit`
```

`examples/resident.py` is a complete experiment. Each branch is a normal
`@python_stage` that smooths one 20,000-sample signal with four window
widths inside a session and returns only scalars: the residual for each
window, cache hits, evictions and peak bytes. Run it with

```sh
python examples/resident.py --out runs/resident
```

## API

`ResidentSession(budgets=None, *, default_device="cpu", max_cached=None, device_of=None)`

- `budgets` maps device labels to a byte limit: an int, a size with a unit
  such as `"512M"` or `"6G"`, or `None` for a tracked device without a limit.
  With `budgets` given, values on any unlisted device are refused. With
  `budgets=None` every device is allowed and unbounded but still counted.
- `default_device` is used when a call has no input handles and no
  `device=`. It must be in `budgets` when they are given.
- `max_cached` bounds how many released cached values are kept for reuse.
- `device_of(value)`, when given, returns a value's actual device label or
  `None`. A value that disagrees with its declared device is refused.

| Method | Does |
| --- | --- |
| `put(value, *, device=None, nbytes=None)` | Holds an existing object and returns a `Handle`. |
| `call(fn, *inputs, key=None, settings=None, device=None, nbytes=None, pin=False, cross_device=False)` | Runs `fn(*values, **settings)`, where each `Handle` in `inputs` is replaced by its object, and returns a `Handle` to the result. |
| `get(handle, *, device=None)` | Returns the object itself. With `device`, refuses if it lives elsewhere. |
| `release(handle)` | Stales the handle at once. The value is dropped unless another handle holds it or it is cached. |
| `invalidate(target=None)` | Stops reuse of cached results for a key, for results computed from a handle that changed in place, or for all. Returns how many were dropped. |
| `usage(device=None)`, `peak(device=None)`, `budget(device=None)` | Bytes charged now, the most charged at once, and the limit. |
| `summary()` | Plain JSON counters: per-device `budget`, `used` and `peak`; `values`, `cached`, `hits`, `misses`, `uncached`, `evictions`, `refusals`, `errors`, `closed`. |
| `close()` | Drops every value and stales every handle. The `with` block calls it, also on an exception. |

A `Handle` has `device`, `nbytes`, `key` and `alive`. It can be used as a
context manager that releases it on exit. Handles cannot be pickled or
copied, so they cannot leak into a Praxic cache entry or another process. A
handle from another session, or one that was released or whose session was
closed, raises `StaleHandleError`.

Errors are `ResidentError` and its subclasses `ResidentBudgetError` (also a
`MemoryError`), `StaleHandleError` and `WrongDeviceError` (also a
`ValueError`). An exception raised by your callable propagates unchanged and
leaves the session as it was: nothing is cached and the inputs stay valid.

## Reuse is explicit

A call without `key` always runs. A call with `key` is cached in the session
and reused only when all of these match: the key, the function object, the
device, the settings, and the identity of every input handle. Inputs are
identified by the session's entry for that object, never by content, so two
equal arrays put separately are different inputs. Settings and any non-handle
inputs of a keyed call must be plain values (`None`, `bool`, `int`, `float`,
`str`, `bytes`, lists, tuples and dicts with string keys). They are compared
with their types: `1`, `1.0` and `True` are different settings, and so are
`0.0` and `-0.0`. Pass arrays as handles, not as settings.

A cache hit returns a new handle to the same object without running the
function. A redefined function (a new function object) never hits. Reuse
lasts only as long as the session.

## In-place steps

When a call returns an object the session already holds (an in-place step
such as `x.mul_(2)` in PyTorch), the object is charged once and its new
handle reports `nbytes == 0`. The session treats that object as changed:
results cached from its old contents are dropped and are never hit again.

When the same object comes back from a call or is put again, its original
entry takes the updated charge. Pass the new total with `nbytes=`, or use
a sizing function such as `nbytes=len`. The session remembers that function
until you supply a different size declaration. Without a sizing function or
a new declaration, it reads `.nbytes` again. If the object has no integer
`.nbytes` either, the previous charge stands. Supply a fresh size for such
objects whenever they resize.

Growth needs room only for the increase after stale results are dropped.
Shrinking returns room immediately. If a returned object no longer fits or
cannot be measured safely, the session cannot undo the mutation. It drops
the object, stales **all** its handles and removes cached results that
depend on it. Separately held results remain usable. Refused growth does
not count toward the peak.

The session cannot detect changes made through `get`, by a callable that
raises, or by one that returns a different object. Call
`session.invalidate(handle)` to prevent stale hits after these changes.
Invalidation alone does not remeasure memory. If the size changed, also
put the object again with its current size. Distinct objects that share
underlying storage, such as array views, are charged separately.

## Memory, release and eviction

Each value is charged to its device from `nbytes=` when given (an int, or a
function of the value such as `len`), otherwise from the value's own integer
`.nbytes`. A value with neither is refused. A declared size smaller than the
value's `.nbytes` is refused too. A larger one is fine, for example to cover
padding or workspace you know about.

A value stays charged while a handle holds it, while another handle shares it,
or while it is cached. Releasing or dropping the last handle of an uncached
value frees it. A dropped handle is released at the session's next operation
(including `usage()` and `summary()`). `release` and a `with` block release at
once.

A released cached value stays for reuse until it is needed for room. When a
value does not fit its device budget, the session evicts released, unpinned
cached values on that device, least recently used first. Values held by a live
handle and cached values with `pin=True` are never evicted. If that is still
not enough the session raises `ResidentBudgetError` and keeps no reference to
the refused value. It does not spill to host memory or disk.

When `call` is given an integer `nbytes`, the budget is checked before the
function runs, so an oversized step is refused before it allocates anything.
This check reserves room for a separate result even when the function would
return an input. Use a sizing function or `.nbytes` for in-place steps near
the limit. In those cases the size is known only after the function returns.
The allocation has already happened by the time the session can refuse it.

## Devices

A device label is a lowercase name with an optional index: `cpu`, `cuda:0`,
`cuda:1`, `mps`, `xpu:0`. Labels are compared as text, so use the same
spelling throughout: `cuda` and `cuda:0` are different devices to the
session.

A call runs on `device=` if given, else on the device of its first input
handle, else on `default_device`. Input handles on another device are refused
with `WrongDeviceError`. The session never transfers data, implicitly or
otherwise. To move a value, write the transfer as a step of its own and mark it
with `cross_device=True`:

```python
on_gpu = session.call(lambda a: torch.from_numpy(a).to("cuda:0"), host, device="cuda:0",
                      cross_device=True)
```

The session takes the declared device on trust unless you pass `device_of`,
which lets it check each value against what the library reports.

## With a GPU library

The session only stores references, so any library works. A CuPy pipeline:

```python
import cupy as cp
from praxic.resident import ResidentSession

def device_of(value):
    return f"cuda:{value.device.id}" if isinstance(value, cp.ndarray) else None

with cp.cuda.Device(0), ResidentSession({"cuda:0": "6G"}, default_device="cuda:0",
                                        device_of=device_of) as session:
    x = session.call(lambda n: cp.random.default_rng(0).standard_normal(n), 50_000_000,
                     key="draw", nbytes=8 * 50_000_000)  # checked before allocating
    y = session.call(cp.fft.rfft, x, key="spectrum")
    power = session.call(lambda s: cp.abs(s) ** 2, y, key="power")
    peak = float(session.get(power).max())  # the only device-to-host copy
```

With PyTorch, use `device_of=lambda v: str(v.device) if isinstance(v, torch.Tensor) else None`
and labels such as `cuda:0`, which is what `str(tensor.device)` returns. A
recent tensor reports `.nbytes`. For older PyTorch versions pass
`nbytes=lambda t: t.element_size() * t.nelement()`.

## Limits

- **Declared bytes, not allocator state.** The budget counts the sizes you
  declare or `.nbytes` reports. It does not see allocator overhead, rounding
  to allocation granularity, fragmentation, workspace buffers that libraries
  such as cuBLAS or cuDNN create, temporaries inside your callable, the CUDA
  context itself, or memory used by other processes. Leave headroom below the
  physical memory.
- **Freeing returns memory to the library, not to the device.** Releasing a
  value drops the session's Python reference. CuPy's memory pool and
  PyTorch's caching allocator keep the block reserved for reuse, so tools such
  as `nvidia-smi` will not show it returned. Use the library's own calls
  (`cp.get_default_memory_pool().free_all_blocks()`,
  `torch.cuda.empty_cache()`) if another process needs it. Any other
  reference you keep (`session.get(h)` stored in a variable, a traceback, a
  closure) keeps the object alive regardless of the session.
- **GPU work is asynchronous.** A call returns when the library has queued its
  kernels, not when they finish. The session's counters and any timing taken
  around `call` say nothing about kernel completion, and an error in a kernel
  can surface in a later call. Synchronize (`cp.cuda.Device().synchronize()`,
  `torch.cuda.synchronize()`) before timing a step or trusting that it
  succeeded.
- **No transparent device transfer.** See [Devices](#devices). Values are
  never copied between CPU and GPU or between GPUs by the session.
- **No persistence or sharing.** Values live only in the session's process.
  Praxic caches only what the enclosing stage returns, so a stage that is
  replayed from the cache does not rerun the resident steps. A Praxic cache
  key covers the stage's settings and source, not the session's contents.
- **Identity, not content.** Reuse is keyed by which object went in, not by
  its bytes. Mutating an input without telling the session (see
  [In-place steps](#in-place-steps)) gives stale hits.
- **One thread.** A session is not safe to use from several threads at once.

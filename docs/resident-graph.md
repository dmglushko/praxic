# Connect resident callables

Use a `ResidentGraph` inside one Python process when several operations
share intermediate objects. Each named stage produces one handle. The
graph passes the original objects to trusted callables through a
[ResidentSession](resident.md). It writes no cache files and performs no
payload hashing, serialization, conversion or copying.

```python
from statistics import fmean

from praxic.resident import ResidentSession
from praxic.resident_graph import ResidentGraph

with ResidentSession({"cpu": 64}) as session:
    graph = ResidentGraph(session)
    graph.input("samples", session.put(b"ABC", nbytes=3))
    graph.stage("mean", fmean, "samples", device="cpu", nbytes=8, key="mean")
    graph.stage("maximum", max, "samples", device="cpu", nbytes=8)
    graph.stage("excess", lambda high, avg: high - avg, "maximum", "mean",
                device="cpu", nbytes=8)

    print(graph.plan("excess")["peak_bytes"])  # {'cpu': 27}
    with graph.run("excess") as run:
        assert session.get(run.outputs["excess"]) == 1.0
    print(run.report["stages"])
```

For the standalone distribution, use the same submodules under
`praxic_resident`. Run `python examples/resident_graph.py` for a signal
processing example. It removes the DC offset, checks RMS amplitude against
`statistics.pstdev` and compares predicted and observed peak charges.

## Declare and run

- `input(name, handle)` borrows a live handle from the same session. The
  graph retains a reference. You control when to release the handle.
- `stage(name, fn, *sources, device=..., nbytes=..., key=None)` calls
  `fn` with the named values in positional order. A zero-input stage can
  generate data. Names are unique across inputs and stages. Forward
  references and repeated arguments are allowed.
- `plan(*outputs)` checks the entire graph without calling any stage.
  Choose one or more distinct stage names. Missing sources, cycles,
  stale handles, invalid placements and excessive predicted live bytes
  fail before execution.
- `run(*outputs)` replans and runs **all** stages serially in topological
  order. Output selection controls retention. Each other stage handle is
  released after its final consumer. On failure the graph releases all
  handles it acquired, including earlier outputs, and propagates the
  exception. Use `with` or call `run.close()` to release successful outputs.
  Session caches and callable side effects can survive a failed run.
  To skip an independent branch, declare it in a separate graph. Both
  graphs can borrow the same handles from one session.

## Move data explicitly

A normal stage requires every input on its declared device. For a transfer,
provide one source and a callable that creates a value on another device.
For example, with CuPy on device zero, a NumPy input handle named `x` and
budgets for both devices, use the following stages.

```python
graph.transfer("uploaded", cp.asarray, "x", device="cuda:0", nbytes=size)
graph.stage("squared", cp.square, "uploaded", device="cuda:0", nbytes=size)
graph.transfer("downloaded", cp.asnumpy, "squared", device="cpu", nbytes=size)
```

Labels do not select a CUDA context, synchronize streams or verify hardware.
Manage those in your callables and use the session's `device_of` hook to
check actual placements. Use fresh results and treat inputs as read-only.
In-place changes can affect other branches and session alias accounting.

## Read the evidence

Plans and run reports contain plain metadata. Each step records sources,
placement, declared result bytes, releases and predicted live bytes after
release. Transfer records include both devices and both endpoint sizes.
They describe the declared operation, not measured bus traffic. A run
adds cache hits, handle charges and session usage after releases.

On each device in the graph, the plan starts with the bytes held by all
live handles and pinned cache entries in the session. This includes borrowed
inputs and unrelated values. Aliases count once. Released, evictable cache
entries are excluded and can raise actual usage until the session needs room.

The plan charges each declared result before releasing its inputs. It assumes
distinct results and a cold cache, so it can overestimate the space needed
when a stage would return an alias or hit a cache entry. The order is
deterministic for a given declaration order and does not minimize memory.
The session enforces its own budget at each call. Sizes are integer bytes
for payload accounting and exclude allocator overhead, temporary workspace
and references held outside the session.

Reuse is opt-in per stage. Supply a stable `key` for a pure callable and
reuse the same session, callable and unchanged input entries. Include any
captured configuration and size changes in the key. Released keyed values
can stay cached until eviction or invalidation. An uncached intermediate
can break downstream reuse when released. See [session rules](resident.md)
for invalidation and memory limits.

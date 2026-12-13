# Stream a generated input through Resident

Use `from praxic import ResidentSession, ResidentStream` to fold a logical
input into one fixed-size result in the current process. For the standalone
package, import both names from `praxic_resident`. The input can exceed the
device budget because the generator only needs to build the current window.

Run [the integer sum example](../examples/resident_stream.py) from the checkout
with `PYTHONPATH=src python examples/resident_stream.py`. It sums the integers
from zero through $N-1$ and checks the exact answer $N(N-1)/2$. For
$N=1{,}000{,}003$, the input spans 8,000,024 bytes in 245 blocks. The last
579 integers occupy 4,632 bytes. One 4,096-element block and the 8-byte
accumulator need at most 32,776 resident bytes.

## Plan and run

Construct a stream with explicit `device`, `items`, `block_items`, `item_bytes`,
`accumulator_bytes` and three trusted callbacks. All sizes are positive integers
except that `items` can be zero.

- `initialize()` returns a fresh, private accumulator on the device.
- `generate(start, stop)` returns a fresh block for the half-open interval
  $[start, stop)$. Windows are consecutive and increasing. Allocate exactly
  `(stop - start) * item_bytes` bytes, including for a short final window.
- `update(accumulator, block)` modifies the accumulator in place and returns
  `None`. Keep its size fixed. Never retain a block, including through a view,
  closure or accumulator field.

`stream.plan(session)` returns a JSON-safe dictionary with the device,
input bytes, block count, partial tail bytes (zero for complete blocks), and
peak bytes. It calls no callbacks and uses constant space in the input length.
For block length $B$, item width $w$ and accumulator size $A$, the stream
needs $A + w\min(N,B)$ bytes. An empty run returns the initialized accumulator.

The plan's `peak_bytes` adds the bytes already held by live handles and pinned
cache entries on that device, counting aliases once. Evictable cache entries
can stay resident until the session needs room. Planning reserves nothing.
Calling the stream repeats the check before initialization, and the session
checks space again before each allocation.

```python
result, metrics = stream(session, cancelled=stop_event.is_set)
with result:
    consume(session.get(result, device=stream.device))
```

The optional cancellation predicate runs before initialization and after each
block has been released. A true result raises `concurrent.futures.CancelledError`.
Exceptions propagate and the runner releases its handles on failure. On success
the caller owns the live result. Release it when done, especially before reusing
the stream with a tight budget. Metrics contain only `device`, `processed_bytes`,
`blocks` and `peak_bytes` for this run.

## Accounting and placement

The run's `metrics["peak_bytes"]` counts only the accumulator and largest
block. With 8 bytes already pinned, the integer sum example needs
a budget of 32,784 bytes and still reports 32,776 bytes in its run metrics.
Allow extra room for interpreter overhead, allocator pools, asynchronous work
and callback scratch space such as a GPU reduction temporary. The runner
schedules no transfers or synchronization. Select the backend device and
execution stream in caller code.
Use the session's `device_of` hook to verify placement. Arrays reporting
integer `.nbytes` are checked against declarations. For opaque values without
that attribute, sizes are trusted. Returning an object already held by the
session raises `ResidentError`. Distinct views can still share storage, so
allocate independent buffers and avoid reentering the session from callbacks.
A retained exception traceback can keep callback arguments alive even after
their handles have been released.

# Stream a generated input through Resident

Use `from praxic.resident_stream import ResidentStream` to fold a logical input
into one fixed-size result in the current process. The input can exceed the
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
peak bytes. It uses constant space and calls no callbacks. For block length
$B$, item width $w$ and accumulator size $A$, the declared peak is
$A + w\min(N,B)$. An empty run returns the initialized accumulator.

The plan checks the device's total budget. It reserves nothing. At execution
the session checks available space before each allocation. Other live or pinned
values can still cause refusal. Released cache entries may be evicted.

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

The peak counts the stream's charged payload bytes. Allow extra room for
interpreter overhead, allocator pools, asynchronous work and callback scratch
space such as a GPU reduction temporary. The runner schedules no transfers or
synchronization. Select the backend device and execution stream in caller code.
Use the session's `device_of` hook to verify placement. Arrays reporting
integer `.nbytes` are checked against declarations. For opaque values without
that attribute, sizes are trusted. Use independent storage and avoid reentering
the session from callbacks. A retained exception traceback can keep callback
arguments alive even after their handles have been released.

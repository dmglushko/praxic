# praxic-resident

Keep intermediate Python objects in memory across calls in one process.
Requires Python 3.11 or newer and only the standard library at runtime.
The package includes no command-line tools, execution engine or GUI.

From the root of the full Praxic checkout or unpacked full source distribution,
run `python -m pip install ./packages/resident`. To install a standalone source
archive or wheel, pass its path to `python -m pip install`.

```python
from praxic_resident import ResidentSession

with ResidentSession({"cpu": "1M"}) as session:
    data = bytearray(b"abc")
    source = session.put(data, nbytes=len)
    assert session.get(source) is data
    result = session.call(bytearray.upper, source, nbytes=len)
    assert session.get(result) == b"ABC"
```

For GPU objects, add a budget such as `"cuda:0": "4G"` and pass
`device="cuda:0"` when storing the object. Your code supplies the GPU library
and handles transfers. The session keeps references and accounts for declared
sizes or each object's `.nbytes`. Budgets do not limit allocator usage.
Use one thread per session. Closing the session invalidates its handles.

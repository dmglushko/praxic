# Praxic Cache

Run a program once, then reuse the outputs whenever the program and inputs
match. This package runs on Linux and WSL with Python 3.11 or newer. Install
from the repository root with `python -m pip install ./packages/cache`.

```python
from praxic_cache import Cache, Stage

sort = Stage.from_cli("sort", binary="sort", input_flags={"source": ""},
                      output_flags={"out": "--output"}, output_specs={"out": ".txt"})
result = Cache().run(sort, inputs={"source": "data.txt"}, env={"LC_ALL": "C"})
print(result.path, result.cached)
```

The `praxic-cache` command provides `exec`, `hash`, `cache`, `config`,
`module`, `conformance`, `catalog` and `exchange`. Use `praxic-cache config show` to see
where defaults came from. The package can run individual modules.
Composing full experiments needs the runner.
The full [Praxic](https://github.com/dmglushko/praxic) runner reads and
writes the same cache.

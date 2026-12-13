# Measure variance on a CUDA device

[The CuPy example](../examples/resident_gpu.py) checks the variance of a
uniform grid without saving samples or copying them back to the CPU. Use an
environment with a working CUDA device and a compatible CuPy installation.
CuPy is optional and supplied by the caller.

From the checkout with the full package's dependencies installed, run

```sh
PYTHONPATH=src python examples/resident_gpu.py
PYTHONPATH=src python -m pytest -q tests/test_resident_gpu.py
```

With the standalone `praxic-resident` package installed, omit `PYTHONPATH=src`.
The example tries `praxic_resident` first and falls back to `praxic.resident`.
The tests skip when CuPy or a CUDA device is unavailable.

## What the result checks

For $N = 2^{19}$ equal bins on $[0,1]$, midpoint $x_i = (i+1/2)/N$
has index $i = 0,\ldots,N-1$. The mean is exactly $1/2$. The population
variance of these discrete samples is

$$
\frac{1}{N}\sum_{i=0}^{N-1}(x_i-1/2)^2 = \frac{1-N^{-2}}{12}.
$$

CuPy generates the indices, centers and scales them in place, squares
the deviations in place and takes their mean. Only the final scalar crosses
to the host via `.item()`, which waits for the result. The script compares
it with the formula at relative tolerance $10^{-13}$ and raises an error
on mismatch. Expect about `0.0833333333330302` and `peak_bytes=4194312`.

## Buffer ownership and limits

The caller selects the current CUDA device and stream. The session checks
the device label of each result. Both in-place calls return the original
array, so all three vector handles see the same changing data. The original
indices are lost. A distinct view could be charged separately.

The session charges 4 MiB for one float64 vector and 8 bytes for the
result. Declaring both sizes up front lets it refuse either allocation
before calling CuPy. The budget covers only objects tracked by the session.
CuPy controls allocations, reduction workspace, and pool caching. CUDA
context memory and any references retained by the caller are outside that
limit. Releasing the handles drops the session's references. The allocator
may keep freed blocks for reuse.

The pipeline writes no intermediate data. CuPy may cache compiled kernels
on disk independently of Praxic. See [resident sessions](resident.md)
for more on budgets and object lifetimes.

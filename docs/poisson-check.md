# Check a saved screened-slab table

Use an independently obtained `poisson-p2-v1` table ID. In a trusted checkout,
with NumPy and h5py installed in the reviewing interpreter, run

```sh
python -B -m praxic_evidence.poisson_check --root /path/to/project "$TABLE_ID"
```

With Praxic installed, use `python -I -B -m` to isolate imports from the current
directory. The project needs only its saved `.praxic/records.db` and `.praxic/blobs`.
The command rebuilds the table through `tables.read`, then checks all five
runs with HDF5 enabled. Success prints one strict JSON object with per-mesh
errors, integer ceilings, gate decisions, residuals and reader versions.
Missing evidence, a mismatch or a missing numerical dependency gives a
nonzero exit. No scheduler, Poisson checkout, worker or project write access is needed.

## Check one recorded branch

```python
from praxic_evidence import dispatch
from praxic_evidence.poisson_check import check
from praxic_evidence.store import Store

store = Store("/path/to/project")
report = dispatch.inspect_run(store, run_id)
summary = check(store, report, degree=2)
deep = check(store, report, degree=2, hdf5=True)
```

Use degree 1 for the P1 branch of a two-degree run. A read-only
`praxic_evidence.graph.View` can replace the store. A consistent record with
`passes=0` is a valid result. The API raises `store.Error` for invalid evidence.
All returned measurements are strings or integers.

The `poisson-p2-v1` projection runs the standard-library check each time it
reconstructs the table. For a four-mesh graph, pass the original report with
`branch="m0_"` through `branch="m3_"`. Each check matches the original
scheduled step IDs and the single shared case. The [full campaign audit](../examples/engines/README.md)
can run the HDF5 checks on every branch, including cache hits.

## Trust boundary

**Default review trusts the native JSON totals.** The standard-library checker
follows the producer requests, including cache hits, and checks successful
execution, input bindings, case, material, assembly, solver, full measured
volume and exact-reference settings. It counts vertices and tetrahedra in
the original ASCII Gmsh 2.2 file and reconstructs the free and constrained
degrees of freedom and matrix nonzero count. P2 adds one value per unique
edge. It streams each HDF5 file through the digest check, retaining only its
eight-byte signature.

Each reported relative error must be the exact `repr` of the binary64 error
norm divided by its own positive reference norm. The checker also tests the
screened energy identity and the reference relation between the gradient
seminorm and $L^2$. The gate is inclusive. Given the exact decimal string
$r$ for relative $L^2$, the recorded decision must equal
$\lceil 10^9 r\rceil \le 1000\,\mathrm{limit\_ppm}$ and agree with the worker's
binary64 comparison. A later scientific claim may use a strict inequality.

**HDF5 review checks the recorded discrete model.** It uses trusted local
NumPy, h5py and HDF5 libraries. It verifies one HDF5 file at a time into a
private temporary file before opening it with h5py. Allow temporary storage
for the largest HDF5 file and memory for the mesh, arrays and calculations.
The checker validates schema, type and shape before reading arrays. It
rejects indirect links, virtual datasets, external storage and filters. It never imports archived
packages or runs saved executables. Use a trusted Python environment and
native library search path. These checks do not sandbox the native parsers.

The v1 model is the single $4\times2\times2$ oxide slab with permittivity
3.9, screening length 1.5, no charges, end potentials 0 and 1 and zero
lateral flux. The reference is $u(x)=\sinh(x/1.5)/\sinh(4/1.5)$. Other
models or file layouts require a different checker. The numerical review
matches mesh and boundary data, reassembles the sparse matrix and load,
checks convergence, verifies the full solution against free and prescribed
values and recomputes the relative residual. The P1 file format can omit
the degree attribute. P2 must explicitly declare degree 2.

Independent Lagrange interpolation and symmetric tetrahedral quadrature
(14 points for P1, 24 for P2) reproduce the six per-element squared
contributions. These are the $L^2$, gradient and screened energy quantities
for the error and the reference. The checker also compares local densities
and vertex errors. If $N$ and $D$ are the exact rational sums of the two
stored binary64 $L^2$ arrays, $\lceil 10^9\sqrt{N/D}\rceil$ must equal the
reported decimal ceiling. A discrepancy in ceiling or decision fails with
`threshold_rounding`, even if rounding alone could explain it.

| Numerical comparison | Allowance |
| --- | --- |
| Norm totals, reference squares, mesh statistics | $10^{-12}$ relative |
| Per-element error squares | $10^{-8}$ relative plus $10^{-20}$ times the local reference square |
| Matrix and load entries | $10^{-12}$ absolute plus $10^{-12}$ relative |
| Relative residual | Both values at most $10^{-12}$ and within $10^{-14}$ of each other |
| Vertex errors | $10^{-14}$ absolute plus $10^{-12}$ relative |
| Solution scatter, reported strings, ceilings and decisions | Exact |

These tolerances are specific to this experiment. A consistent export cannot
authenticate who produced it, rule out a coordinated replacement of all
evidence, certify quadrature bias or prove an upper bound on continuous
error. Pin the table ID outside the store.

## Tests

From a trusted checkout run `python3 -B -m unittest discover -s tests -p test_poisson_check.py`.
Set `PRAXIC_POISSON_HANDOFF` to a saved project containing one measurement
table to include the five-mesh CLI and binary tampering tests. These need
the numerical dependencies. The optional tests modify only in-memory copies.

The handoff must come from the local runner. Studies recorded under the
retired workflow managers, including the saved manager matrix, are checked
by Praxic revision d50d0d5.

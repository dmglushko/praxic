# Spack identity for the Poisson solver

Use the [preparation script](../../examples/instruments/spack/prepare.py) once
on the trusted reference system. The [collector](../../praxic_evidence/instruments/spack.py)
can then check the resulting manifest on a worker with Python 3.11+, Praxic
and glibc's `/usr/bin/ld.so`. The worker needs neither Spack nor network access.

## Prepare the manifest

From a Praxic checkout, use a fresh directory and the absolute path to the
PETSc-enabled solver. Preparation needs Ubuntu's `dpkg-query`, Git, GCC,
`taskset`, Python with `venv` and pip, and access to GitHub and PyPI.
**Preparation executes a private copy of the solver once with `--help`.**

```bash
solver=/path/to/build/poisson_reference_solve
work=$(mktemp -d)
python3 -B -m examples.instruments.spack.prepare "$work/spack" "$solver"
manifest="$work/spack/manifest.json"
```

The script pins the Git commits for Spack 1.2.3 and spack-packages
v2026.10.1 and installs the Clingo 5.8.0 wheel in a private environment.
It assigns private home, configuration, cache and temporary directories,
disables bootstrapping and limits Spack to two jobs. It discovers the compiler,
then runs `spack concretize` and `spack find -clv`. The system packages remain
in place. Keep `environment/spack.yaml`, `environment/spack.lock` and the
`probe/` trace for review. Only `manifest.json` needs to travel with the solver.

The script uses the resolved library files to query Debian package ownership
and versions. It requires the following provider layout. The versions below
were observed on Ubuntu 26.04, and the script derives them on each new host.

| Spack external | Version | Library stems matched to the Debian provider |
| --- | --- | --- |
| PETSc, real with MPI and HDF5 | 3.24.4 | `libpetsc_real` |
| Open MPI | 5.0.10 | `libmpi`, `libmpi_mpifh`, `libopen-pal` |
| OpenBLAS, pthreads | 0.3.32 | `libblas`, `liblapack`, `libopenblas` |
| HDF5, serial | 1.14.6 | `libhdf5_serial` |
| HDF5, MPI | 1.14.6 | `libhdf5_openmpi` |

These are **declarations**. Each external is a separate, non-buildable root
under `/usr`. Separate concretization permits both HDF5 builds. Spack fills
in architecture only, leaving unspecified variants open. Preparation checks
the DAG hashes against the original ordered Spack 1.2 leaf records. The
hashes identify the declarations. They establish neither how Ubuntu built those files
nor the dependency edges between packages. The lock retains the exact Debian
binary package, revision and library names in each external's extra attributes.

## Check a worker

Run this in the intended execution environment before a reuse decision or
launch. Supply a trusted, bound manifest. A bare Spack lock lacks file evidence.

```bash
python3 -B - "$manifest" "$solver" <<'PY'
import sys
from pathlib import Path
from praxic_evidence.instruments.spack import collect

record = collect(Path(sys.argv[1]), Path(sys.argv[2]))
print(record["version"], record["spec_digest"], record["applicable"])
for package in record["packages"]:
    print(package["spec"], package["dag_hash"], package["libraries"])
PY
```

- `observed` contains a fresh SHA-256 of the executable and the real paths and
  SHA-256 digests of the files selected by `ld.so --list`, including the loader
  and transitive dependencies. The kernel's virtual DSO has no backing file.
  The worker does not call solver main. A byte-identical staged copy can lack
  execute permission as long as it resolves the same libraries.
- `help_probe` records what glibc reported initializing during the **setup**
  invocation with `LD_DEBUG=libs`, one CPU and single-threaded BLAS. The worker
  checks the listed paths and hashes the additional files under `/usr/lib`.
  This trial resolved 100 startup files. The probe confirmed all 100 and
  initialized 21 additional files, including hwloc and UCX plugins.
- `lock_digest` hashes the embedded Spack lock as canonical JSON.
  `spec_digest` hashes the canonical manifest excluding its own digest field.
  It covers both the declarations and file evidence. Include it in a workflow
  step's `conditions` when software changes should invalidate reuse. Preserve
  the full record for inspection. Praxic remains responsible for cache decisions.

The collector raises `ValueError` on missing, inconsistent or changed evidence
and rejects nonempty `LD_*` or `GLIBC_TUNABLES` overrides. It supports the
example's v6 lock with v5 external specs and explicit `praxic_sonames` mappings.
It checks structural consistency and trusts the manifest producer. The digest
has no signature. Pin it independently if the manifest could be replaced.

The observations apply at collection time. A later solve can select different
plugins, read configuration, dispatch different CPU kernels or race a file
change. The probe cannot establish everything loaded by a particular solve,
which functions ran, the numerical result or the validity of scientific reuse.

## Verify

The offline tests use a small [glibc lock](../../examples/instruments/spack/glibc.lock)
from Spack and local ELF files. With a C compiler they also replace a private
library in place and check for a changed Praxic cache key. Set both variables
to include the Poisson checks and a fresh single-CPU `--help` trace.

```bash
PRAXIC_SPACK_MANIFEST="$manifest" PRAXIC_SPACK_EXECUTABLE="$solver" \
  python3 -B -m unittest discover -s tests -p test_instrument_spack.py -v
```

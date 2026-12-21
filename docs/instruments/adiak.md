# Observe one native executable with Adiak

The optional [probe](../../examples/instruments/adiak/probe.c) runs inside a trusted,
dynamically linked glibc Linux process. At normal exit it asks
[LLNL Adiak](https://software.llnl.gov/Adiak/ApplicationAPI.html) for the version,
hostname, executable path and loaded library names. It reads them through the
[Adiak tool API](https://software.llnl.gov/Adiak/ToolAPI.html) and hashes files
before the process exits. No solver source changes or Python dependencies are needed.

## Build and test locally

Use a private prefix without whitespace, `:` or `$`. The
[installer](../../examples/instruments/adiak/install.sh) needs Bash, curl, tar,
GNU coreutils, CMake 3.20+, Ninja, C and C++ compilers and Nettle development
files (`nettle-dev` on Ubuntu). It verifies pinned source archives for
[Adiak 0.5.0](https://github.com/LLNL/Adiak/releases/tag/v0.5.0) and its BLT
submodule, runs upstream CTest and links serial Adiak privately into the probe.
The first build needs network access. Verified archives remain in `$prefix/downloads`.

Run from the Praxic checkout.

```bash
prefix="$HOME/.cache/praxic/fieldtrial/adiak"
examples/instruments/adiak/install.sh "$prefix"
export PRAXIC_ADIAK_PROBE="$prefix/lib/libpraxic_adiak.so"
python3 -B -m unittest discover -s tests -p test_instrument_adiak.py -v
```

For the optional Poisson check, set `PRAXIC_ADIAK_SOLVER` to an absolute
`poisson_reference_solve` path and `PRAXIC_ADIAK_PROBLEM` to a small, assembled
screened-slab HDF5 problem. Rerun the test command. It performs two single-process
direct solves in a temporary directory, compares the HDF5 bytes, checks that the
input stayed unchanged and independently verifies the captured SHA-256 digests,
including PETSc, MPI and HDF5. Set `PRAXIC_ADIAK_MPIEXEC` to an absolute
`mpiexec` path to also check an explicitly launched local rank. The fixture
and solver stay outside this repository.

The collector refuses snapshots over 4 MiB before decoding JSON. This
bounds the memory needed for metadata produced by the instrument.

## Use on the worker

Pass the overrides only to the final executable. Use a fresh path in a private
directory on a filesystem that supports hard links. For a minimal smoke test,
run the following with the probe variable set as above.

```python
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

from praxic_evidence.instruments.adiak import collect, environment

probe = Path(os.environ["PRAXIC_ADIAK_PROBE"])
exe = Path("/bin/true").resolve()
with exe.open("rb") as stream:
    expected = hashlib.file_digest(stream, "sha256").hexdigest()
with tempfile.TemporaryDirectory() as work:
    output = Path(work) / "adiak.json"
    env = {"HOME": work, "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    env.update(environment(output, probe))
    with subprocess.Popen([exe], cwd=work, env=env) as process:
        status = process.wait()
    report = collect(output)
    if report["pid"] != process.pid or report["executable_digest"] != expected:
        raise RuntimeError("Observation does not match the launched executable")
    print(status, report["version"], report["library_digests"])
```

`environment()` returns just `LD_PRELOAD` and `PRAXIC_ADIAK_OUTPUT`. It leaves the
Python environment unchanged. The probe requires the sole preload slot. If a
Python launcher calls `os.execve`, merge the overrides into that call's environment.
For one MPI rank use `mpiexec -n 1 /usr/bin/env LD_PRELOAD=... PRAXIC_ADIAK_OUTPUT=... solver ...`.
The observed PID then belongs to the rank. Keep the launcher environment clean.
The probe makes no MPI calls, clears its overrides before `main` and ignores
inherited exit handlers in forked children. Each observed rank needs its own
output path. This API never aggregates ranks.

## Interpret the record

- `collect()` returns a JSON-safe `praxic.adiak.v1` dictionary. It includes
  `version`, `hostname`, `pid`, `executable`, `executable_digest`, `probe`,
  `sample_phase` (`atexit`) and `digest_algorithm` (`sha256`).
- `libraries` contains sorted loader names, including the probe and its dependencies.
  `library_digests` maps each file-backed name to lowercase SHA-256 hex. The kernel
  `vdso` has no backing file and is listed separately by name, or null if absent.
  The executable is hashed via `/proc/self/exe`. Each library file must match
  its mapped device and inode in `/proc/self/maps`. The probe checks file size,
  mtime and ctime across each read. Collection never reopens those paths.
- This snapshot misses libraries already unloaded, other loader namespaces and
  other processes. It cannot establish which functions ran, the bytes in memory
  or whether a file changed in place before hashing. Hashing adds work to exit.
  Keep the command status and timing separate from these observations. A failed
  command can still exit normally and produce a record.
- `AdiakError` signals missing, malformed, oversized (over 4 MiB), conflicting
  or incomplete observations, including changed or unreadable mappings.
  Static binaries, secure execution, `_exit`, crashes and signals can bypass the
  probe. An application exporting its own Adiak state is rejected. Publication
  never replaces an existing path. Treat reports as worker observations in a
  trusted directory and check the producer before attaching them to a result.

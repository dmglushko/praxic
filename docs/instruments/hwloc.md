# Observe CPU binding and topology

Call `collect()` **inside the worker thread, after placement and before starting
the workload timer**. A coordinator's affinity can differ from the worker's.
Collect again after a rebind. The instrument never assigns CPUs or makes a reuse
or comparison decision.

Use Linux, Python 3.11+ and a shared hwloc 2.x library from 2.5 onwards
(`libhwloc.so.15` or `libhwloc.so`, e.g. Ubuntu's `libhwloc15`). The module
loads the library through `ctypes` on first use. There are no Python package,
header or command-line tool dependencies. The
[`HWLOC_TOPOLOGY_FLAG_DONT_CHANGE_BINDING` flag](https://github.com/open-mpi/hwloc/blob/hwloc-2.5.0/include/hwloc.h#L2018-L2031)
prevents discovery from temporarily moving the worker.

```python
from praxic_evidence.instruments.hwloc import collect

observation = collect()
print(observation["affinity"], observation["topology_digest"])
```

## Read the record

- `version` is the library release string reported by hwloc. Its API version
  can differ.
- `affinity` contains sorted Linux OS CPU numbers from `hwloc_get_cpubind` with
  `HWLOC_CPUBIND_THREAD`. Both Linux `sched_getaffinity(0)` readings around
  discovery must match. This samples the CPUs eligible to run that thread.
  It cannot establish which CPU executed each instruction, how other threads
  were bound, or whether the binding persisted through the run.
- `locality.cores` gives the full sibling CPU sets of cores intersecting the
  mask. `locality.numa_nodes` lists intersecting NUMA node OS indexes. This
  describes hardware proximity only. Memory policy and page placement are
  unobserved. `cpu_model` is null for a mixed or incompletely identified mask.
- `topology` contains schema 1, architecture, visible online CPUs, CPU model
  groups, package and core CPU sets, NUMA nodes and cache sharing and sizes.
  Missing levels give empty lists. `HWLOC_TOPOLOGY_FLAG_INCLUDE_DISALLOWED`
  requests even CPUs outside the worker's allocation. A VM or container may
  still hide hardware. Never use `topology.cpus` as permission to run on a CPU.
- `topology_digest` is the lowercase SHA-256 of `store.canonical(observation["topology"])`.
  The placement, library release, hostname, serials, hwloc object IDs, clocks
  and memory totals are excluded. CPU and NUMA OS numbering matters. Compare
  `affinity` separately when placement matters. A matching digest covers only
  these recorded fields and does not guarantee equivalent performance.

`praxic_evidence.store.Error` has code `hwloc_unavailable` for unsupported
platforms, missing libraries or incompatible APIs, and `hwloc_failed` for
discovery, binding or export failures. Both mean the observation is missing.
Unset `HWLOC_XMLFILE`, `HWLOC_SYNTHETIC`, `HWLOC_FSROOT` and `HWLOC_CPUID_PATH`
to avoid redirecting discovery. Leave `HWLOC_DONT_ADD_VERSION_INFO` unset so
hwloc supplies its release string. The collector requires a local Linux
topology and never substitutes the requested mask.

## Reproduce and measure

Run from the checkout. The tests use `taskset` if installed, choose CPUs from
the current allowed set and check that one- and two-CPU masks give the same
topology. Tests requiring a second CPU skip on a single-CPU allocation.

```sh
python3 -B -S -m unittest discover -s tests -p test_instrument_hwloc.py -v
```

The following example uses CPUs 11 and 2,7. Substitute allowed OS CPU numbers
from `taskset -pc $$`. Each call discovers a fresh topology and parses its
in-memory XML export. On a shared 16-CPU WSL2 worker with Python 3.11.18 and
hwloc 2.13.0, one run pinned to CPU 11 took about 8 ms on the first call and
6 ms median for the next 25 calls. The canonical record was 1,561 bytes.
Cost varies with system size, load and hwloc build.

```sh
for mask in 11 2,7; do
    taskset -c "$mask" python3 -B -S - <<'PY'
import statistics
import time
from praxic_evidence.instruments.hwloc import collect
from praxic_evidence.store import canonical

elapsed = []
for _ in range(26):
    start = time.perf_counter_ns()
    record = collect()
    elapsed.append((time.perf_counter_ns() - start) / 1e6)
print(record["version"], record["affinity"], record["locality"], record["topology_digest"])
print("first ms", elapsed[0], "median ms", statistics.median(elapsed[1:]))
print("bytes", len(canonical(record)))
PY
done
```

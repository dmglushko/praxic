# Check an installation

Run the check in the Python environment and, on a cluster, inside the job
where you plan to use Praxic.

```sh
praxic doctor
praxic doctor --cache-dir ./scratch/cache --json
```

The check does not install packages, contact a network service, start a GUI,
submit a job, allocate GPU memory or create a cache. Missing optional features
are informational. A completed check exits with code zero.

For the same report in Python, use

```python
from praxic.doctor import diagnose

report = diagnose(cache_dir="./scratch/cache")
print(report["cpu"]["count"], report["memory"]["effective_bytes"])
```

## Reading the report

- `python` is the interpreter version. Each entry in `packages` has a
  distribution version and a `launchable` flag. This flag checks module
  discovery, including QtWidgets for PySide6-Essentials. Native libraries,
  display access and successful startup remain untested. A source checkout
  can be discoverable without installed version metadata.
- `cpu.count` follows process affinity and falls back to the system CPU count.
  `memory.physical_bytes` comes from Linux MemTotal. `cgroup_limit_bytes` is
  the smallest detected finite cgroup v2 limit before runner headroom.
  `effective_bytes` is the smaller known capacity, independent of current use.
- `gpus` reports a status, count and device details. CUDA visibility takes
  precedence over Slurm step IDs, job IDs and the per-node count. A count
  alone gives no model information. An explicit empty selection is
  `disabled`. A `visible` selection can come from the environment even if the
  driver is unavailable. The optional NVIDIA inventory query has a one-second
  timeout. Without a selection, an empty inventory gives `none` and an
  unavailable inventory gives `unknown`. A Slurm job without visibility
  information also gives `unknown`. Device details include model and total
  memory in bytes when identifiable. No device IDs are included.
- `cache` checks the supplied directory, then `PRAXIC_CACHE_DIR` or
  `.praxic_cache` by default. For a missing directory, writable access and
  free space refer to the nearest existing parent. An available directory
  still needs a valid cache layout before use. The check never tests a write.
- `tools` records whether Bubblewrap and Slurm commands are on the search
  path. It does not execute them or check scheduler access.

Unknown measurements and versions appear as JSON `null`. The report omits
hostnames, user names, paths, raw environment values and hardware identifiers.

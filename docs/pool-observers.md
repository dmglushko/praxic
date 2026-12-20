# Record software and topology in a worker pool

Each [pool task](pools.md) accepts the same `probes` as a graph stage.
Set `policy.record` for the whole pool, then put the paths on the tasks
that need them. The worker reads these absolute paths after selecting
the task's CPUs and before deciding whether to reuse a result. The
submission host only checks the path syntax.

For example, a solver task in a JSON pool plan can include these fields.
Substitute paths available to the allocated worker.

```json
{
  "id": "first",
  "step": {
    "name": "solve",
    "argv": ["/work/build/solver"],
    "outputs": ["answer"]
  },
  "probes": {
    "libraries": {"libblas.so.3": "/usr/lib/x86_64-linux-gnu/libblas.so.3"},
    "spack": ["/work/spack/manifest.json", "/work/build/solver"]
  }
}
```

In Python, pass the same mapping as `Task(..., probes=...)`. A task from
an expansion can declare its own probes. Each new claim, including a retry
or cache hit, gets a fresh reading. While a matching producer is running,
the worker remembers the match for the waiting task's CPU and device
assignment. It can keep polling a producer in another pool without reading
the probe paths each time. It checks again before accepting the result or
launching after a failed producer. Use a [policy](policies.md) such as

```json
{
  "record": ["affinity", "hwloc", "libraries", "spack"],
  "reuse": {
    "solve": {
      "mode": "content",
      "match": ["libraries.libblas.so.3", "spack.spec_digest", "hwloc.topology_digest"]
    }
  }
}
```

* `libraries` hashes the bytes at each named path. It is enabled by
  default. Select the files relevant to the calculation, including any
  backend or plugins. A fingerprint alone cannot show which code ran.
* `spack` takes a [bound manifest and ELF executable](instruments/spack.md).
  The worker checks the executable and current glibc resolution against
  that manifest. Each claim records the verified file identities and the
  lock digest. The queue stores the canonical lock once per digest. During
  publication, Praxic copies the lock into the evidence store and lists its
  digest in the manager run's `spack_locks`. A handoff checks these files
  even if the submitting host never had the original worker paths.
  Use revision `16483b7` to inspect experimental Spack receipts that
  embedded the full lock in each event. This change leaves those stores intact.
  When the binary is a declared pool runtime, its digest must also agree
  with the frozen program. For a wrapper, supply the solver path and
  declare how the wrapper invokes it. Some Open MPI builds need `HOME`
  even on one host. A staged wrapper can set it to the private working
  directory before starting the solver.
* `hwloc` needs [libhwloc](instruments/hwloc.md) on the allocation. It
  observes the task's CPU mask, core siblings and NUMA nodes. Include
  `hwloc.affinity` in `match` if placement must agree as well as topology.

For a [multi-node step](pool-multinode.md) the allocation worker records
the observations used to look up the request. Each launched rank also
probes its own host and CPU mask. A missing required rank observation or
a mismatch on a matched node property prevents a successful result. A cache
hit launches no ranks and preserves the producer's rank evidence.

An unreadable library, stale Spack binding or unavailable requested hwloc
probe fails that task with `probe_error` before a command or cache hit.
An omitted library or Spack probe leaves the corresponding fact absent.
Missing required facts disable content reuse and produce a recorded miss
for a read-only request.

In a published node, `allocation` contains the requesting task's
observations and `facts` contains the original producer's. This distinction
matters when a fact is recorded but omitted from `match`. Offline inspection
reconstructs the policy decision, topology digest and locality, and Spack
manifest and package evidence from the saved data. It never opens the
worker paths or queries hardware. A worker can observe a file that changes
after the probe. Keep runtime installations stable during a run.

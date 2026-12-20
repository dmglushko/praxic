# Named results and cache refreshes in worker pools

Use `content` for ordinary reuse. Use a name when the scientific question
deliberately refers to a particular result, such as a fixed calibration.
A name can return a result made with different inputs, code, arguments,
hardware or software. The name belongs to one study. Every task using that
name shares the same slot, including tasks added by a branch decision.

Set the rules on **step names** in the [pool plan](pools.md). For example,
the following policy fills the study's `reference-v1` slot if it is empty.
The analysis uses its ordinary computation key.

```json
{
  "policy": {
    "reuse": {
      "calibrate": {"mode": "named", "cache_name": "reference-v1"},
      "analyse": {"mode": "content"}
    }
  }
}
```

| Rule | Behavior on a new submission |
| --- | --- |
| `named` with `cache_name` | Use the verified named producer. On a miss, run the command and bind a successful result. |
| `read_only` with `cache_name` | Require an existing named result. A miss fails the task without launching its command. |
| `refresh` with `refresh_reason` | Run again and publish a new binding for the computation key. |
| `refresh` with both fields | Run again and publish a new binding under that name, even when the computation key changed. |

Choose a nonempty name and give a nonempty reason for each refresh.
For example, replace the rule for the calibration step and use a new run ID.

```python
from praxic_evidence.policy import Policy

policy = Policy(reuse={
    "calibrate": {
        "mode": "refresh",
        "cache_name": "reference-v1",
        "refresh_reason": "Recalibrated after replacing the sensor",
    },
    "analyse": {"mode": "content"},
})
```

The [ordered workflow](workflows.md) and native pools can use the same
named results within a study. The fixed local file graph uses its own
per-node cache scope and accepts only `fresh`, `content` and unnamed
`read_only` rules. A [comparison table](comparison-table.md) can follow a
named hit back to an ordered workflow. It records the original step and
worker. The requesting pool's placement only describes the request.

## Check what was reused

The output filenames must match. A [policy](policies.md) may also require
observations to match, such as `"match": ["libraries.libblas.so.3"]`.
A different output contract or a missing or different required observation
on the producer gives `cache_incompatible`. Missing observations on the
requesting worker disable publication and reuse. For `read_only` they
produce `missing_observations`. When the worker must run with caching off,
the request omits the cache name and refresh reason. The decision still
records the configured rule.

Inspect the published node's `key` and `producer_key`. The first identifies
the requested computation and the second identifies the one that ran.
`drift` lists the identity fields that differ. A hit links to the original
execution, has no new elapsed time and reports the original worker's facts.
With the default upstream identity policy, a downstream step uses the key
of the computation that actually produced its inputs.

If a retry stops before launch, the earlier executions remain in the
attempt history. The step has no execution or result for that retry. A
failed probe leaves no new request either. The [manual retry rules](pools.md#reuse-and-failures)
describe how the pool preserves an unresolved execution when a lookup fails.

## Preserve competing results

Preparation freezes each reusable candidate and its output bytes. Content
refreshes use the same candidate checks as content reads. The pool considers
native producers for matching commands and possible dynamic branches, with
matching executables and staged code. Ordered workflow bindings are available
only by name. For a candidate used only by refresh rules, the prior binding
ID suffices. A refresh can replace a result whose old outputs are unavailable.

By default preparation stages all matching candidates. To limit copying,
list the desired computation digests or named slots such as
`"name:calibration"` in `cache_slots`. An empty list excludes all imported hits.
Refreshes still remember the previous binding ID to detect a competing
publication.
Collection, publication and inspection verify the outputs used by a hit.
Unused cache candidates do not count as evidence for the run.

Reopening the same submission keeps its original snapshot. Inside a pool,
writers to one slot take turns. Each refresh launches its own command.
After a successful refresh, later requests can use its result. A failed
command or failed branch decision leaves the previous binding in place.

Publication checks whether the study still has the exact binding the pool
intended to replace. A successful update links the new binding to the old
one through `supersedes` and records the reason. If another submission won
the race, the later publication preserves its producer for its own followers
and leaves the study binding intact. Check `binding_scope` in the published
node for `study` or `pool`. Replaying an older receipt cannot move the head.

An overlapping submission can still cite a pool-scoped producer through
an explicit shared claim. Both submissions must belong to the same study
and opt into the same sharing directory. Verification checks the original
task and attempt token. The result remains outside ordinary study lookups.

## Wait for a producer in another submission

A follower never needs the producer's submitter, `pool recover` or
`pool sync` to stop waiting. A waiting follower worker checks the producer
queue at most once per `min(0.25, lease_seconds / 4)` seconds, using its own
pool's lease. Its CPUs stay free for other ready tasks. The follower
needs write access to the producer queue, because the producer journal
remains the only authority over the shared claim.

While it waits, a follower can commit a complete result left by a dead
producer or mark its worker lost. It never cancels a foreign Slurm step.
Only the producer or a peer on its own queue handles step cleanup.
A follower fences a producer worker only if its process is gone on the
same host or its heartbeats stop for the producer's `lease_seconds` on
the follower's clock.
A live producer worker keeps its claim however long its command runs.

| Producer state | Follower behaviour |
| --- | --- |
| Ticket written, writer died before linking its start | The fencing event takes the ticket's position. The follower writes its own ticket and runs the command. |
| Command running, worker lost | A `repeatable` task returns to `ready` and the follower runs it. Otherwise the producer task is `unknown_outcome` and the follower records `shared_unknown_outcome` without launching. |
| Command succeeded, decision pending or running | The follower waits for the current claim, a compatible active worker or a queued replacement. If none appears within one producer lease, it runs the command only when both tasks are `repeatable`. Otherwise it records `shared_unknown_outcome`. |
| Command succeeded, decision failed or was cancelled | A new execution requires both tasks to be `repeatable`. Otherwise the follower records `shared_unknown_outcome`. |
| Producer queue removed or replaced by a different submission before reuse | The follower can skip the old ticket only when the ticket and the follower both declare the work `repeatable`. Otherwise it records `shared_unknown_outcome` without executing the command. |

Each pending decision gets a separate grace period. A draining worker
can finish its own claim but cannot take a new decision. An active worker
must meet the decision's host, node count and memory requirements.

Keep a producer queue until its followers have accepted their hits. Before
releasing downstream work, each follower retains the producer journal,
diagnostics and captured outputs needed to publish a partial run. Successive
hits append just the new events. Publication groups hits by producer and
checks them against the latest retained prefix. If two queues supply
results to each other, publication orders individual tasks by dependency
and commits one run per participating queue in a single transaction.
After taking the study lock, the follower checks for producers that
published while it copied their files and reuses their receipts.
The retained prefix can include unrelated outputs that finished earlier
in the same producer queue. Use ordinary
published cache hits when transporting that evidence would cost more than
waiting for publication. Removing the producer queue after acceptance does
not prevent the follower from publishing.

Partial runs list only successful steps. Archives also retain the streams
and output files of other attempts needed to verify the journal. When a
comparison follows a hit, it can use any intact snapshot that proves the
same execution, even if another snapshot of that queue is damaged.

A follower checks the plan before extending a cached journal. A new
submission at the old path cannot take ownership of the old ticket.
A missing plan counts as queue removal, even if cleanup has left the
directory in place. A damaged plan or missing evidence in a queue with
its original plan remains an error.

For a replacement to count, it must have a job ID, be able to run the
decision and have no previous worker or cancellation request. The
producer's `submit --follow` or `sync` refreshes the ledger when Slurm
confirms a pending job. A follower measures time since the last change
on its own clock. It stops relying on a stale job after two leases or
the class's `queue_delay` plus one lease, whichever is longer. Poll more
frequently than that when a producer may wait in the queue.

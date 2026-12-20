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
`read_only` rules. Comparing worker placements requires a producer with
a manager receipt.

## Check what was reused

The output filenames must match. A [policy](policies.md) may also require
observations to match, such as `"match": ["libraries.libblas.so.3"]`.
A different output contract or a missing or different required observation
on the producer gives `cache_incompatible`. Missing observations on the
requesting worker disable publication and reuse. For `read_only` they
produce `missing_observations`.

Inspect the published node's `key` and `producer_key`. The first identifies
the requested computation and the second identifies the one that ran.
`drift` lists the identity fields that differ. A hit links to the original
execution, has no new elapsed time and reports the original worker's facts.
With the default upstream identity policy, a downstream step uses the key
of the computation that actually produced its inputs.

## Preserve competing results

Preparation freezes each reusable candidate and its output bytes. For a
slot used only by refresh rules, the prior binding ID suffices. A refresh
can replace a result whose old outputs are unavailable. Reopening the same
submission keeps its original snapshot. Inside a pool, writers to one slot
take turns. Each refresh launches its own command.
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

# How selected workflows keep their branch indices

For a local [typed workflow](workflows.md), Praxic can plan a selected or
branch-limited run directly from its sweeps. It checks the requested labels
against each complete sweep, keeps matching options in declaration order,
and stops at the branch limit. Cache probes use the same order and limit.

For example, consider three windows and two methods in this order.

```json
{"window": [1, 5, 9], "method": ["mean", "median"]}
```

Selecting `median` yields indices 1, 3 and 5. A limit of two keeps 1 and 3.
Window 5 has position 1 and median has position 1, so that point's index
is $1 \times 2 + 1 = 3$. The multiplier counts both original methods.
Replay also checks the original labels and values, including options that
selection skipped.

Planning stores the sweep options and one path per retained branch. A broad
selection can still require substantial memory. The shortcut applies only
to the built-in `Workflow` with the standard `RunContext`. Wrappers, subclasses,
custom contexts and pool jobs retain their existing discovery behavior.
See [Inspect sweep points](workflow-selection.md) for CLI examples.

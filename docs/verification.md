# Local release checks

The implementation at `d0c021b` passed 149 tests on Linux with Python 3.14.4
and a temporary Lean 4.37.0 toolchain. From a clean Git archive, 147 passed
without Lean and the two real comparator tests skipped. Ruff checks and
formatting passed. [Contributing](../CONTRIBUTING.md) gives the commands.
The other Python versions in CI were not exercised locally.

A wheel built from the archive was installed in a fresh virtual environment
without dependencies. Outside the checkout, the installed CLI ran the static
flow, resumed it and reused both results under a new ID. Reading the last
file gave 32 mK. The equality claim traced back to the first execution, and
the first execution led forward to the claim.

## What a new agent could recover

Two agents separately used an installed CLI without the original conversation.
The first received example IDs. The second received only four project directories
containing their `.praxic` stores. No scripts, guides or expected answers
were supplied separately. Both inspected evidence without running jobs or
building proofs. All 303 files in the second exercise kept the same names,
sizes, modification times and SHA-256 digests.

| Project | Findings recovered from the records |
| --- | --- |
| [Calibration](../examples/calibration/demo.py) | A correction moved A's bound from 3 to 4, leaving the joint decision open. A second reference gave a bound of 2. B stayed supported. |
| Calibration copy | Removing the second reference's blob left the stored proof accepted. A's application and the joint decision became unknown. B and the row count remained supported. |
| [Solver comparison](../examples/solver/demo.py) | Ten pairs met the synthetic threshold. Reusing the first pair supported a recorded comparison only. The expanded target lacked both hard-case timings. |
| [Adaptive cooling](../examples/workflow/README.md) | The four observations were 64, 16, 4 and 2 mK. Replay shared all four producer executions and contributed no independent replication. |

The second review found that a complete record inventory could hide a missing
data file in the impact report. [D14](decisions.md#d14-report-missing-files-separately-from-missing-records)
records the fix. With the updated wheel, all 17 claims across the four stores
were traced to their declared code and found again by digest. The missing
file appeared on the relevant paths. These were synthetic handoffs. They
do not establish the performance of a particular solver or the completeness
of a researcher's private records.

## Recovery and trust

[Live process tests](../tests/test_flow_recovery.py) killed a coordinator
and a worker separately. The surviving worker published the original result.
The lost worker left the outcome unknown. Neither path launched another
copy. [Boundary tests](../tests/test_flow_boundaries.py) also cover a request
interrupted before submission, interruption after cache publication and a
wall-time refusal.

The [Lean checks](formal.md) exercised the real comparator and a later
change to a premise. The implication remained verified when the revised
uncertainty made case A's application unknown. Physical assumptions, the
trusted toolchain and the completeness of any external inventory remain
the reviewer's responsibility.

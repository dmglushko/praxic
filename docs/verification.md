# Local release checks

## Parallel execution and ordinary Lean projects

At `7790575`, the [offline suite](../CONTRIBUTING.md) on Linux with Python
3.14.4 ran 412 tests. 332 passed and 80 skipped. The [scheduler tests](../tests/test_dispatch_parallel.py)
covered overlapping stages, reuse, timeouts and recovery after interruption.
The [Lean project tests](../tests/test_lean_project.py) checked exports,
source edits and assumption support without invoking Lean.

This run used no Lean toolchain. It skipped real compilation and kernel
replay. See the [Lean project walkthrough](lean-projects.md#run-a-complete-example)
to exercise both with Lean 4.37.0.

## Workflow and scientific objects

The [Poisson report](evaluation.md) describes the actual calculations and
the mistake in an early error bound. The [handoff guide](handoff.md) uses
the same project interface on a smaller example.

- At `ede403a`, Python 3.14.4 with Lean 4.37.0 ran 415 tests. 329 passed
  and 86 optional tests skipped. Each skipped test also has a passing run
  from the instrumented checkout at `26af076`. That earlier integration
  run covered 405 distinct tests across the required interpreters. The
  counts overlap. They describe two source revisions.
- A wheel from a clean Git archive of `ede403a` installed offline into an
  empty environment. Outside the source tree it traced 673 records, replayed
  eight accepted proofs and found six still active. The installed CLI
  exported the corrected study. All 892 files matched the original, including
  the conclusion ID. Previewing either withdrawal left the conclusion live.
  Previewing both removed its support. The walkthrough also exercised a
  real withdrawal on a separate project.
- The Poisson checkout at `c71f6d0` passed 90 CTest cases, 18 C++ and
  72 Python. All six adapters completed all 16 instrument profiles. See
  [the portable measurements](evaluation.json) for the revisions used
  during each trial. The native runner used for comparison is pinned at
  `44ec91d8`.
- A second researcher received a mesh-selection project, conclusion ID and
  inventory digest. Independent replay agreed with the project-wide audit
  on all 28 submissions, including five rejections and two acceptances with
  superseded premises. Repeating five archived analyses with a different
  CPU placement reproduced all five output files byte for byte. The original
  963 records and 288 blobs remained unchanged. This project extends the
  earlier accuracy study, so the two proof inventories differ.

The review exposed practical problems with relocation and large records.
Writes to an exported copy now create missing work directories. A submitted
name stays reserved when launch directories are absent. The CLI provides a
short brief, a formula legend, catalog filters and an audit of every proof,
including separate negative controls.

## Earlier calibration release

The calibration checker, the benchmark targets and the fixed comparator were
retired by [D26](decisions.md#d26-keep-one-evidence-graph-one-lean-route-and-one-runner).
The examples and tests named below remain in revision d50d0d5.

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
| Calibration (`examples/calibration/demo.py`) | A correction moved A's bound from 3 to 4, leaving the joint decision open. A second reference gave a bound of 2. B stayed supported. |
| Calibration copy | Removing the second reference's blob left the stored proof accepted. A's application and the joint decision became unknown. B and the row count remained supported. |
| Solver comparison (`examples/solver/demo.py`) | Ten pairs met the synthetic threshold. Reusing the first pair supported a recorded comparison only. The expanded target lacked both hard-case timings. |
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

The Lean checks of that release exercised the real comparator and a later
change to a premise. The implication remained verified when the revised
uncertainty made case A's application unknown. Physical assumptions, the
trusted toolchain and the completeness of any external inventory remain
the reviewer's responsibility.

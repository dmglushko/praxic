# Evidence CLI milestones

1. **Calibration.** Local recording, exact extraction, scoped corrections,
   alternative arguments, dependent claims and historical views.
2. **Benchmarks.** Bind attempts to approved case inventories, account for
   retries, distinguish fresh timings from reused outputs and report coverage.
3. **Formal verification.** Apply a reusable Lean theorem to the calibrated
   cases with a separately controlled target and explicit evidence mapping.
4. **Handoff.** Ask a new agent to reassess both projects using the records
   alone. Check which conclusions survive and which work needs repeating.

The first three milestones are available. Also planned for this release is a
small local workflow manager with configurable reuse. Remote scheduling,
MCP, a graphical interface, a new argument language and automatic resolution
of nested disputes remain outside this release.

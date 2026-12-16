# Evidence CLI milestones

1. **Calibration.** Local recording, exact extraction, scoped corrections,
   alternative arguments, dependent claims and historical views.
2. **Benchmarks.** Bind attempts to approved case inventories, account for
   retries, distinguish fresh timings from reused outputs and report coverage.
3. **Formal verification.** Apply a reusable Lean theorem to the calibrated
   cases with a separately controlled target and explicit evidence mapping.
4. **Local workflows.** Run ordered [plans and Python loops](workflows.md).
   Stage files, record adaptive choices, opt into content or named reuse,
   enforce launch and time limits and resume interrupted work.
5. **Handoff.** Ask a new agent to reassess the projects using the records
   alone. Check which conclusions survive and which work needs repeating.

The first four milestones are available. Remote scheduling, GPU placement,
MCP, a graphical interface, a new argument language and automatic resolution
of nested disputes remain outside this release. Consider them when a real
study shows where the local workflow falls short.

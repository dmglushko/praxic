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
5. **Handoff.** A new agent reassessed the projects from the records alone
   and identified the missing evidence, the surviving claims and the work
   that needed repeating. See the [handoff and release checks](verification.md).
6. **Scientific objects.** Connect [experiments, assumptions and hypotheses](science.md)
   to measurements, citations and alternative Lean proofs. Trace a result
   to its workers, withdraw a premise and replay a pinned inventory.
7. **Manager comparison.** Run the same [Poisson experiments](evaluation.md)
   through five external managers and the existing runner. Test CPU placement,
   software identity, reuse, recovery, scaling and a local Slurm allocation.
8. **Native parallel execution.** Run [ready stages](engines.md) on one host
   under a job limit. Verify observed overlap and preserve the original
   serial interpretation of archived experiments.
9. **Ordinary Lean projects.** [Import Lean files or export observations](lean-projects.md)
   as modules. Trace a theorem to the experiments and axioms it uses. Record
   why an assumption is accepted and check what survives its withdrawal.

10. **Core interface.** [Review, verify and reproduce](core.md) through
    one project client and CLI. Use scoped files, multi-reading selections,
    keyed CSV and a checked handoff index. Ordinary Lean has local tests on
    preserved studies. A new independent comparison with the earlier interface
    remains open.
11. **One evidence graph.** Retire the calibration claim graph, the fixed
    proof comparator and the manager verifiers. Science statements, Lean
    projects and the local runner are the only remaining routes. A single
    proof term becomes a one-theorem Lean project. See
    [decision D26](decisions.md#d26-keep-one-evidence-graph-one-lean-route-and-one-runner).
12. **Transactional record storage.** Publish selections and Lean projects
    in batches, follow indexed links for local reads and rebuild from the
    pinned inventory for [independent verification](agents.md#review-a-handoff).
13. **Native worker pools.** Run [dynamic task graphs](pools.md) locally or
    in long-lived Slurm allocations. Save plans, share results across
    submissions and publish completed branches during a run. The
    [evaluation](../examples/workflow_evaluation/README.md#native-results)
    includes multi-host CPU workers, MPI, GPU placement and worker loss.
    Sustained production loads and network partitions remain open.
14. **Pinned corrections and verification.** [Preview an exact decision](core.md#preview-an-exact-correction),
    inspect its stage dependencies and verify an individual reading offline.
    The [version 2 protocol](core.md#use-the-same-operations-through-json)
    reports launch outcomes and distinguishes cached, recovered and fresh work.

Milestones 1 to 3 and 7 were retired in milestone 11. Their checks, data
formats and the manager receipt verifiers remain in Praxic revision d50d0d5.
The core workflow, proof and [handoff](handoff.md) run locally.

Production cluster validation, a graphical interface and automatic resolution of
nested disputes remain outside this trial.

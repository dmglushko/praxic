# D26 companion: Lean verifier study and migration details

Detailed notes, measurements and rejected options supporting
[D26](../decisions.md#d26-keep-one-evidence-graph-one-lean-route-and-one-runner).

## Migration details and costs

The package lost 3,400 lines net when retiring the calibration claim graph,
fixed proof comparator and external manager verifiers. The Poisson trial still
gets two accepted proof chains, an alternative proof and a negative control
that Lean rejects with its `decide` diagnostic. Withdrawal and restoration
propagate as before. Shortcut proofs report each reading's role from Lean's
elaboration, such as a value equality or a symbol in the type, and every
premise passed to the term counts as used. Replay tests copy a recorded proof
chain onto edited project files and check that replay reports an inconclusive
build or a report mismatch and withdraws support. Afterwards the suite passed
335 tests without Lean and 383 with Lean 4.37.0, with no failures.

On the five-case Poisson trial (measured once on one host while other tests
ran), the old comparator route took 8.3 seconds and wrote 27 records (30 KB).
The project route took 14.7 seconds and wrote 986 records (730 KB), 953 of them
per-declaration records created by project import.

Records written by the retired code stay in the store untouched, but this
version cannot check them: claims, verdicts, sealed targets, `science_proof`
and `science_binding` records, handoffs built on them, and runs and comparison
tables from the retired managers. Check those with revision `d50d0d5`. The
Poisson trial harness in its separate checkout still gates solves with the
retired claim records, so `study.sh` needs that revision until the harness is
ported. Saved verdicts stay out of the inventory digest so earlier pins still
match. Status, brief, review and trace report an `archived` notice counting
such records, so a reader of an old study learns that it holds proofs or runs
this version cannot check.

## Follow-up: Compile the verifier and replay the local module list

Each project used to interpret the same inspector, and `leanchecker` walked the
entire library search path for each module prefix. Compile the installed
inspector in its own sandbox, keep one executable in Python process memory and
set `LEAN_SYSROOT=/lean` inside the sandbox. Rebuild each distinct project from
source. Use its build order to replay every local module, even those unrelated
to the requested theorem. Keep kernel replay and dependency inspection in
separate processes. The [project guide](../lean-projects.md#what-replay-checks)
describes the boundary around trusted libraries.

On one Linux host under WSL with Lean 4.37.0 and Python 3.14, the median
five-case Poisson trial fell from 15.50 s on `8b3fae0` to 9.66 s. Replay of the
downstream statement fell from 13.41 s to 7.60 s. A hand-written pair of
modules with a private lemma, `omega` and `simp` took 3.36 s and 3.04 s to
import, and 3.25 s and 2.91 s to replay. Each figure covers three runs using
temporary stores. Import and replay each started in a fresh Python process.
Timings include helper compilation and exclude interpreter startup. With the
manifest import timestamp held fixed, all 986 Poisson records and 15 blobs
matched byte for byte.

This adds a compiler dependency and a small
[adaptation of LeanChecker's `replayFromImports`](../../praxic_evidence/Inspect.lean)
to review at each Lean upgrade. Prefer an upstream checker if it can select
exact modules.

## What the verifier study left out

The experimental project verifier on `dm/lean-verification-study` took a median
2.06 s for Poisson creation plus fresh replay over twelve rounds. That result
combined several changes on generated proofs. These trials excluded one-time
builds, which took 7.36 s for the project tool and 3.22 s for the tuned
comparator. The experiments below also excluded helper builds. Compare times
only within each experiment.

### Deferred ideas

- **Persistent Lean workers.** A compiler and checker stayed alive between
  submissions. Raising the restart limit from 64 to 512 module visits cut
  worker starts from ten to one on a chain of 16 proofs. Median creation time
  fell from 24.79 s to 16.42 s over four rounds, including the benefit of fewer
  recompilations. Sessions needed resource limits, rollback after failed
  builds, restarts to preserve warnings and separate handling for crashes and
  proof rejections. Separate CLI calls cannot share a session. Revisit if
  startup dominates repeated submissions in one process.
- **Incremental compilation across projects.** The same chain made 424 visits
  to 49 distinct modules. The longer session compiled each once and still ran
  kernel checks on every submission. A fresh audit started empty. Reuse must
  account for source edits, changes to transitive imports and toolchain
  changes. Each project's goal matches must be recomputed.
  [Group known targets](../exchange.md#try-several-proofs-or-group-known-targets)
  in one project. Revisit reuse if rebuilding earlier modules dominates
  sequential work and independent replay reproduces each report after edits and
  failures. See [D23](../decisions.md#d23-bind-lean-targets-and-groups-in-a-versioned-export)
  and the counterexample in [D32](../decisions.md#d32-share-lean-builds-only-within-a-batch-of-drafts).
- **Precomputed type tables.** A worker without a compiler image loaded printed
  types for 534 standard library declarations. Median Poisson creation plus
  replay took 2.88 s with the table and 3.11 s without it. Only four of eight
  planned rounds finished. A stale table can change the recorded report even
  when the kernel verdict is correct. Revisit if printing dominates and the
  current environment can validate the text.

### Rejected for the project verifier

- **A special path for generated proofs.** The prototype reconstructed
  generated files byte for byte and used a tactic whitelist. Hand-written
  projects and tactics such as `simp` and `omega` took the ordinary path. A
  wider test filter matched the ordinary importer's outcomes and record IDs on
  eleven inputs, including deliberate failures. Both paths would need retesting
  with each exporter or Lean change. Reconsider only with a general way to
  establish which inputs elaboration can observe, including custom syntax and
  other files.
- **Extracting and patching compiler internals.** The build copied fragments
  from four Lean source files and rewrote import and frontend code to reuse
  selected extension state. Source edits can break the build, and changed
  extension semantics can silently change elaboration. The study did not
  isolate a gain from these patches. Revisit import reuse through a supported
  Lean API with checks against ordinary compilation.
- **Saved memory snapshots.** Over eight rounds, median Poisson creation plus
  replay took 2.24 s with a saved image of Lean's `Init` environment and 2.50 s
  rebuilding it. Both variants used precomputed types. Native closures tie the
  image to the exact binary and libraries. Treat it as executable code and
  never load it from a study or handoff. Reconsider if initialization dominates
  and Lean provides a verifiable format.
- **A Lean-specific record cache.** During creation the experiment reread
  project and declaration files and reused validation for identical bytes.
  Poisson creation took 1.85 s with ordinary reads and 1.40 s with reuse in one
  run each. Replay used fresh reads. No support decision was cached. A second
  implementation of record checks risks diverging from
  [D21's inventory rules](../decisions.md#d21-check-a-selected-argument-at-an-independently-supplied-pin).
  The separate storage work on `dm/graph-storage` covers batched publication
  and independent inventory checks in D28 and D29. Revisit validation reuse in
  the store if repeated checks still dominate.
- **Restoring the retired comparator.** The tuned comparator overlapped
  challenge and solution builds, reused library work and ran six checkers in
  parallel. Across twelve rounds on eight cores, median Poisson creation plus
  replay fell from 15.43 s with the original comparator to 2.81 s. The checkers
  verify an implication. Praxic must still establish its premises, as in
  [D12](../decisions.md#d12-check-a-conditional-theorem-separately-from-its-application).
  Maintaining a second route would duplicate work without extending those
  checks to ordinary Lean projects. Revisit as an explicit additional audit if
  a study requires independent kernels and can record which implication they
  checked.

# How an experiment becomes evidence

## Storage and identity

A project contains a `.praxic/` directory. Each record is one immutable
`records/<sha256>.json` file. The digest covers the exact canonical UTF-8 bytes
with sorted keys, compact separators and no embedded ID. Every record carries
schema version 1, kind, study and sorted parent IDs. The CLI adds the ID on
read. Blobs are the original bytes at `blobs/<sha256>`. Numbers in records
and extracted JSON documents are integers. Duplicate keys are errors.

Publication uses temporary files, fsync and hard links on one local filesystem.
Advisory locks serialize submissions with the same token. The store assumes a
working local POSIX filesystem. Each command builds its own view in memory.
Read operations never repair files, run the project or require a database.
Share a complete project by copying its store while no writer is active.
Anyone able to replace the entire store can rewrite history. File digests check
consistency relative to known IDs. Keep independent copies of important IDs.

## Core boundary

The [project client](core.md) translates handles to record IDs.
`protocol` dispatches the same operations for JSON requests. `assessment`
selects roots and reads the scientific fixed point. Each assessment has a
bounded `EvidenceView` for verified blobs and parsed sources. Independent
replay passes have independent views. `selection` recomputes readings,
`bindings` interprets manager receipts, and `package` rebuilds the derived
handoff index. None of those indexes grants support.

## What ran

A request names an explicit executable, command arguments, working directory,
fixed environment, declared conditions and snapshots of code and inputs.
An attempt exists before launch. The execution records status, elapsed time,
exit code or signal, and captured streams. Artifacts link streams to that
execution. Imported files are separate artifacts with a declared origin.
Two executions can have identical output bytes and different IDs.

For foreground `run` and `trial`, a request without a submission token always
starts new work. Resubmitting the
same token and request returns the first execution. A different request with
the same token is rejected. An unfinished attempt under that token is reported
as `unknown_outcome` on resubmission. Never assume a process that outlived its
recorder has stopped. Inspect the machine before intentionally retrying it.

The recorder executes trusted programs with no shell or stdin. The child
receives only `LC_ALL=C` and `PATH=/usr/bin:/bin`. Arguments, conditions and
captured content can still contain secrets. Files are read before launch.
The recorder cannot establish which files the program used, detect changes
between reading and execution, or capture all environment dependencies. A
declared runtime path can change. There is no execution sandbox for `run`.

Code and input capture accepts up to 1,024 files, 64 MiB apiece and 256 MiB
combined. An import accepts one file up to 64 MiB. The recorder keeps at most
16 MiB from each output stream, counts the rest, and rejects truncated or
unsuccessful output as measurement evidence. A timeout limits wall-clock time only.

## Local workflow

The [workflow controller](workflows.md) serializes steps within a study.
A run ID identifies a particular plan or adaptive session. A step name
selects one request inside it. Each attempt is recorded before its worker
starts and the worker records the execution independently of the controller.
A step result links that execution to the captured files and streams. A
controller can finish publication after a crash. Budget checks count launches
and elapsed command time, including failures.

An optional cache binding connects a content key or a study-local name to
a successful execution. A hit links the new request to that binding and
the original artifacts. Reused files carry both links. Replacing a binding
preserves the old one for audit without treating it as an input of the new
computation. A result reused by name can be valid evidence of a past value
even when the new inputs differ. The checker lists such differences on
downstream claims. Reuse creates no fresh execution or timing.

## File graphs and scientific objects

A [submission](engines.md) freezes a graph of stages, a job limit and a policy.
The local scheduler keeps a ready queue and starts a process per node, up
to the job limit. Each active node has its own workflow lock. A successful
exit releases just the children whose other parents have also succeeded.
The worker resolves upstream artifacts from their receipts, observes the host
after applying placement, and runs an isolated step of the local workflow.
This keeps cache binding and interrupted attempts in one implementation.
Concurrent stages can publish a parent and its child during one directory
scan. A live graph view follows any omitted parent IDs back to the immutable
records. A view pinned to a verdict reads only its saved inventory.

On successful completion Praxic checks the scheduler's records against
the graph. A `manager_run` ties the submission to the scheduled steps and
a portable summary of native evidence. Version 2 of the local report
records command intervals and dependency IDs. Inspection reconstructs peak
overlap and checks it against the saved limit. Version 1 remains serial
even if the original submission requested several slots.

Code, inputs and selected library identities can outlive the working
directory. Past runs from other schedulers
use their original evidence checks. Their saved plans are read-only until
the researcher derives a separate local plan with `configure`.

An [experiment](experiments.md) can preserve a runnable plan or describe
observations from a completed study. Reopening a plan checks the code and
input blobs. A [comparison table](comparison-table.md) reopens the original
producers and the eligibility decision. A Result can name a whole file or a
specific observation. Selecting a decimal from a file preserves the JSON
pointer, scale and rounding rule. These are reapplied to the source bytes
when the observation is checked.

An [assumption](science.md) can cite a named paper version and locator. It
stays unchecked. A hypothesis gains the role of conclusion when Lean accepts
a proof of its formal proposition. The statement ID remains unchanged.
A proof binds that statement to its ordered premises. Its generated Lean
challenge and submitted solution are distinct hashed files.

For [ordinary Lean projects](lean-projects.md), a project record pins the
source files, toolchain, generated bindings and inspection report. Each
declaration has its own record. Its references resolve within that project
version. An authored theorem also has a statement, a proof and a justification
link. Resolving a discovered axiom creates a separate justification.
Following either kind of link takes a reader to the supporting objects.

Current support starts at available results and active unchecked assumptions.
Discovered assumptions need a live justification. An open objection or a
withdrawal blocks the affected object.
Each checked proof with live premises makes its target available. Repeat
until nothing changes. This allows multiple proofs and prevents a cycle
from supporting itself. A withdrawal blocks use of its target. It leaves
historical deductions intact. Notes carry no proof authority.

The [handoff tools](handoff.md) distinguish a forward dependency query from
a preview of which conclusions would lose all support. For an independent
review use the [inventory pin and explicit Lean replay](science.md#verify-a-handoff).
The replay checks the mathematical deductions again. A verified proof
can still describe a poor model, an inaccurate solver or an incomplete study.

## What follows

A measurement names a subject, case, date, unit and artifact selection. The
built-in JSON Pointer extractor reads the actual integer both when recording
and when evaluating. A value with no extractor is a declaration. It cannot
establish an independently extracted observation. Subject labels, dates,
units, the physical meaning of a pointer and imported data remain trusted.

A claim specifies a predicate and its operands. A separate justification
binds a reference observation and a scoped assumption to an absolute error
claim. Multiple sufficient arguments can coexist. An exact equality can
check a recorded integer directly. A conjunction requires every named claim
and can draw from multiple studies.

For the bounded-reference rule the estimate and reference share the same
case, unit and date. The user supplies a bound on the reference's error.
The triangle inequality gives

$$
|x-t| \le |x-r| + |r-t| \le |x-r| + b.
$$

Here $x$ is the estimate, $r$ the reference, $t$ the unknown truth and $b$
the applicable reference bound. The arithmetic uses exact integers. A bound
larger than the limit leaves the question open. It does not show the actual
error exceeded the limit.

The checker scans all visible audits by estimate or reference subject, case and inclusive
effective dates, independent of links chosen by contributors. Matching
corrections can only widen a bound. The largest applicable bound wins.
A tighter certificate needs a separate argument. An uncertain scope, unit
mismatch or unresolved challenge blocks that route. A reasoned disposition
is an explicit trusted decision. A nested objection alone never clears a
challenge. No automatic dispute solver is included.

## Reassessment

A view fixes the sorted inventory of visible evidence records, excluding
saved verdicts. Its snapshot ID is the digest of that inventory. A verdict
stores the actual inventory and assessment, including checker identity.
`show` retrieves that record. `use --at` applies today's installed checker to
the saved inventory and rechecks available bytes. A missing blob can block
that recheck while leaving the historical verdict readable.

In the dependency graph a claim depends on its justifications. Each
justification depends on the evidence, premises and applicable audits.
`trace` follows prerequisites. `impact` follows consumers and reports affected
claims even if another argument keeps their status unchanged. An incomplete
export can omit entire paths. Coverage of unobserved work is unknown.

The [file queries](agents.md#find-the-studies-behind-a-file-version) keep
file digests distinct from record IDs. Looking up a digest starts at every
visible record that declares those bytes. It can therefore span distinct
executions and studies. A quick presence check reports missing files
separately from absent metadata. Only reading the bytes verifies their hash.

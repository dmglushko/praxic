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
`bindings` interprets local scheduler receipts, and `package` rebuilds the derived
handoff index. None of those indexes grants support.

## What ran

A request names an explicit executable, command arguments, working directory,
fixed environment, declared conditions and snapshots of code and inputs.
An attempt exists before launch. The execution records status, elapsed time,
exit code or signal, and captured streams. Artifacts link streams to that
execution. Imported files are separate artifacts with a declared origin.
Two executions can have identical output bytes and different IDs.

For a foreground `run`, a request without a submission token always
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
downstream statements. Reuse creates no fresh execution or timing.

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
records.

On successful completion Praxic checks the scheduler's records against
the graph. A `manager_run` ties the submission to the scheduled steps and
a portable summary of native evidence. Version 2 of the local report
records command intervals and dependency IDs. Inspection reconstructs peak
overlap and checks it against the saved limit. Version 1 remains serial
even if the original submission requested several slots.

Code, inputs and selected library identities can outlive the working
directory. Runs recorded under the retired workflow managers can no longer
be inspected by this version. Check them with Praxic revision d50d0d5.
Their saved plans stay readable, and `configure` derives a separate local
plan from one.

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
A single proof term for one statement becomes a generated one-theorem Lean
project, so every proof takes the project route below.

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

## Reassessment

A view fixes the sorted inventory of visible records. Its snapshot ID is the
digest of that inventory. Verdict records saved by earlier versions stay in
the store but are left out of the inventory, so pins taken before their
retirement still match. Pass a separately kept snapshot to reject any other
history.

The view orients every edge once. An annotation, such as an objection, a
withdrawal or an external file declaration, makes its target depend on it.
A justification makes its target depend on it and depends on its own
evidence. A replaced cache binding drops the superseded one from its inputs.
Lean declarations depend on the declarations their types and values use.
Every other record depends on its parents. `trace` follows prerequisites.
`impact` follows consumers and reports affected statements even if another
proof keeps their status unchanged. An incomplete export can omit entire
paths. Coverage of unobserved work is unknown.

The [file queries](agents.md#find-the-studies-behind-a-file-version) keep
file digests distinct from record IDs. Looking up a digest starts at every
visible record that declares those bytes. It can therefore span distinct
executions and studies. A quick presence check reports missing files
separately from absent metadata. Only reading the bytes verifies their hash.

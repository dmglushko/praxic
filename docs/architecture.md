# How an experiment becomes evidence

## Storage and identity

A project stores its records in `.praxic/records.db` using Python's standard
`sqlite3` module. Each row has an immutable ID, the SHA-256 digest of the
canonical UTF-8 JSON bytes with sorted keys, compact separators and no
embedded ID. Every record carries schema version 1, kind, study and sorted
parent IDs. Numbers in records and extracted JSON documents are integers.
Duplicate keys are errors. Evidence JSON allows 256 nested containers,
including the root. Record integers allow up to 4,300 decimal digits,
excluding the sign. Both writing and reading enforce these bounds without
changing interpreter settings. Measurement sources can also contain
exact decimals. See [D45](decisions.md#d45-separate-evidence-validity-from-execution-resources)
for the audited limits, evidence and intentional changes.

Blobs of every size remain ordinary files at
`.praxic/blobs/<sha256>`.

Use a local Linux filesystem with working SQLite and advisory file locks.
A write transaction appends records and their lookup entries together.
A selection commits its readings and group together. A Lean import compiles
first, then commits the whole project. Retractions and discredits recheck
the supplied pin in the write transaction. Reinterpretations and run output
bindings check competing interpretations and occurrence credibility there
as well. Within one transaction the writer
remembers the last parent it validated. Blobs are synced and hard-linked
into place independently, so an interrupted operation can leave unused
blobs. A workflow commits its attempt before starting a process. It publishes
the resulting artifacts, optional cache binding and step receipt together.

A reader captures the last publication sequence and limits every lookup to
that prefix. It holds no lock while waiting for a worker or proof. Lookups
by kind, parent, edge direction and workflow identify records to fetch.
The reader checks the digest, canonical encoding, header and link fields of
each record it loads. A gap in publication order blocks scientific review
and launches. A damaged record elsewhere can go undetected by a local query.
A snapshot hashes the sorted IDs in batches. Its cost grows with record
count, independently of the size of the record bodies. When given a display
name, `review`, `status`, `trace`, `impact` and `get` resolve it and inspect
the result in the same view. This includes checking a selection in `get`.

**Trust boundary.** Ordinary reads assume the local lookup tables were
maintained by Praxic. An edited index could hide a withdrawal even when
the record IDs match a pin. For received data use `verify` with an
independently obtained pin. Verification, `review --require supported`,
handoff checks and Lean replay scan the primary records and derive fresh
lookups in a private temporary database. They reject missing parents and
concurrent commits. The private database becomes read-only after the
inventory check. Each root and replay pass reuses its count, sequence and
pin while checking its own evidence. The source connection detects commits
and a file identity check detects replacement before returning a report.
Verification checks bytes for the selected evidence. A handoff check
also checks the whole archive and its summaries. Neither repairs the source.
Use [rebuild](agents.md#review-a-handoff) to create a checked working copy.

An [exact correction preview](core.md#preview-an-exact-correction) also
reconstructs the pinned records. Only the private database accepts the
hypothetical decision. The preview compares support before and after that
append and discards the database. Publication on the source requires an
explicit decision with the same study, arguments and pin to match the preview.

Share the store while idle. Keep a rollback journal with its database after
a crash. On a trusted project, `praxic --root PROJECT init` lets SQLite
recover the last commit. Readers open the source read-only. This format
does not open or convert the old `.praxic/records/` directory. Inspect
those studies with revision `8b3fae0`. Never mix layouts.

The [graph storage guide](storage.md) separates
[rejected designs](storage.md#rejected-designs) from
[deferred optimizations](storage.md#deferred-optimizations) and
explains which checks to use on a received project.

## Core boundary

The [project client](core.md) translates handles to record IDs.
`protocol` uses the same operation definitions for [JSON discovery and
validation](core.md#use-the-same-operations-through-json). `assessment`
selects roots and reads the scientific fixed point. Each assessment has a
bounded `EvidenceView` for verified blobs and parsed sources. Independent
replay passes have independent views. `selection` recomputes readings,
`bindings` interprets local and pool receipts, `stage_effects` explains paths
through planned and recorded inputs, and `package` rebuilds the derived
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

There is no fixed file count ceiling. Imports, code, inputs,
declared outputs and executable hashes have no fixed byte ceiling. Capture,
staging and verification process files in 1 MiB chunks. Explicit byte reads
still require memory for the requested artifact. The recorder keeps at most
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

## Native worker pools

The [pool](pools.md) separates distributed execution from local publication.
`pool.prepare` records a submission, pins programs and inputs and exports
eligible cache entries. A [saved native experiment](experiments.md#save-a-native-pool)
stores the recipe separately from each run's queue and cache snapshot.
Workers normally need only the exported directory. They
compete to link a complete event at the next sequence number. Each event
cites the digest of the prefix it extends. A losing writer refreshes its
view and reconsiders the operation. Only a winning claim starts a command.
An attempt returns bytes and a process receipt under its own token. A
worker may accept that result only while the token still owns the task.

`pool.planning` chooses placement and time reservations. `pool.locality`
predicts which workers should stay for upcoming dependent tasks.
Each live reader keeps its own placement estimates and probe results in
`planning.Hints`. Offline inspection creates no planner or hints.

`pool.state` applies events in journal order. It asks `pool.allocations`
to check worker capacity and placement, `pool.receipts` to validate process
and rank reports, and `pool.retry` to check manual retry decisions. The same
transition checks run before a worker competes for a journal position and
when the archive is read back. Only the winner applies a proposed change.
The ordering of claims and releases establishes dependency and capacity
constraints across hosts. A command's monotonic clock is checked
against its own allocation. A lease is measured by a peer observing a lack
of heartbeats. Renewal and expiry compete to rename the current generation
in a per-worker directory. The journal only needs the outcome of a loss.
No comparison of monotonic timestamps across hosts establishes
ownership, eligibility for retry or a scientific timing.

The same history records cancellation, increases to the allocation budget
and reservations for compute and output capture. Slurm's separate intent
ledger counts outstanding submissions. A newly joined worker replaces its
pending job when planning against each journal prefix. For opt-in sharing
across queues, a ticket identifies a proposed claim by queue, position and
token. Only the matching committed claim can supply a result.

`pool.evidence` imports the checked history into the project with a single
SQLite writer. A native `manager_run` records the task inventory, the plan
and the event and accounting archive. Inspection recomputes the expected
record IDs by replaying the projection read-only. Work lost before a result
still has an attempt ID. Reuse preserves the producer's execution. Dynamic
decisions and their source remain available for inspection without evaluating
trusted user code again. A partial publication projects only successful
tasks while retaining the whole observed journal prefix. A follower can
import its producer's pinned prefix before publishing its own result.

## File graphs and scientific objects

A [submission](engines.md) freezes a graph of stages, a job limit and a policy.
The local scheduler keeps a ready queue and starts a process per node, up
to the job limit. Each active node has its own workflow lock. A successful
exit releases just the children whose other parents have also succeeded.
The worker resolves upstream artifacts from their receipts, observes the host
after applying placement, and runs an isolated step of the local workflow.
This keeps cache binding and interrupted attempts in one implementation.
Concurrent stages can append records between queries. Each reader sees
whole committed batches, including the parents of newly published records.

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

Publication and traversal use the same edge directions. An annotation,
such as an objection, a withdrawal or an external file declaration, makes
its target depend on it.
A justification makes its target depend on it and depends on its own
evidence. A replaced cache binding drops the superseded one from its inputs.
Lean declarations depend on the declarations their types and values use.
Traversal resolves their names within each project it reaches. Bindings
can name an object before its arrival. Their index uses the object ID, so
a later view can follow that link in either direction without rewriting
earlier projects.
Every other record depends on its parents. `trace` follows prerequisites.
`impact` follows consumers and reports affected statements even if another
proof keeps their status unchanged. An incomplete export can omit entire
paths. Coverage of unobserved work is unknown.

The [file queries](agents.md#find-the-studies-behind-a-file-version) keep
file digests distinct from record IDs. Looking up a digest starts at every
visible record that declares those bytes. It can therefore span distinct
executions and studies. A quick presence check reports missing files
separately from absent metadata. Only reading the bytes verifies their hash.

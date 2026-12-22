# How an experiment becomes evidence

## Experimental logical graph

`praxic_evidence.logical` stores a graph of data and concrete `Execute`
operations in its own SQLite file.
See the [guide](graph.md) and [D57](decisions.md#d57-persist-one-logical-graph-with-propagation-chosen-per-use).
It shares nothing with the evidence store. The rest of this page describes
the existing system.

- `node` holds the shared name space. `datum` and `operation` split it, so
  foreign keys on `input` and `output` fix the direction of every edge.
  A unique index on the output datum allows at most one producer per datum.
- `input.assumption` is null when changes propagate and holds the reason
  when they do not. There is no separate flag that could disagree with it.
- Fresh outputs cannot form a cycle. Rewiring and adopting existing data
  check for one, across both kinds of input, before the transaction commits.
- `datum.pending` is one bit. If a datum is pending, so is everything it
  reaches through propagating inputs. Every edit preserves this and `check()` verifies it.
- Traversal uses recursive SQL queries, so depth is not limited by the Python
  stack. With 100,000 chained operations a full trace took about a second.

The graph excludes attempts, schedules, locations, retries and cache state.
Names identify data within the current graph. A future runner will need
its own record of the exact program and inputs used, since a name can
survive an edit or be reused after deletion.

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
Use [rebuild](agents.md#check-a-finding) to create a checked working copy.

An [exact correction preview](agents.md#correct-the-record) also
reconstructs the pinned records. Only the private database accepts the
hypothetical decision. The preview compares support before and after that
append and discards the database. Publication on the source requires an
explicit decision with the same study, arguments and pin to match the preview.

Share the store while idle. Keep a rollback journal with its database after
a crash. On a trusted project, `praxic --root PROJECT init` lets SQLite
recover the last commit. Readers open the source read-only. This format
does not open or convert the old `.praxic/records/` directory. Inspect
those studies with revision `8b3fae0`. Never mix layouts.

See [rejected and deferred storage designs](decisions/D28-storage-design.md)
before changing this layout.

## Core boundary

The [project client](agents.md) translates handles to record IDs.
`protocol` uses the same operation definitions for [JSON discovery and
validation](agents.md#json-interface). `assessment`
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

The [workflow controller](running.md#choose-each-step-from-the-last-result) serializes steps within a study.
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
eligible cache entries. A [saved native experiment](pools.md#try-it-locally)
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

### Sharing between queues

The producer's journal is the only authority over a shared claim. A waiting
follower may commit a complete result left by a dead producer, or record that
its worker was lost. It does so only when the process is gone on the same host,
or when heartbeats stop for the producer's lease measured on the follower's
clock. It never cancels the producer's Slurm steps. Work whose outcome is
uncertain runs again only if both tasks are `repeatable`. Before releasing
downstream work the follower keeps the producer's journal, streams and outputs,
so it can publish after the producer queue is gone.

If two pools replace the same cache binding, publication compares the binding
each one saw at preparation. The first moves the study binding. The later one
keeps its result under a pool scope.

### Slurm jobs

`pool.slurm` frees a job's place only after a terminal state with a valid exit
code for the exact job it submitted.

1. `sacct` is asked first, grouped by cluster. A malformed or repeated row keeps
   every place in that group.
2. For a known ID that `sacct` does not report, `squeue` can confirm that the
   job is alive but never that it ended. `scontrol` can confirm the end.
3. Anything else leaves the job unconfirmed. A lost job ID needs
   `pool reconcile`.

Replies must match the job ID, unique name and user. Environment variables that
could redirect or filter Slurm commands are removed.

Cancellation first stops new claims in the journal. It then withdraws pending
jobs with `scancel --state=PENDING` and sends `USR1` to running workers, which
drain. `--force` cancels without a state filter. Each request is saved before it
runs and passes the job name and user, so a reused ID cannot reach another job.

The `.controller-host` file is claimed with an atomic hard link and has no
timeout. `.supplier.lock` and `slurm/submit.lock` serialize launchers and ledger
changes on that host.

### Multi-node steps

The worker runs on the first node and starts each command as one exclusive
`srun` step with a rank per node, in `steps/TOKEN/` inside the queue. A small
program on each rank checks the executable digest, repeats the observations,
writes a report and then replaces itself with the command. Success needs exit
code 0 and consistent reports on nodes, ranks and CPUs. The pinned `srun` is
recorded but is not part of the reuse key, so a Slurm upgrade keeps old results.

To interrupt a step, the worker deletes `command.json`, so a rank that has not
started cannot start. It then cancels the step ID taken from a valid report and
only afterwards kills `srun`. If Slurm does not confirm, the worker drains and
keeps the reports for `pool recover`. A peer cleans up only after the journal
records the loss. This relies on close-to-open consistency of the shared
filesystem.

## File graphs and scientific objects

A [submission](running.md#save-and-launch-a-plan) freezes a graph of stages, a job limit and a policy.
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

An [experiment](running.md) can preserve a runnable plan or describe
observations from a completed study. Reopening a plan checks the code and
input blobs. A [comparison table](running.md#compare-repeated-runs) reopens the original
producers and the eligibility decision. A Result can name a whole file or a
specific observation. Selecting a decimal from a file preserves the JSON
pointer, scale and rounding rule. These are reapplied to the source bytes
when the observation is checked.

An [assumption](agents.md#draw-a-conclusion) needs a recorded decision that accepts
it on trust or on evidence, such as a cited source. It stays unproven. A hypothesis gains the role of conclusion when Lean accepts
a proof of its formal proposition. The statement ID remains unchanged.
A single proof term for one statement becomes a generated one-theorem Lean
project, so every proof takes the project route below.

For [ordinary Lean projects](lean.md), a project record pins the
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

The [review tools](agents.md#trace-and-find) distinguish a forward dependency query from
a preview of which conclusions would lose all support. For an independent
review use the [inventory pin and explicit Lean replay](lean.md#check-proofs-again).
The replay checks the mathematical deductions again. A verified proof
can still describe a poor model, an inaccurate solver or an incomplete study.

## Files and discredits

Three things stay separate for every File:

- The **occurrence** is one acquisition of bytes. A cache hit is the same
  occurrence as its original output. Two imports of equal bytes are two.
- The **selection** is the artifact the File names.
- The **interpretation** is its scope and text.

A withdrawal blocks interpretations of that occurrence in the same scope, unless
they were recorded with an acknowledgement of it. A discredit blocks the
occurrence in every scope. Its rule, `occurrence/v1`, follows the requests that
produced a file through cached results and byte-only inputs, and blocks plans
that stage a discredited occurrence. It cannot be lifted. Data that a program
read without declaring it is invisible to this rule.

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

The [file queries](agents.md#trace-and-find) keep
file digests distinct from record IDs. Looking up a digest starts at every
visible record that declares those bytes. It can therefore span distinct
executions and studies. A quick presence check reports missing files
separately from absent metadata. Only reading the bytes verifies their hash.

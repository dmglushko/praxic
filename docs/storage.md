# Graph storage changes

Praxic now commits related records together and looks up the evidence
needed for a question. **Local inspection trusts the project's indexes.**
When you require support, Praxic checks every record and builds its own
indexes. Both paths use the same scientific rules.

The change replaces the separate JSON files used through revision
`8b3fae0`. It keeps the canonical JSON bytes, record IDs, parent links
and snapshot calculation. Each reading and Lean declaration still has
its own ID. [Existing projects](#existing-projects) stay in their
original format.

## What changed for a study

Consider a claim about one reading in a table of 5,000.

1. **Select the readings.** Previously Praxic wrote and synced a separate file
   for each reading. The readings, selection and lookup entries now commit
   together in `.praxic/records.db` using Python's standard `sqlite3`.
   The writer remembers the last parent it checked until the transaction
   ends. Praxic also groups a file capture with its artifact record and a
   Lean import with its declarations, proofs and justifications. A reader
   sees either the whole batch or none of it.
2. **Inspect the claim by ID.** Previously the reader decoded the whole
   project to build a graph. Now it follows direct links in both directions
   to find premises, objections, withdrawals and alternative arguments.
   The reader checks the records it loads and rechecks the reading against
   the source. It resolves Lean dependencies within the projects it reaches.
   Other indexes locate records by kind and workflow runs by study and name.
   Unrelated record damage can go unnoticed until verification.
3. **Withdraw the reading.** A new record and its links become visible
   together. An open view stays at the publication sequence it started
   with. A new request sees the withdrawal and reassesses support. The
   original measurement and proof remain available.

In the [development measurements](decisions.md#d28-batch-records-and-index-direct-links)
on one WSL host, selecting 5,000 readings took 0.75 to 0.94 seconds, down
from 67.9 seconds. A pinned local review took 18 to 19 ms, down from
944 ms. These in-process timings exclude Python startup and independent
verification.

Praxic stores attachments of every size under `.praxic/blobs/` separately
from the record transaction. A failed import can leave unused bytes. A
[workflow](workflows.md) commits its attempt **before** launching a
worker. The worker saves its own outcome. The coordinator can recover
that outcome if publication of the artifacts, cache binding and step
receipt is interrupted.

## Which check to use

A pin identifies the sorted inventory of scientific record IDs. Removing
the index entry for a withdrawal leaves the withdrawal record and the pin
intact. That omission once let a Lean conclusion pass after its premise
was withdrawn. The [regression test](../tests/test_core.py) shows how the
support check now finds the withdrawal by reconstructing the links.

Use an independently obtained ID and pin for received evidence. The
commands below follow `praxic --root PROJECT`.

| Goal | Command | What it checks |
| --- | --- | --- |
| Inspect a trusted local project | `review ID --snapshot PIN` | Compares the inventory and reads selected evidence through local indexes. A successful command can report an unsupported claim. |
| Require support | `review ID --snapshot PIN --require supported` | Checks all record bodies and parents, rebuilds lookups privately and requires a surviving argument. Uses saved proof receipts. |
| Check a received finding | `verify ID --snapshot PIN` | Rebuilds the same private indexes and checks the selected evidence. Add `--require supported` when support is required. |
| Check a package from `pack` | `verify ID --snapshot PIN --handoff` | Also checks all archived blobs and regenerates the package summaries for comparison. |
| Continue work on a received copy | `rebuild NEW_DIR --snapshot PIN` | Checks and copies the full record and blob inventory into a new project with fresh indexes. Leaves the source unchanged. |

Look for `record_inventory` in a review or verification report's `checked`
list to confirm that Praxic reconstructed the links. Lean replay and
reproduction also use reconstructed lookups. For a
[fresh Lean check](core.md#ask-a-precise-question), use trusted sources
and a trusted toolchain.

Each review or verification hashes the inventory once. Additional findings
requested with `--also` and separate replay passes share the checked pin
but check their own evidence. If the source database is replaced or
another writer commits during verification, Praxic rejects the result
with `snapshot_mismatch`. See
[D29](decisions.md#d29-check-the-inventory-once-for-a-support-decision)
for the checks on concurrent changes and failed support decisions.

Computing a pin still visits every eligible ID. Looking up a display
name can also scan record bodies in pages. Use full IDs for repeated
queries. A trace reports `corrupt` when it encounters a damaged record.
It no longer produces a project-wide `unreadable_records` list.

## Rejected designs

These designs conflict with Praxic's requirements for verification,
recovery or selective reads. The rejection applies to the specific
mechanism. For example, rebuilding every Lean project's links on each
edit is ruled out. Caching work for one project remains open.

The experimental `SplitBlocks` layout met the lab's 95% time reduction
target for the 5,000-reading workflow on WSL with ext4. In that same
trial, recording a single withdrawal took 36 ms, up from 12 ms with
separate files. The prototype updated a separate fingerprint even for
that one edit. These figures describe the experiment only.

| Rejected approach | Why it fails |
| --- | --- |
| Trust saved links or a previous assessment when deciding support | A matching pin can coexist with a missing withdrawal link. Reusing an old view can also miss a later withdrawal. |
| Hash and load the whole database for every local read | Even a one-record lookup reads unrelated studies. That defeats selective access as the database grows. |
| Require an external fingerprint file updated after each commit | A crash between updates can make a valid project unreadable. Copying the project also requires coordinating a separately trusted file. |
| Recompute the entire inventory pin on every append | Adding one note would sort and hash every ID. Computing the pin on demand keeps this cost off ordinary writes. |
| Regenerate stored Lean dependencies for every project on a Lean edit | Changing one project forces work on all the others and couples the storage format to the checker's rules. |
| Reconstruct individual declarations from one packed Lean report | A lookup rebuilt all declarations in the project. It took 15.8 ms in the lab, compared with 0.19 ms for one SQLite row. Generic compressed blocks also used less space than the report. |

## Deferred optimizations

These ideas remain candidates if a representative study shows that
the gain would justify the extra code, storage or recovery work.
Praxic already reuses checked bytes, parsed tables and Lean lookups
within a view. The open question is what to keep between requests.

| Deferred idea | What would justify another trial |
| --- | --- |
| Compress small groups of ordinary records | Disk use or transfer size limits real studies. Measure single-record lookup and archive checks alongside space saved. |
| Batch small blobs inline or in a second database | Writing many small files dominates capture. Compare copying, recovery and detection of damaged blobs. The lab's 64 KiB cutoff was experimental. |
| Persist parsed CSV cells or cache exact repeat selections | Parsing or repeating selections dominates the workload. Cover worker outputs as well as direct files and recheck source bytes, rosters, units and withdrawals. |
| Persist derived Lean data for one project | Resolving names and premises dominates proof review. Limit reuse to the affected project and show that changed bindings and checker rules invalidate stale results. |
| Keep a checked graph in memory between requests | Repeated graph construction dominates. Show that a new request detects changes by another writer and rechecks the evidence it uses. |
| Use SQLite's write-ahead log | A workload keeps connections open for many small writes. The lab found it faster on one long-lived connection and slower on reopening for each edit. Praxic uses a rollback journal and full synchronization. |

**Deferred and untested.** A way to update a pin incrementally would be
worth testing if the remaining ID scan dominates reviews. Check that the
same inventory still produces the same pin regardless of insertion order.
Other database engines and a persistent CLI service also remain untested.
The lab measured 5.8 ms to fetch all record bytes for 5,000 readings and
148 ms to fetch and validate them. Profile database work, validation and
Python startup separately before choosing which to optimize.

## Original measurements

The original reports and raw samples live on the separate
`dm/storage-lab` branch. In a clone containing that study, these commands
show the reports without switching branches.

```sh
git show 656ccc5:examples/storage_lab/README.md
git show 656ccc5:examples/storage_lab/combined.md
```

## Existing projects

Praxic currently supports Linux only. Use a local Linux filesystem,
including inside WSL. Projects with `.praxic/records/` raise
`legacy_store`. Open them with revision `8b3fae0`. There is no automatic
conversion. The `rebuild` command expects the SQLite format. For
interrupted writes and copying an idle project, see
[storage and recovery](architecture.md#storage-and-identity).

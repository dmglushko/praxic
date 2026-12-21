# D28 companion: Rejected and deferred storage designs

Details behind [D28](../decisions.md#d28-batch-records-and-index-direct-links).
The [architecture](../architecture.md#storage-and-identity) describes the
current storage.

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

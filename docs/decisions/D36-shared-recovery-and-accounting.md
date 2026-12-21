# D36 companion: Cross-cluster recovery, renewals and discarded queues

Follow-up details and revision compatibility notes supporting
[D36](../decisions.md#d36-recover-shared-work-and-account-for-each-active-claim).

## Compatibility revisions

- Experimental receipts with reservation grants, Spack lock references, worker
  interpreter paths and per-rank observations: use revision `16483b7` to
  inspect earlier trials.
- Journal reader deriving initial reservations from the plan and event order:
  use revision `5b56999` to replay earlier budgeted trials.

No existing research data or queues were migrated.

## Follow-up: Keep recovery safe across clusters

Two concurrent step cancellations under a slow fake controller ran serially and
stopped the worker's heartbeats. Signal every payload promptly and wait for
cleanup outside the journal loop. The main thread keeps ownership of journal
writes and does not release a claim until its cleanup finishes.

Slurm job numbers can refer to unrelated jobs on different clusters. Only a
committed loss and a matching cluster name authorize a recovering peer to
cancel a step.
[D40](../decisions.md#d40-keep-native-receipts-verifiable-across-retries-and-handoffs)
also allows explicit cluster routing and retries after failed cleanup. An
unknown cluster can delay cleanup until a peer on the producer's cluster
recovers or accounting confirms the end. For shared submissions with a
replacement job, polling adds a ledger write while Slurm confirms that the job
is queued. This lets a follower wait through queue delays and still detect
abandoned submissions. Revisit that cost if scheduler polling dominates
filesystem traffic.

## Follow-up: Make room for renewals and handle discarded producer queues

With six core-seconds available, a newly released child took all the returned
time. An older two-second reservation expired even though the commands needed
less than five core-seconds in total. Share returned time with unfinished
claims whose deadlines were shortened. The same four commands finished in three
local trials using about 4.86 core-seconds each. A parallel pool also reserves
small captures on demand even if only one task is ready. This can add journal
writes for a serial chain. Revisit the estimates if those writes or short
renewals dominate runs.

A deleted producer directory used to crash the next worker that found its
ticket. Store the producer's permission to repeat in the immutable ticket.
Without both parties' permission a missing queue leaves an uncertain outcome.
This assumes trusted writers and does not replace retention of a queue needed
to publish a result. Revisit the protocol if sharing must outlive the group of
concurrent submissions.

Reusing a discarded queue's path for another submission also left a stale
ticket. A follower with a cached journal tried to append events from the new
submission to its old history. Check the immutable plan's file identity before
each lookup and reopen the plan when it changes. The extra metadata read avoids
decoding the full plan on every poll. Revisit the check if shared filesystem
metadata costs become significant.

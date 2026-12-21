# Field study requests

These requests came from the [December 2026 researcher feedback](field-study-feedback-2026-12-21.md).
The command and record designs below are suggestions. For current behavior see
[bindings](../architecture.md#files-and-discredits) and [selections](../selections.md).

## Medium effort

### 1. Check and export empirical evidence offline

Implemented in [D46 to D49](../decisions.md#d46-verify-empirical-evidence-at-an-independent-inventory-pin).
See [verification](../agents.md#check-a-finding) and
[transfers](../agents.md#share-and-reproduce) for project-backed and
self-contained checks. The original request follows.

Researchers wrote their own scripts to match exported files and readings
to saved runs. At the time, `run-outputs` listed bindings and reopening a
selection rechecked its readings. Neither independently validated a handoff.

1. First let `verify` accept a file Result or selection ID at a required
   snapshot. Reuse the independent inventory reconstruction from statement
   verification. From that view, check each producer and reuse link, staged
   input, output digest, CSV roster and selection member. Report byte
   integrity and current support separately. A withdrawn file may be intact.
2. Add an export operation taking explicit IDs and a fresh destination.
   Write only there. Use digest-based filenames and a versioned manifest
   mapping each ID to its bytes, size, scope, run, node, output, original
   producer, inputs and selected readings. Preserve distinct occurrences
   even when one blob serves both. Report absent external files explicitly.
3. Start with a checker that requires the pinned project alongside the
   export. Recompute the manifest from the user's IDs and independently
   supplied pin, compare every entry and hash the exported files. A subset
   alone cannot prove that a withdrawal is absent from the full inventory.

Test on a read-only copy with workers and Lean absent. Change a byte, omit
a member, swap producers of equal bytes, hide a withdrawal in an index and
supply a stale pin. Each should have a distinct diagnostic. Check that the
project and its pin stay unchanged on success and failure.

### 2. Describe binary outputs

Orbit successors needed source code to decode arrays. Start with a versioned
layout record referencing a file Result. Include byte order, header size,
record count and width, field names, scalar types, offsets, shapes, strides
in bytes and units. Allow lookup by binding ID. Keep the description separate
from the producer's identity and label it as a declaration.

Validate bounds against the blob size, including the last strided element.
Test padded records, opposite byte orders, truncation and two competing
descriptions of the same bytes. Defer binary measurement extraction until
there is an independent decoder and a precise numerical conversion rule.

## Hard changes

### 3. Explain withdrawal impact and preview input replacement

In Electricity, July weather blocked January and calendar work through a
shared plan. Start by explaining that distinction without changing support.

1. Derive a stage dependency graph from saved inputs and checked execution
   receipts. Show the path from an input to each consumer, separating direct
   consumers, downstream stages and siblings blocked solely by plan policy.
   Treat unknown dependencies conservatively. A stage can read every staged
   input, so start with stage granularity.
2. Preview a proposed substitution without publishing a plan. Recompute
   affected request identities in dependency order. Show which stages must
   rerun, which are eligible for reuse under policy and which depend on
   future output digests or runtime facts. Reuse eligibility is provisional.
3. Only then consider a versioned support rule for independent branches.
   Preserve explicit plan withdrawals, global occurrence discredit through
   cache hits and scoped interpretation withdrawals. Keep whole-run integrity
   checks separate. For dynamic pools include dependencies on expansion
   decisions, or retain plan-wide blocking when evidence is incomplete.

Test a fork and join, cached aliases, a same-byte replacement with a new
origin and a training stage independent of a comparison input. Compare
preview predictions with real submissions before changing support rules.

### 4. Import evidence across projects

Electricity had to bridge stores manually. First implement a frozen import
from the verified export above. Keep the source pin, source file ID, scope,
producer and reuse chain in a receipt linked to the local file. Verify
the source independently before copying. A digest match alone cannot
establish that two acquisitions are the same.

For live provenance, require an explicit refresh against a separately
supplied newer parent pin. Check continuity with the old inventory and
append a decision describing any withdrawal or discredit. Never silently
redirect an old import. Report missing parents and divergent histories as
unresolved for checks requiring fresh evidence. Keep historical inspection
offline. Decide who supplies trusted pins and how recent a check must be
before enabling automatic support across stores.

Test relocation, missing parents, cycles, a later upstream discredit and
two parents with identical bytes but different producers. Confirm that
refresh affects only the dependent branch and preserves the old receipt.

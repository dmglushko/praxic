# D45 companion: Evidence validity and execution limit review

Full measurements, observable changes, retained boundaries and verification
commands supporting
[D45](../decisions.md#d45-separate-evidence-validity-from-execution-resources).

## Removed limits and observed failures

- A selection with a 131,073-character field could pass in one interpreter and
  fail in another. Praxic now parses the documented CSV dialect in blocks.
  Temporarily changing Python's CSV limit would affect other threads. The
  parser matched strict Python CSV on 97,656 short inputs. Copying to verified
  scratch first costs disk space and an extra pass. A 32 MiB input with wide
  unused fields peaked at 2.26 MiB of traced Python allocations. A filtered scan
  selected row 1,000,001 in 2.24 seconds. Remove the old input row ceiling and
  the separate 100-digit CSV integer key ceiling. Keep validating skipped
  fields and cap the number of retained results.
- One 4,096 x 4,096 x 4,096 roster would generate over 68 billion keys. Check
  the product against the maximum possible complete selection before expansion.
  Refusal took 0.11 seconds and 1.37 MiB of traced allocations. Counting header
  names once took 0.15 seconds for 200,000 columns. Sample errors instead of
  building every missing-key label.
- A native workflow with 10,000 distinct inputs summed them to 49,995,000 and
  passed offline inspection. Its plan occupied 891,937 bytes and its request
  940,995 bytes. Linux ran 4,097 short arguments but rejected one 140,000-byte
  argument on a 4 KiB page host. Remove the 1,024-file, 4,096-argument and
  1 MiB command, ordered plan and expansion source checks. Linux decides at
  launch with the actual environment. Report `E2BIG` without retry. Plans and
  source still need memory. Revisit manifests if staging or metadata costs
  dominate high fan-in runs.
- Manager diagnostics read only a regular log's tail. Capturing two 16 MiB
  streams with scratch spill used 2.9 MB of peak traced recorder allocations.
  The child RSS measurement excludes the wrapper. A tmpfs scratch directory
  consumes memory even when Python allocations stay low.
- Shallow Poisson verification checked 128 MiB under a 96 MiB process
  address-space limit. Deep checks stage one file at a time and still need
  numerical arrays in memory. Both paths agreed on five archived meshes.

## Observable changes and operating costs

- **Record reads and writes.** Count JSON containers from the root, skipping
  brackets in strings, before invoking the recursive decoder. Convert large
  integer tokens through exact decimal arithmetic. This preserves canonical
  bytes and Lean literals even when Python permits only 640 digits. Neither the
  CSV reader nor the integer codec changes process-wide settings. Readers
  reject excessive nesting or integer length with `invalid_json` for record
  JSON. Writers refuse unrepresentable values with `invalid_value`.
- **[Selection](../selections.md).** Allow temporary space for the larger of
  the CSV table and CSV roster. A failed copy reports `io_error` and cannot
  publish partial results. The reader retains keys and requested cells, which
  can themselves be large. Review caches four table and column combinations.
  Different columns can require another scan. Selection refuses more than
  10,000 readings before roster expansion. A roster exceeding 10,000 keys
  reports `invalid_roster`. Coverage still requires exact agreement. For
  mismatches the message gives counts and the details sample up to 1,000
  missing and 1,000 extra keys.
- **[Launch](../running.md) and [preview](../agents.md#run-an-experiment).** Remove
  `max_files` from the preview response. Linux counts the environment and
  imposes both per-string and aggregate constraints that depend on the
  execution host. Local launches report `launch_failed` for `E2BIG`. Check step
  stderr for a remote rank. Pass long lists through a staged file. Operators
  must still provide enough memory to parse plans and compile expansion source.
- **[Diagnostics](../pools.md).** Spill retained pipe prefixes to temporary
  storage before the combined capture grant. The storage budget charges
  retained bytes at capture. Scratch space is additional. Stream overflow still
  makes an otherwise successful workflow step an `output_error`. Look up stderr
  by execution and verify its entire digest while keeping only the excerpt. A
  symlink or pipe at the manager log path produces a diagnostic error. The log
  excerpt never establishes scientific support.
- **[Poisson verification](../../praxic_evidence/poisson_check.py).** Shallow checks hash every
  HDF5 byte and keep the eight-byte signature. Deep checks open a verified
  private copy, so allow scratch space for the largest HDF5 file in addition to
  memory for numerical arrays. Neither path modifies the evidence store.

## Retained limits and reasons to revisit them

These are local measurements, not guarantees of performance. Allocation figures
from Python tracing exclude native allocations and kernel caches.

| Boundary | Reason and review condition |
| --- | --- |
| 256 nested JSON containers and 4,300 digits per stored integer | Bound parsing and conversion before host stack size or Python integer settings decide validity. A 700-digit record previously failed at a Python setting of 640. The range covers the largest supported scaled reading and Python's usual 4,300-digit range. Revisit for a concrete deeper document or larger exact result. |
| 1,024 decimal coefficient digits, absolute exponent 2,048 and scale up to $10^{1024}$ | Bound exact arithmetic and expansion of short exponent notation. Converting 100 boundary values took 0.009 seconds. Reassess the combined output size before extending any factor. |
| 10,000 readings, 16 key columns and 4,096 values per list | A narrow preview grew from 2.1 MiB at 1,000 readings to 20.6 MiB at 10,000. Each reading embeds its key and selection metadata. Keep the width and list limits provisionally until a wider workload measures publication and replay costs. A complete roster needs at least one reading per key. |
| 128 direct premises, 16,384 proposition characters, 128 nested parentheses and 1 MiB generated proof module | Provisional bounds on the short proof interface and repeated validation. Resolving 128 simple premises took 0.040 seconds. Tokenizing a full-length proposition took 0.039 seconds. Wrapping a near-limit term used 4 MiB of traced allocations. These measure Python processing only. Revisit with a real larger proof and compiler measurements. |
| 16 GiB virtual address space per Lean process | A small Lean 4.37 import mapped about 9.74 GiB at 1.43 GiB RSS. 4 GiB failed the inspector build and 12 GiB failed broader fixtures. 56 Lean tests passed at 16 GiB. Keep lower inherited limits. Revisit with larger projects or another release. Aggregate resident memory needs a host cgroup. |
| 90-second default Lean deadline, 64 MiB per file and 512 MiB temporary filesystem | Bound runaway work and scratch writes independently of memory. Review against representative compile times and generated files. |
| 16 MiB per diagnostic pipe, spill above 64 KiB, excerpts of 4,096 bytes and 40 lines | Bound retained diagnostic storage, buffer one pipe read and keep failure reports small. Revisit if diagnostics become research data. Declare those as output files today. |
| 4 MiB Adiak snapshot | Bound a process-supplied metadata document. A synthetic 4 MiB text value took 12 MiB of traced allocations to read and decode. Revisit with a larger real library inventory. |
| 4,096 path bytes, 255 per component and 256 characters per capture token | Keep staged names within the local Linux path conventions and request identifiers small. Host filesystems may impose tighter limits. Revisit for a new filesystem or token format. |

Explicit job, timeout, retry, allocation and storage budgets remain operator
choices. Uniqueness, provenance, digest, scope and completeness checks still
apply regardless of scale. D39's historical receipt identity remains intact. No
existing data is rewritten. Old documents deeper than 256 containers or records
written with a relaxed integer setting beyond 4,300 digits require their
original reader.

## Earlier pending limits from D38 (resolved by D39 and D45)

At the time of [D38](../decisions.md#d38-stream-declared-files-and-budget-actual-capture-sizes),
these fixed thresholds were flagged as unmeasured:

| Historical behavior at D38 | Resolution |
| --- | --- |
| Expansion decisions got 30 seconds and reserved at most 64 MiB (unenforced). | Resolved in [D39](../decisions.md#d39-verify-recorded-allocations-independently-of-scheduling-choices) (explicit per-task expansion timeout and memory). |
| Ordered plan JSON and native expansion source had a 1 MiB cap. | Removed in [D45](../decisions.md#d45-separate-evidence-validity-from-execution-resources). |
| Requests limited file counts to 1,024 and command lines to 4,096 arguments and 1 MiB. | Removed in [D45](../decisions.md#d45-separate-evidence-validity-from-execution-resources); Linux reports `E2BIG`. |
| The payload accepted up to 65,536 CPU cores. | Resolved in [D39](../decisions.md#d39-verify-recorded-allocations-independently-of-scheduling-choices) (validate against actual assignment). |

## Verification

The offline suite ran 870 tests on each of Python 3.11 and 3.14, with 775
passes, 95 skips and no failures per version. A separate 107-test subset ran
with `PYTHONINTMAXSTRDIGITS=640` on both versions, with 97 passes and 10 skips
each. Real Lean 4.37 and archived Poisson checks are reported above. The Slurm
rank tests used a simulated cluster. Live Slurm launch behavior was not
verified in this review.

To repeat the main boundary checks from the repository root, run:

```sh
PYTHONINTMAXSTRDIGITS=640 python3 -m unittest \
  tests.test_evidence_limits tests.test_selection tests.test_store \
  tests.test_science tests.test_bindings tests.test_instrument_reframe \
  tests.test_poisson_check
python3 -m unittest tests.test_capture tests.test_streaming_artifacts \
  tests.test_native_experiments tests.test_native_pool tests.test_native_multinode \
  tests.test_lean_sandbox
```

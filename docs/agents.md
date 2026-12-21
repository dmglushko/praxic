# Agent guide

Try the [self-contained two-stage example](bindings.md#run-two-stages-and-check-a-reading-offline)
to run a plan and check a CSV reading with Python alone.

Praxic currently supports Linux only. Use Python 3.11 or newer and keep
the project on a local Linux filesystem. On Windows, run Praxic inside WSL.

Use the installed `praxic` command or `python3 -B -m praxic_evidence` from
a trusted source checkout. Point it at an experiment with `--root`. Run
the installed CLI from outside an untrusted project. Global flags precede
the command. Use the full returned ID whenever referring to a record.

If `io_error` says Praxic could not verify `records.db-journal`, concurrent
writes may have outlasted the [journal checks](decisions.md#d43-defer-locking-around-sqlite-journal-inspection).
Let writes settle and inspect the saved state before repeating an operation.
Leave the journal in place for SQLite recovery.

## Operate a worker pool

Use the [pool guide](pools.md) for a runnable example. Keep the project
local. Run launch, accounting and cancellation commands on the host named
in the queue's [controller file](pool-slurm.md#coordinate-launchers).
Use the evidence host for `pool prepare`, `pool publish` and
`pool inspect`. To [save a pool as an experiment](experiments.md#save-a-native-pool),
run `pool save PLAN.json --text TEXT --scope SCOPE` on that host. Use
`pool prepare-saved PLAN_ID DIRECTORY --run-id NAME` to stage the saved
materials for cluster workers. The shared directory contains a frozen plan and a worker
journal. Use `pool plan`, `pool status` and `pool collect --expected FILE`
for read-only checks. Compare the expected task IDs and outputs, inspect
failed and zero-work jobs and retain all attempts. Use `pool sync` explicitly
to refresh Slurm accounting. Use the original revision for experimental
version 1 pool queues. Version 2 records the worker's chosen reservations
and pins the execution defaults in the plan. Investigate `unknown_outcome`
before [retrying](pools.md#reuse-and-failures), even if the storage budget
prevented capture of the interrupted command's diagnostics. A retry cannot
restore the private state of a retired `local_to` allocation. In a
`fail_fast` pool, check that every failure can be retried before
authorizing any retries.
Use `science configure PLAN_ID --settings pool.json` to retarget a saved
pool. Both `pool submit` and an explicit `slurm` option in
[reproduction](experiments.md#save-a-native-pool) can request Slurm jobs.
Use `pool publish DIRECTORY --partial`
for a snapshot of successful branches. Keep failed attempts' captures in
the handoff too. Offline inspection replays the whole journal. If an
older partial snapshot lacks those references, republish from its queue.
A `grant_timeout` means a shortened reservation expired before a usable
extension arrived. Check the attempt and its repeatability before retrying.
A decision cut short by worker walltime can retry without repeating its
successful command. A decision that uses its full `expand_timeout` fails.
Use `pool extend DIRECTORY
--max-allocations N --reason TEXT` before resuming an exhausted allocation
budget. Use `pool cancel DIRECTORY --reason TEXT` to stop new claims and
drain workers, adding `--force` to interrupt running commands.

## Review a handoff

Obtain the expected ID and inventory pin independently. For a file Result,
selection or run, [verify empirical evidence](core.md#verify-empirical-evidence-offline)
and check both integrity and support. For a statement or proof, check the
deduction and its assumptions.
Use `praxic --root copy verify ID --snapshot PIN` for received evidence.
Add `--handoff` for a package from `pack`. These checks rebuild lookups
privately from the records. They leave the source untouched.

For selected files or readings, [preview the transfer](core.md#transfer-selected-files)
before sharing. Verify a lightweight transfer with `verify-export` and
the project. Use `verify-bundle` without a project only for a self-contained
bundle. This mode exposes every pinned record, including unrelated metadata.
Supply the trusted IDs and pin separately in both modes.

For a decision that requires support, use
`review ID --snapshot PIN --require supported` or add `--require supported`
to `verify`. Use `review` only for findings. Both check the complete record inventory and reconstruct the
links before deciding. Plain `review` trusts local indexes even when given
a pin. A successful plain review can describe an unsupported claim.

To use the faster indexed queries or continue research on received data,
run `praxic --root copy rebuild work --snapshot PIN`. Use a new destination.
This checks the record inventory, hashes the archived blobs, checks for
missing referenced files and builds fresh indexes under `work/.praxic`.
It copies the entire evidence store, including unrelated data. It omits
handoff summaries, working files and launch directories. Use `review`,
`status`, `trace` and `impact` on this local project. Read the
[review guide](core.md) for proof-specific gates, external files, fresh
verification, reproduction on a copy and the `praxic/2` JSON protocol.
Use `find` to locate a record. Retain the immutable ID for automation.

## Investigate a scientific conclusion with the lower-level commands

1. Use [the Python interface](science.md) to define experiments, results,
   assumptions and hypotheses. [A worked submission](engines.md#declare-a-file-graph)
   runs a local file graph with explicit recording and reuse criteria.
2. Read `science brief ID` for current assumptions and related notes.
   Use `science symbols ID` to identify the readings behind a formula and
   `science status ID` to check the role, deduction, live support and
   each proof's blocked premises. A supported conclusion may still depend
   on unchecked assumptions. A checked deduction survives the withdrawal
   of a premise even when it loses all current support.
3. Use `science trace ID --files` to see the underlying executions. Use
   `science impact ID` to follow a proposed correction forward, or
   `science impact SHA256 --digest` to find uses of a specific file.
   `science what-if ID1 ID2` previews the effect of losing both sources.
4. On a [rebuilt or trusted copy](#review-a-handoff), pass the independent
   inventory pin to these queries with `--snapshot SHA256`. A pin alone
   cannot check the local indexes. For a fresh kernel check,
   use `science replay ID --snapshot SHA256 --toolchain PATH --require-supported`.
   Ordinary lookups use saved reports. Check unrelated controls with
   `science replay --all --snapshot SHA256 --toolchain PATH`.
   See the [handoff walkthrough](handoff.md) and [replay limits](science.md#verify-a-handoff).

## Work with a Lean project

Use the [ordinary Lean workflow](lean-projects.md) for a file or a directory
of modules. Run imports and replay only with trusted code and libraries.

1. If starting with an observation, use `science export-lean DIR --bind reading=ID`.
   In Lean, import `Praxic` and use `Praxic.reading_eq` to rewrite the value.
2. Run `science import-lean DIR --toolchain PATH`. Add `--target Name=ID`
   to check an independently written theorem against an existing proposition.
3. Inspect `science brief ID`, `science lean-source PROOF_ID` and
   `science catalog --role Assumption --status unresolved`. Add `--math`
   to the catalog to find individual definitions and library declarations.
4. Record the scientific judgement with
   `science support ID --evidence RESULT_ID --reason TEXT` or explicitly take
   the assumption on trust with `science accept ID --reason TEXT`. Check the
   affected statements again. An incomplete proof still requires a proof.

For [several proofs](exchange.md#try-several-proofs-or-group-known-targets),
export known targets together and import once. For alternative proofs of the
same goals, `lean.check_drafts` gives compiler feedback for a batch of trusted
modules without recording evidence. If later attempts depend on the errors,
keep a [Python draft session](exchange.md#adapt-a-proof-after-each-diagnostic)
open and call `session.check(source)` after each edit. Submit the selected
source through a normal import even if the draft compiled.

For one statement and a single proof term, skip writing the project:
`science prove STATEMENT --using ID ... --proof FILE --toolchain PATH`
records the same Lean project, proof and justification. Repeat `--using`
once per premise, in order. The term sees them as `h0`, `h1` and so on.
A rejected term exits 3 and is kept only as a diagnostic attempt.
`science proof-source` with the same arguments, minus the toolchain, prints
the generated module without running Lean.

## Run a saved experiment

Find the plan ID in `science catalog`. Check `science history PLAN_ID` for
previous attempts. To change the [local job limit](engines.md#set-a-job-limit),
use `science configure PLAN_ID --jobs 4`. Its JSON result contains the
derived plan's `id` and saved `jobs`. Run trusted code with
`science run PLAN_ID --run-id NAME`, using the derived ID and a new name
when the plan changes. For an interrupted attempt, let active workers
finish and repeat the original command. Check `placement.peak_jobs` in
version 2 local reports for actual stage overlap. Cached and recovered
results keep the original producer and supply no fresh timing.

## Command reference

`read ARTIFACT` emits raw bytes. For automation, use `--json` to receive
the [version 2 envelope](core.md#use-the-same-operations-through-json)
on stdout even on failure. Artifact bytes use Base64. Inspect `exit_code`
and `causes`, then read `result`. Successful inspection exits 0 even for
a negative or unresolved result. An unsuccessful `run` or `flow run`
exits 1 and invalid requests exit 2. A stale pin exits 5. Check
[launch outcomes](core.md#inspect-a-launch) before any retry.

| Goal | Command |
| --- | --- |
| Create a project or recover an interrupted write | `init` |
| Build a checked local copy | `rebuild DESTINATION --snapshot PIN` |
| Record a process | `run [--cwd DIR] [--code FILE] [--input FILE] [--conditions JSON] [--timeout SECONDS] [--token KEY] [--retry-of EXECUTION] -- /path/to/program ARG ...` |
| Add external evidence | `import FILE` |
| Record a finding or failed idea | `note TEXT [--about ID ...]` |
| Select readings from a file | `capture FILE --scope SCOPE`, `select FILE_ID --spec SPEC_FILE` |
| Dispute a particular record | `object ID --reason TEXT` |
| Record a trusted resolution | `dispose OBJECTION --reason TEXT` |
| Inspect the catalog | `list [--kind KIND] [--in-study NAME]`, `show ID` |
| Retrieve verified bytes | `read ARTIFACT`, `read ARTIFACT --diagnostic` for failed or partial process logs, `read --blob DIGEST` for stored bytes alone |
| Preview, run or resume a workflow | `flow plan PLAN [--run-id NAME]`, `flow run PLAN --run-id NAME`, `flow status NAME` |
| Review or check a finding | `review ID --snapshot PIN`, `verify ID --snapshot PIN [--toolchain PATH]` |
| Follow dependencies | `trace ID [--files] [--snapshot PIN]`, `impact ID [--snapshot PIN]`, `impact DIGEST --digest` |

Repeat `--code`, `--input` or `--about` once per item. File paths for
`run` resolve relative to the child's working directory. Supply the actual
interpreter explicitly, including for scripts with a shebang. Other commands
resolve paths from the CLI working directory. Only use `run` with trusted
programs. A submitted command can modify the filesystem.

A JSON pointer selects a value from a file. Use the empty string for the
whole document, `/0` for the first array item and `/A` for object key A.
Escape a tilde as `~0` and slash as `~1`. See [selections](selections.md).

## Continue an experiment

Start with `list --kind workflow_run` to find the study and run ID. Pass
`--study NAME` before `flow status RUN_ID`. A [local workflow](workflows.md)
can use earlier files or measurements and record why it chose the next step.
Use the same run ID to resume. Use a new ID for a separate experiment.
Inspect `cached` and `drift` before relying on reused outputs.

Pass a separately kept inventory digest with `--snapshot` to check a
question against a known history. A missing blob can change the answer even
if the inventory digest is unchanged.

## Find the studies behind a file version

1. Run `trace ID --files` and select the entry by role and path.
   The `record` field identifies the request or artifact declaring it.
2. Use `read --blob DIGEST` to retrieve archived code or data. This checks
   the bytes against the digest only. Use `read ARTIFACT` to check origin
   and execution success as well. Executables are recorded by digest only.
3. Use `impact --digest DIGEST` to find all references to those bytes, even
   under other names or in other studies. Add `--snapshot PIN` to require a
   known inventory. A reference can be a planned invocation
   or a cache request. Check the execution ID to see what actually ran.

`missing` lists absent record IDs. `missing_blobs` lists absent stored files
on the paths inspected, including premises of affected statements. A file
marked `present` still needs its hash checked. `review` checks the evidence
a finding requires. A missing script might prevent reproduction while
leaving an exact observation of the original output supported.

## Reading an answer

`science status ID` separates whether a deduction checked from whether it
currently holds.

- A statement with an accepted proof is a Conclusion with `deduction`
  `verified`. Its `status` is `supported` while at least one proof has every
  premise live, and `unsupported` otherwise. Without a proof it stays a
  Hypothesis with status `proposed`.
- A new assumption is `unresolved` until a justification accepts it, then
  `accepted`. Historical implicitly trusted premises can be `unchecked`.
  Repeating identical authoring preserves existing decisions.
- `retracted` and `superseded` mark withdrawn versions. A record whose
  evidence bytes are missing or corrupt becomes `unavailable`.
- An `archived` field counts records this version no longer reads, such as
  proofs from the retired checker or runs from a cluster manager. They grant
  nothing. Check them with the revision named in `check_with`.

Each proof lists `blocked_by` and `current`. A checked deduction survives
the withdrawal of a premise even when it loses all current support. A
corrupt data blob affects only paths that read that blob. A missing file
without an independent inventory may be undetectable. Follow `trace` and
`impact` edges from the supplied root to the next record. See
[limitations](architecture.md) before relying on a result outside its scope.

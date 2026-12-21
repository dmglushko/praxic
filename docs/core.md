# Review and build evidence with Praxic

Try the [self-contained two-stage example](bindings.md#run-two-stages-and-check-a-reading-offline)
to run a plan and check a CSV reading with Python alone.

Use the installed `praxic` command or `from praxic_evidence import client as px` from a trusted directory.
Pass the project directory containing `.praxic` as `--root`. Opening a project
does no work. The first write initializes a new store. Use full IDs for automation.

## Start with a finding

Get the statement ID and inventory pin from the sender independently of the files.
A pin identifies the visible scientific record inventory. It cannot tell you
whether another copy has later withdrawals, whether the sender omitted history,
or whether all bytes are still available.

For an untrusted copy, start with `praxic --root copy verify "$claim" --snapshot "$pin"`.
Use `--handoff` to check a package's summaries and complete archive as well.
Verification derives its own indexes from checked records. A successful
check leaves the sender's indexes untouched. Before relying on ordinary
queries, [rebuild a local copy](agents.md#review-a-handoff) or use a
project whose indexes you trust. The commands below assume a trusted copy.

```sh
praxic --root copy review "$claim" --snapshot "$pin"
praxic --root copy --json review "$claim" --snapshot "$pin" --include paths,legend
praxic --root copy trace "$claim" --snapshot "$pin" --files
praxic --root copy impact "$reading" --snapshot "$pin"
praxic --root copy what-if "$reading" "$assumption" --snapshot "$pin"
```

`review` validates saved receipts and rechecks linked bytes and built-in
measurements. It never runs Lean or a numerical worker. Read three parts of the
answer separately.

* **Deduction** describes saved proof outcomes. Each `paths` entry names a
  proof, its justification, target, direct premises and any conditions.
  Incomplete and unavailable proofs have no force. A rejected proof term is
  only a diagnostic attempt and never appears as a path.
* **Support** asks whether the requested root has a live argument at this pin.
  Objections, withdrawn premises and missing decisions can disable an accepted
  deduction. Check `blocked_by`, `blockers`, `decisions` and `assumptions`.
  An `unchecked` assumption with `legacy_trust` can still support a proof
  without any recorded acceptance. This applies to historical authored
  records where `requires_decision` is absent or false. Both authoring APIs
  now set it to true. Repeating an identical assumption in the same study
  returns the existing ID, which can already be accepted. The JSON
  `assume` response includes the current `status` and `usable` flag. In
  Python, check `p.status(assumption)`.
* **Evidence** reports verified digests, missing or corrupt blobs, issues and
  external data. The manager validates an entire run when reading one output.
  A missing sibling therefore blocks even an intact selected output.

Expand with `--include paths,legend,source,evidence` or `--include all`.
`paths` adds upstream arguments and transitive readings. For ordinary Lean,
`reading_roles.readings` distinguishes a path to the generated value equality
from a mention of its symbol. A previous theorem is a separate argument.
Proofs from `p.prove` are Lean projects too and report the same roles.
`legend` explains each reading and its source. `source` retrieves the exact
checked Lean module. `evidence` lists
file references and unexamined digests. In `symbols`, `results` lists explicit
readout and quantity symbols and `groups` lists ordered group references
in a theorem type. The proof body can use further readings. A file in the archive or a note about
an experiment need not be a premise.

```python
from praxic_evidence import client as px

p = px.open("copy")
r = p.review(claim, snapshot=pin, include="all")
for route in r.paths:
    print(route.proof, route.outcome, route.current, route.blocked_by)
for entry in r.legend:
    print(entry.case_id, entry.metric, entry.value, entry.unit, entry.source_id)
    print(p.impact(entry.id, snapshot=pin).records)
```

If the name is all you have, try `praxic --root copy find QUERY` or
`p.find(query, kind="science_statement")`. `p.get(id)` returns a typed handle.
Use `.id` to cross project boundaries and `.record` for the immutable record.
`p.label(handle, "display name")` appends a lookup name without changing the
object. Names can accumulate. Exact lookup refuses ambiguity. An ungated review
shows the resolved ID. A label changes the inventory, so obtain a new pin
after writing one. `p.snapshot()` and `praxic --root copy snapshot` report the
local inventory. They cannot authenticate the sender.

When a Lean declaration, its proof and its statement share a name, lookup
selects the statement. Distinct declarations remain ambiguous. Named lookups
through `get`, `trace`, `impact` and `status` return both `display_name` and `id`.
Name resolution and the following query share one view. A name search
still scans record bodies, so keep the ID for subsequent calls.

A short review prints the current verdict and any failed gate first. The claim
and formal proposition follow under their own labels. The terminal escapes
control characters and indents continuation lines. It shows up to 12 lines
and 1,200 characters of the proposition. Use `--json` for the complete text.
Treat project-supplied descriptions as untrusted. The generated handoff
escapes Markdown and bare links in prose and flags hidden characters in
Lean source. The `science brief` command also escapes control characters in
supplied text.
Regenerate older handoffs from a trusted project at the same pin if their
derived summaries differ under this format.

When a selection cannot be rechecked, inspect `p.get(id, raw=True).record` or
`p.legend(id, raw=True)` for the recorded values. Neither checks the source
bytes. A normal selection lookup still rechecks the readings.

## Preview an exact correction

Use the same study, inventory pin and reason for the preview and publication.
The reason is part of the decision ID. A reinterpretation acknowledges
specific withdrawals. Repeating one of them leaves it usable. A different
reason creates another withdrawal and can block that interpretation too.

```python
pin = p.snapshot()
change = px.Retraction(root=file, reason="Wrong units", replacement=corrected_file)
impact = p.preview_change(change, snapshot=pin)
print(impact.decision, impact.already_recorded, impact.newly_blocked_readings)
print(impact.newly_blocked_interpretations, impact.lost_arguments)
# After reviewing the impact, publish explicitly.
record = p.retract(file, reason=change.reason, replacement=corrected_file, snapshot=pin)
assert record.id == impact.decision
```

Omit `replacement` for a simple withdrawal. Use `px.Discredit(root=file,
reason="Failed calibration")` and `p.discredit` for an acquisition. The
preview rebuilds a private inventory, checks saved receipts and reports
each lost or surviving argument by justification ID, including separate
uses of one proof. Survivors cover the whole inventory. Inspect `issues`
for already unavailable evidence. The preview never runs a prover or worker.
`what_if` simulates omissions and cannot predict a specific decision.

```sh
praxic --root copy preview-change retract "$file" --reason "Wrong units" --replacement "$fixed" --snapshot "$pin"
praxic --root copy preview-change discredit "$file" --reason "Failed calibration" --snapshot "$pin"
```

The JSON operation is `preview_change`. Pass `snapshot` and a `change` object
with `kind` (`retract` or `discredit`), `root`, `reason` and optionally
`replacement` for a retraction. The separate `retract` and `discredit`
commands take the same arguments after the action.

## Understand stage effects

`preview_change` and `what_if` report `stage_effects` for newly blocked plans
and affected executions. `impact` can show the paths for a saved input without
making a decision (`plan_blocked` is null). A blocked plan's `preview()`
shows its initial recipe and unavailable inputs.

```python
for effect in impact.stage_effects:
    print(effect.plan, effect.run, effect.plan_blocked, effect.uncertainty)
    for name, stage in effect.stages.items():
        print(name, stage.effect, stage.path, stage.dependencies)
```

A `direct` stage receives the affected input. A `downstream` stage depends
on one through output references or an expansion decision. Each path
starts at a source ID and lists one shortest chain of stage names. Inspect
`inputs` and `dependencies` for additional paths through a join. A
`plan_only` stage shares the plan without such a path. Withdrawing July
weather can block January work in that plan even if January uses separate
inputs. The entire plan stays blocked, including every stage's outputs.

`basis` distinguishes a saved recipe from a checked execution. The latter
includes the execution ID, original producer and any recorded expansion parent. A cached
stage can lose its producer even when its submitted input is an independent
acquisition of the same bytes. In that case `plan_blocked` can be false,
`via` can be `producer`, and unrelated stages show `no_path`.
Check `uncertainty` and `unknown` when a receipt is missing, a run is
incomplete or future branches are undecided. Any staged input could affect
every output of that stage. These reports cannot establish what a program
actually read or predict reuse after substitution.

## Verify empirical evidence offline

Use a full file Result, reading, selection or manager run ID and an inventory pin
obtained independently of the copy. Open the received project directly.

```sh
praxic --root copy --json verify "$selection" --snapshot "$pin"
praxic --root copy verify "$file" --snapshot "$pin" --require supported
praxic --root copy verify "$run" --snapshot "$pin" --include evidence
```

```python
reader = px.open("copy")
one = reader.verify(reading_id, snapshot=pin, require_support=True)
print(one.value, one.source, one.dependencies)
checked = reader.verify(selection_id, snapshot=pin)
print(checked.integrity, checked.support, checked.coverage)
for reading in checked.readings:
    print(reading.alias, reading.value, reading.id)
```

The check rebuilds the inventory privately, hashes linked blobs and checks
complete producing runs including sibling outputs. It follows staged inputs
of both the selected request and the actual producer through cache hits.
`artifacts`, `requests` and `runs` identify those links. For a single reading
it re-extracts the value and checks its dependencies, including a declared
CSV roster. Its `not_run` list names the checks left to a selection
(`selection_members`, `selection_order` and `group_coverage`).
Verify a selection separately for membership, ordering and group coverage.
Withdrawing a different member can block the group while this reading
remains supported.
Coverage remains unknown for CSV without a roster. A run check covers the
recorded execution, its plan and staged acquisitions. Withdrawing an
output interpretation leaves the underlying run intact.

`integrity` and `provenance` describe the saved evidence. `support` and
`blockers` describe decisions at this pin. A retracted file can pass the
integrity check. Request support to reject it with exit 3. Missing archived
bytes and damaged bytes both fail with exit 5, with separate diagnostics in
`causes` and `evidence.failed_blobs`. External files are listed separately,
and only caller-supplied paths are opened. See the external file options below.
A failed gate raises `px.GateError` with the report in `error.result`.
`checked` and `not_run` describe the extent. Empirical verification never
runs workers, reproduces the calculation or invokes Lean. Proof and package
options apply only to findings.

## Transfer selected files

Choose one or more distinct file Result or selection IDs. Use a fresh
destination outside the source project, with an existing parent directory.
Both interfaces use the same canonical JSON manifest.

```sh
praxic --root project export-evidence transfer "$file" "$selection" --snapshot "$pin"
```

```python
sent = p.export_evidence([file, selection], "transfer", snapshot=pin)
print(sent.manifest.entries[selection.id].readings)
```

The lightweight export needs the pinned project for verification. It
writes `manifest.json` and `blobs/<sha256>` for each selected file or
selection source. Include a separate roster explicitly to send its bytes.
The `praxic-empirical/1` manifest keeps distinct entries for equal bytes,
including scope, acquisition, output, producer, inputs, support and
ordered measurements. Follow node request IDs in `runs` to `requests` for
the staged inputs of a cache hit and its producer. External declarations
appear in `external_not_included`. No external file is copied. Review names,
paths, scopes and decision text for sensitive information before sharing.

### Check a lightweight transfer

Obtain the exact ID set and snapshot independently. Keep the received
directory idle during verification. The checker derives the expected
canonical manifest from the project, compares it byte for byte, hashes
every payload and rejects missing files, extras, links and special files.
It never uses a manifest path or ID to choose what to open.

```sh
praxic --root copy verify-export transfer "$file" "$selection" --snapshot "$pin"
```

```python
verified = px.open("copy").verify_export([file_id, selection_id], "transfer", snapshot=pin)
print(verified.support, verified.verified_blobs)
```

Add `--require supported` or `require_support=True` to require support
for every entry. The checker reads no external files. Missing external
support requirements remain unresolved.

### Transfer without a source project

**Check exposure before sharing.** A self-contained bundle includes every
record covered by the pin. This can disclose unrelated paths, notes, command
arguments, scopes and decisions even though unrelated blobs stay behind.
Choose the lightweight mode if this disclosure is unacceptable.

```sh
praxic --root project preview-export "$selection" --snapshot "$pin" --self-contained
praxic --root project export-evidence bundle "$selection" --snapshot "$pin" --self-contained
praxic verify-bundle bundle "$selection" --snapshot "$pin" --require supported
```

```python
ids = [selection.id]
preview = p.preview_export(ids, snapshot=pin, self_contained=True)
print(preview.total_bytes, preview.inventory.by_kind, preview.records_outside_check)
p.export_evidence(ids, "bundle", snapshot=pin, self_contained=True)
checked = px.verify_bundle(ids, "bundle", snapshot=pin)
print(checked.completeness, checked.integrity, checked.provenance,
      checked.measurements, checked.support, checked.reproduction)
```

The preview runs the same checks without writing an export. Omit
`--self-contained` to preview a lightweight transfer. Sizes are exact file
lengths before compression, excluding filesystem overhead. Each digest
counts once and can have several reasons in `blobs`. The inventory summary
includes record counts by kind. `records_outside_check` counts exported
records the selected checks did not open individually. Other records read
during verification may also disclose unrelated information.

The bundle adds `records.jsonl`, one canonical record body per line in
ascending content ID order. It includes the entire pinned inventory.
Retired verdicts have never been part of that pin. The blob directory
contains the selected sources and evidence read during verification,
including rosters, upstream inputs, code, cache captures, receipts and
required siblings. External files, working trees, queues, executables
recorded only by digest and unrelated blobs stay outside the bundle.

On the receiving machine supply the IDs and pin independently. No project
is needed. The checker hashes and decodes each record, checks the pin,
reconstructs links privately and repeats the empirical checks before
comparing the manifest and exact file set. Omitting a withdrawal breaks
the pin. `completeness` describes the transfer's contents. A selection's
`coverage` separately describes the rows it checked. Neither ensures
scientific validity, proves the supplied pin is recent or reproduces a run.
Use an idle directory, with no symlinks in the path. Allow private scratch
space for the inventory and CSV checks. The checker does not import data.

## Ask a precise question

An ungated read can succeed while the finding is unsupported. When a later
decision requires support, use `--require supported` or
`p.review(claim, snapshot=pin, require_support=True)`. This checks every
record against its ID, matches the inventory to the supplied pin and
reconstructs links privately. A missing entry in a local index can no
longer hide a withdrawal from this decision. The check costs more than
ordinary inspection and leaves the local indexes unchanged.

Both `verify` and a gated `review` include `record_inventory` in the
report's `checked` list. A plain `review` with `--snapshot` checks the list
of IDs and relies on local indexes. Use the following commands to choose
which findings the gate must check.

```sh
praxic --root copy review "$claim" --snapshot "$pin" --require supported
praxic --root copy review "$proof" --target "$claim" --snapshot "$pin" --require supported
praxic --root copy review "$claim" --snapshot "$pin" --require supported --also "$extra"
```

The first accepts any surviving route. The second selects a specific proof and
checks its target. When a proof has an application to a different target, use
that application's justification ID. The third also requires a separate
finding. Repeat `--also` as needed. All roots must pass at the same pin. A
substitute proof of an aggregate can omit an earlier subclaim.

`verify` requires a pin. It checks linked evidence and can also check a complete
package, hash external files or execute Lean. **Compiling Lean can run code.**
Only supply `--toolchain` for trusted sources and an explicitly trusted toolchain.

```sh
praxic --root copy --json verify "$proof" --target "$claim" --snapshot "$pin" \
    --toolchain "$toolchain" --require fresh
```

Use `--require fresh` or `require_fresh=True` to make omission of the toolchain
an error. A support gate with `--toolchain` also requires a fresh confirmation.
Without `--toolchain`, the deduction comes from saved receipts. With it,
check `replay.proofs`, `replay.integrity`, `replay.live` and the exit code.
On each path, `outcome` and `current` describe the saved receipt at this pin.
Use `fresh_outcome` and `fresh_current` for the replay of that exact application.
If the checker is unavailable, the report preserves `recorded_support` and
returns `support="unconfirmed"`. Supplied external files are checked both
before and after replay. A change can invalidate support even when the proof checks.
A failed tactic or timeout establishes no negation. A theorem proving the
negation of a proposition is a separate finding with its own premises.
For a target exported through `targets`, check the negative theorem's proof ID
with `--refutes "$claim" --require fresh`. A negative theorem never becomes a
proof of the positive target.

```python
try:
    result = p.verify(proof, target=claim, snapshot=pin, also=[extra],
                      toolchain=toolchain, require_fresh=True)
except px.GateError as error:
    print(error.exit_code, error.result.causes, error.result.also)
except px.Error as error:
    print(error.code, error.message)
```

| Exit | Meaning |
|---|---|
| 0 | All requested conditions met |
| 1 | Operational failure |
| 2 | Invalid request |
| 3 | Unmet condition or failed scientific check |
| 4 | Incomplete check, such as an unavailable toolchain |
| 5 | Integrity failure, wrong target or pin mismatch |

Both `trace` and `science trace` return 5 for a stale snapshot. A failed
manager returns 1. JSON flags require booleans. A null verification
toolchain requests an offline check. Malformed stages return 2.
Malformed CSV data, failed coverage and unusable selections return 3.
A failed Lean build with no verdict returns 4. A missing blob linked from
an existing file or a handoff for a different root returns 5.

Check the exit code, returned schema, root, target and pin. In a combined
request the highest failure code wins. Inspect every cause. Treat crashes,
unexpected output and missing responses as failures.

## Author a study

The [runnable example](../examples/science/core.py) saves a plan, launches
one local stage, selects its output and, with `--toolchain`, proves a bound, exports
a complete handoff, replays the proof on the copy and previews a withdrawal.
Run from an installed environment and give it a new directory.

```sh
python3 examples/science/core.py /tmp/new-study --toolchain "$toolchain"
```

Keep a scoped file as a plan input. A `File` dependency preserves withdrawals.
Using `file.artifact` explicitly requests bytes alone. A discredited acquisition
also blocks derived uses of those bytes. Reusing an import key requires the
same digest, origin and scope. Omitting it records a new acquisition and
returns possible matches. Equal values cannot identify instruments.

```python
p = px.open("project", study="lab")
source = p.capture("data.json", scope="batch", origin="instrument A", key="sample-1")
data = p.select(source, case="one", fields={
    "lo": px.decimal("/low", unit="ticks", scale=100, rounding="floor"),
    "hi": px.decimal("/high", unit="ticks", scale=100, rounding="ceil"),
})
print(data["lo"].value, data["hi"].legend())
print(source.provenance())
```

* [Workflow bindings](bindings.md) describe `p.plan`, `plan.preview()`,
  `plan.run(name)`, `plan.history()` and `run.file(node, output)`.
  Keep `run.id` and check the original producer and reuse state before using
  timing. A scheduling decision has no logical force in a later proof.
* [Saved worker pools](experiments.md#save-a-native-pool) use `p.pool_plan`
  with `px.Task` and `px.WorkerClass`. Use `plan.run(name)` locally or
  `plan.prepare_pool(name, directory=queue)` to stage a Slurm submission.
* [Selections](selections.md) cover workflow manifests, JSON pointers, keyed CSV
  and independent rosters. `p.preview_selection` checks without publishing.
  Use `expected_sha256=` on either selection operation to require trusted
  source bytes. `p.diff(old, new)` separates key, value, method, unit, scale,
  scope and source changes. `readout_equal` compares the stored integers.
  `value_equal` compares exact ratios of integers to scales. Check `unit_equal`
  separately. Reopen a group by ID to recheck the full selection.
* [Lean exchange](exchange.md) covers readable aliases, ordered lists and
  triples, target-only repair and proof-first import. For a keyed selection use
  `a = p.lean.aliases(data)` to get legal Lean names and groups in stored order.
  The default prefix includes the selection ID so independent selections can
  be combined. Choose distinct short prefixes explicitly for readable proofs,
  for example `prefix="trial"`. A refused export leaves the inventory unchanged.
  Pass `a.names` and the desired lists of aliases to `p.lean.export`.
  `p.lean.import_project` returns the declaration details, proof handles,
  assumptions and justifications. `record_failure=True` preserves diagnostics.
* `p.state(text, proposition, scope=...)` and `p.assume(...)` take ordinary Lean
  propositions. Pass `language="restricted"` for the restricted [proposition language](science.md#formal-language-and-trust),
  which `p.prove(target, term, using=[...], toolchain=...)` can check with a
  single Lean term. `p.proof_source(...)` shows the generated module.
  `px.readout(reading)` names a recorded integer. `px.quantity(reading)` names
  an interpreted quantity. Supply the premise that relates them explicitly.
* New assumptions require `p.accept(a, reasoning=...)` or
  `p.support(a, evidence=[...], reasoning=...)`. A `p.draft(decision, new_assumption)`
  copies an active decision for editing. Reviews list relevant drafts in
  `drafts`, including whether the original decision was withdrawn. Drafts
  grant no support. `p.retract` withdraws a version. `p.reinterpret` needs a
  reason. `p.discredit` blocks a source occurrence across interpretations
  permanently under `occurrence/v1`. Inspect historical bytes with
  `p.file(id).read_bytes()`. A note provides context only.

## Transfer and reproduce

`p.pack(claim, destination, snapshot=pin)` or the command below copies the
**whole project inventory**, including unrelated records and potentially
private materials. Use an idle project and a new destination. Keep the
trusted root and pin separately. The package records the selected root in
`root.id` and the matched statement in `conclusion.id`. A package can also
carry an unproved proposal for repair or a rejected control. The filename
does not imply acceptance. If you packed a specific proof, pass that proof ID
to the handoff check. The package includes a human guide and a machine index.
Check both against the archived evidence before relying on them.
For discovered Lean theorems the default title can be just a name.
Use `p.note(description, about=[claim])` before taking the pin to explain
the application and its limits. The human guide lists these notes separately
from the proof, its defining module, the declared origins and ordered groups.

```sh
praxic --root project pack "$claim" copy --snapshot "$pin"
praxic --root copy verify "$claim" --snapshot "$pin" --handoff --require supported
praxic --root copy reproduce "$run" scratch --snapshot "$pin" --name repeat \
    --selection "$selection"
```

`reproduce` checks the inventory and reconstructs external requirements
before running trusted saved code on a new copy. It requires fresh producers
and compares each output digest. Supply one or more selection IDs for logical
comparisons. A selection must come from an output of that run or a single-run
manifest projected from it. Before creating the scratch copy, Praxic checks
that each selection has unique pairs of case (or CSV key) and metric.
Different aliases or rounding rules do not distinguish these pairs. If
`ambiguous` names two aliases, put them in separate selections or assign
distinct metrics when they represent different quantities. The comparison can report different values after a
successful execution. Inspect each comparison before drawing a conclusion.
Repeating a local analysis says nothing about whether an outside acquisition
was repeated or independently witnessed.

Record outside files explicitly. For example, use
`ext = p.external(claim, name="raw", path="raw.bin", required_for=["audit"])`.
You can instead provide `sha256` and `size`. Praxic stores the digest and
length. It never fetches a file or follows a locator from a project.
Supply your own path with `--resolve "$external_id=$path"` or
`resolve={ext.id: path}`. Use `verify --audit-external` for audit requirements.
A `support` requirement blocks the linked argument until verified. A
`reproduce` requirement on a run, its input or plan is checked before and after the
rerun. These files are prerequisites. Only declared workflow inputs are staged.
Omitting roles declares optional context. A digest check does not repeat the
experiment.

## Use the same operations through JSON

`praxic --root copy --json api request.json` reads one request. Omit the
filename to use standard input. Requests can write files or launch code.
Only run requests you trust. Run `praxic api --describe` to list all
operations or `praxic api --describe verify` for one operation's required
arguments and defaults. The Python equivalent is `p.describe("verify")`.
Discovery never opens the project or executes an operation.
Each description gives the required arguments, defaults and accepted JSON
types. `access` distinguishes reads from writes, including writing a new
destination. `execution` is `never`, `always` for operations that request
execution, or `if_toolchain` for verification. A launch may recover completed
work or hit the cache. `project` distinguishes `none`, `create` (can initialize
a project) and `existing`. Only the last sets `requires_project` to true.

Use full IDs in place of handles. Stage and policy objects use their JSON
fields. Specify `language` as `lean` or `restricted` when authoring. Use
`toolchain` for a trusted compiler path. Pass `require` as null for no gate,
`supported` to require live support, or `fresh` for verification with an
explicit toolchain. Python methods still take `require_support=True` or
`require_fresh=True`. The protocol rejects both of those keyword names.

```json
{"schema":"praxic/2","operation":"find","args":{"kind":"science_statement"}}
```

`p.request(request)` and the CLI return the same envelope. Read the five
fields `schema`, `operation`, `exit_code`, `causes` and `result`. For example,
after verifying a reading, inspect `result.value` and `result.supported`.
Failed gates preserve the assessment under `result`. A malformed request
returns null there. Version 1 requests are rejected. The global `--json`
option also wraps utility commands such as `science.trace` and `pool.publish`
and sends errors to stdout. Only operations listed by discovery accept
requests via `api`.

```python
reply = p.request({
    "schema": px.SCHEMA, "operation": "verify",
    "args": {"root": reading.id, "snapshot": pin, "require": "supported"},
})
if reply.exit_code:
    print(reply.causes, reply.result)
else:
    print(reply.result.value)
```

Handles have `id` and `kind`. Use `get` for the full record and `read_file`
for Base64-encoded bytes. Capture reports `reused` and `occurrence`.
The JSON reader rejects duplicate keys, floats and nonfinite numbers.
File selectors handle decimal measurements exactly.

## Inspect a launch

Use `praxic --root project --json launch PLAN --name NAME`, the `launch`
operation or `run = plan.run(name)`. Python keeps the launch report on
`run.launch`. In JSON read it under `result`. Keep the submission ID, run
name and plan ID. Each successful node identifies the selected request and
the `original_producer`, including its execution and producing request.
`cached` identifies cache reuse. `recovered` identifies work recovered for
the same submission. Both can apply to one node. Only fresh executions enter
`fresh_timings_ns`. A manager's elapsed time measures coordination too.

An `execution_failed` result has evidence of failure. `unknown_outcome`
means that work might have finished. If storage or integrity errors prevent
confirmation during launch, the JSON response keeps the original error and
exit code, marks the outcome unknown and includes the submission ID and
recorded runs when identifiable. If the manager returned a saved run ID
but inspecting its receipt failed, the outcome is `published`. Keep that
ID and check the run before using its results. Inspect the submission, attempts and
worker records before deciding what to do. Never automatically resubmit
after an unknown outcome, timeout or lost response. In particular a new
name can repeat real work. Use `history`, `run_report` or `open_pool` to
inspect a submission without launching a worker.

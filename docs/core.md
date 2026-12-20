# Review and build evidence with Praxic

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
  without any recorded acceptance. The flag describes a trust rule, not
  the age of a record. The lower-level `Science.assume` now records
  `requires_decision=false`. Historical records can lack that field.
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
Only supply `--lean` for trusted sources and an explicitly trusted toolchain.

```sh
praxic --root copy --json verify "$proof" --target "$claim" --snapshot "$pin" \
    --lean "$toolchain" --require fresh
```

Use `--require fresh` or `require_fresh=True` to make omission of the toolchain
an error. A support gate with `--lean` also requires a fresh confirmation.
Without `--lean`, the deduction comes from saved receipts. With it,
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
                      lean=toolchain, require_fresh=True)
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

Malformed CSV data, failed coverage and unusable selections return 3.
A failed Lean build with no verdict returns 4. A missing blob linked from
an existing file or a handoff for a different root returns 5.

Check the exit code, returned schema, root, target and pin. In a combined
request the highest failure code wins. Inspect every cause. Treat crashes,
unexpected output and missing responses as failures.

## Author a study

The [runnable example](../examples/science/core.py) saves a plan, launches
one local stage, selects its output and, with `--lean`, proves a bound, exports
a complete handoff, replays the proof on the copy and previews a withdrawal.
Run from an installed environment and give it a new directory.

```sh
python3 examples/science/core.py /tmp/new-study --lean "$toolchain"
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
  propositions. Pass `lean=False` for the restricted [proposition language](science.md#formal-language-and-trust),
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
manifest projected from it. The comparison can report different values after a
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
Each takes the keyword arguments of the corresponding project method, with
full IDs in place of handles. Stage and policy objects use their JSON fields.

```json
{"schema":"praxic/1","operation":"find","args":{"kind":"science_statement"}}
```

`p.request(request)` returns the same JSON-compatible answer. Every response
contains `schema`, `operation`, `exit_code` and `causes`. Review and verification
fields are at the top level. Other operations return `result`, with handles
encoded as `id` and `kind`. Use `get` for a full record. Use `read_file` for
Base64-encoded bytes. Capture reports `reused` and `occurrence`. If a key
refers to a withdrawn file, the diagnostic lists available reinterpretations.
The JSON reader rejects duplicate keys, floats and nonfinite numbers.
File selectors handle decimal measurements exactly.

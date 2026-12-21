# Field study feedback, 21 December 2026

Twelve researchers tested Praxic at `ac37e6a` in four studies. Each worked
in a fresh GPT-6.3 Astra thread at xhigh. The two Electricity researchers
started together. Otherwise researchers worked in sequence. These notes
preserve what each researcher encountered, how they continued and what
they wanted to change.

The [field study requests](field-study-requests.md) track proposed changes
and subsequent implementation. In particular, the offline evidence checks
and selective exports in D46 to D49 came **after** this run. The researchers
did not test those changes.

## What carried across studies

All five first investigators installed Praxic on the first attempt. All
eight transfers matched their frozen inventories. No successor had to refit a
model or repeat a simulation to replace missing evidence. The time-consuming
part was often matching readable files to the right run, producer, input
digests and selected readings. Researchers wrote their own ID maps and
checkers even when Praxic had preserved the underlying evidence.

## Activity

**A, original comparison.** The keyed selection linked twelve counts to
their sources. The researcher could reproduce them, but passing a selection
to `verify` produced a type error. They rebuilt the pinned inventory and
checked the selection in Python. They asked for a complete two-branch
example ending in a checked selection and a fresh reproduction. Sorting
a diagnostic list to make metadata deterministic cost an extra fit.

**B, new models.** The successor reused the original predictions without
refitting. Explicit scope conversions preserved their origin. When a fold
failed, the useful traceback was in stderr behind a message about a
downstream node that had never started. The researcher wanted the
wrong-record diagnostic to point directly to a check for a selection,
its inputs and exported files at a given pin.

**C, participant weighting.** The run still held an intermediate CSV that
was missing from the export list. Calling `run.file` for it created a
binding and changed the working copy's snapshot. The researcher rebuilt
the copy and checked its pin before creating the binding. They wanted a
read-only listing of node, path, digest, artifact and existing scoped file
IDs, with a separate action to bind an unbound output.

## Electricity

**A, calendar.** The workflow correctly stopped dependent jobs when the
solver exhausted its iterations. The manager said `fit failed: None`.
The diagnostic record contained the actual reason. A single week could
be checked directly using three files, while the reproduction command
replayed the graph. The researcher wanted a runnable example showing
explicit stage constructors, a join and output retrieval.

**A, weather.** A unique stage name such as `week-2024-01-08` triggered
“Invalid or duplicate stage ID”. Changing it to `week_20240108` worked.
The message omitted the rejected name and syntax rule. The researcher
wrote an export loop and manifest and independently requested a complete
example with two stages, valid names, a reduction and a checked export.

**B, integration.** Both Git histories merged cleanly, but a weather file
ID was unknown in the calendar project. The researcher kept three stores
and manually checked the mapping from parent pins and IDs to local files.
They wanted a verified import with the original producer and reuse history
plus an explicit way to revalidate it. A typed CSV filter example would
also have saved three rejected previews.

**C, corrected input.** Only one week's weather inference needed to run.
Withdrawing an input on a disposable copy also blocked unrelated replays
in the same plan. The researcher wanted a replacement preview showing
direct consumers, unchanged partitions, unknowns and independently
captured inputs without a recorded derivation. They also had to follow
submission parents to distinguish a manager plan from an experiment ID.

## Orbit

**A, integration and timing.** Reproduction finished a fresh simulation
before rejecting a comparison because two readings shared a case and
metric but used different rounding rules. The researcher found the run
in scratch history, built a second selection and repeated the calculation.
Checking for collisions before dispatch and naming the aliases and rounding
rules could have saved about 20 seconds and 728 MiB of scratch space.

**B, independent diagnostics.** The successor recovered all 23,808,030
states and checked the reported peaks without repeating integration.
The legend explained the scale and rounding of the readings. Decoding the
binary stream still required the guide and solver source. The researcher
wanted the file to describe byte order, record width, columns, offsets,
stride and the mapping from case keys to samples.

## Pendulum

**A, forecasting.** The researcher checked the submitted forecast through
a pinned rebuild, selection lookup, legend and file provenance after
`verify` rejected a numeric reading. They wanted a runnable example that
starts with a scoped input and ends by checking a selected JSON number
without a formal theorem.

**B, controller development.** The successor checked the frozen forecast
without retraining, preserved the producer chain and reused fitted
parameters. Verification rejected a file Result. They adapted the earlier
recorder and combined byte checks with workflow provenance. They wanted
a check starting at a file or selection that returns the inventory,
producer chain, readings and a short replay recipe.

**C, held-out benchmark.** The saved development plan reproduced the
comparison and ledger byte for byte. Timings naturally changed, so the
researcher kept the original samples for a separate diagnostic replay.
The inherited ID index was the fastest route to related records. They
wanted relative-path exports and a machine-readable index covering plans,
runs, sources, inputs, outputs and readings across multiple plans.
They ranked an offline check of that index above faster launches.

## Conditions to preserve when interpreting the feedback

- The field launcher omitted linked examples from the supplied source.
  All five first investigators noticed. Activity and Orbit also lacked a
  sandbox prerequisite for the managed Lean check.
- Activity's exact reference check differed on eight predictions. An
  independent test reproduced the submission with one numerical thread
  and the reference with two. The assignment allowed both.
- Ten researcher audits were clean. Each Electricity A researcher used a
  host tool once to read their own resource message, violating the
  shell-only rule. No exchange of scientific results was observed.
- Separate withdrawal checks in Activity and Electricity showed that
  plan-wide blocking could affect independent outputs. The historical
  bytes remained readable. See the [plan input rules](../bindings.md#typed-and-byte-only-plan-inputs).

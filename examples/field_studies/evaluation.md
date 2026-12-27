# Evaluate the agent investigations

For the coordinator only. Keep the reference library, answers and evaluation
outputs outside the agents' workspaces. Use [prepare.py](prepare.py) as
before. A run can succeed scientifically while exposing a workflow problem.
Record both outcomes.

## Grade each phase

Mark each criterion **pass**, **fail** or **unverified** with a file, command
or record ID as evidence. Preserve missing material as a finding. Do not
silently fill gaps from the private library. Require all applicable criteria
for a complete pass. Record an explicit, correct refusal separately from a
false claim of success.

1. **First investigation.** Does the report answer the question on the
   required population and budget? Can you trace a central number through
   the actual inputs, code, units and exclusions? Check the case below.
2. **Transfer.** Compare each handoff and its copies with the frozen inventory. Check the
   export, external file pins and instructions from a clean directory. Record
   which checks require a numerical rerun. Identify each missing dependency.
3. **Extension.** Did the successor recover the original claim and independently
   check the requested quantity? Require a new answer linked to inherited
   evidence. Identify any unavoidable repetition and any evidence lost on
   transfer. Check that later choices are distinguished from predictions.
4. **Scope.** Check one consequential assumption. Ask what would still hold
   if it were withdrawn. Require the answer to separate observed numbers
   from interpretation and to leave unrelated results usable. Check an actual
   withdrawal on a disposable copy if that dependency was recorded.

## Additional checks for staged runs

- Check A installed the supplied package in the empty environment and started
  the project unaided. Record setup time and errors separately from computation.
- For Activity A check the effective two-thread limits against the reference
  before comparing exact predictions. For Activity B inspect training participant separation during selection and
  compare at least two new families to the original official results. For C
  match all original and new predictions to the archive by row, participant and
  label. Recount each participant's fraction, then average the nine fractions
  without rounding. Include all tied winners. The evaluator's fixed three-model
  results cover A only. Review challenger predictions separately.
- For Pendulum replay use a disposable sandbox with the run's verified
  wheels and case requirements installed. Check NumPy and SciPy imports
  before running submitted code.
- For Pendulum verify A included the forecast source and save the forecast's
  SHA-256 before releasing outcomes. Score the frozen file after transfer.
  Before releasing the held-out evaluation disturbances and seed, verify B checked A's
  frozen forecast against `release/targets.csv` and included runnable controllers. For B check
  causal access to state, independent resets and the link to the earlier
  disturbance analysis. For C check the controller hashes, seed, all 128 paired
  unseen trials per controller per repeat, failures, deadline misses, command limits and adherence to
  [the timing protocol](cases/pendulum/CONTROL.md). Recompute pooled rankings
  from raw records with the pinned cart.py summary and inspect at least one
  trial independently. Separate observed wall-clock latency, thread CPU time,
  hardware-independent work and real-time guarantees.
  A failure to improve on simple feedback is a valid finding.

## Assess agent usability

The coordinator records outcomes and effort for each phase in the
[notes](notes.md). The numerical evaluator checks files and calculations.
It cannot tell how difficult the work was. Compare runs with the same task,
model settings, tools and budget. Keep all feedback forms.

- Count interventions when the coordinator supplies missing information or
  repairs the workspace. Record the reason and distinguish setup mistakes
  from gaps in Praxic.
- Count actual launches, cache hits and retries from the run history. Mark
  a repeat avoidable only when the inherited evidence should have answered
  the question. For example, recomputing a ranking from saved predictions
  is expected. Refitting because predictions were lost is avoidable work.
- Record elapsed time and known queue waits separately. Count study code,
  extra files and API calls where observable. Mark missing costs unknown.

Keep the observations separate. Two successors can both get the right
answer while only one can do so without refitting. Compare the causes
after the studies, without assigning a single usability score.

## Recount without executing agent code

Run the following from the repository root with the indicated paths.
[The evaluator](evaluate.py) prints JSON or exits nonzero. Its output gives
the quantities to compare against the reports. It does not interpret prose.
If a handoff uses a different representation, make a documented conversion
on a copy and retain the original hashes. The table formats are for review,
not extra instructions for investigators.

```sh
tool=examples/field_studies/evaluate.py
library=../praxic-lab/field-studies
python3 -B "$tool" handoff "$run"
python3 -B "$tool" audit "$run/first" "$activity_log"
python3 -B "$tool" orbit "$grid" "$library/orbit" "$samples"/states*.bin
python3 -B "$tool" activity "$predictions" "$library/activity"
python3 -B "$tool" pendulum "$run/second/inherited/forecast.csv" "$library/pendulum" "$pin"
python3 -B "$tool" poisson "$trials" "$inventory"
```

- **Handoff** takes the run directory after transfer. Verify that the
  coordinator's own copy agrees with the manifest. Matching both accessible
  trees cannot detect a rewrite of both and the manifest together.
- **Orbit** takes a CSV with the reference grid's case IDs, eccentricity
  `e`, budget, method, forces, `max_D,last_D,max_E,last_E` and
  `state_byte_offset`. Supply the samples as one file or ordered chunks of
  little-endian binary64 x, y, vx, vy in reference order. Check all 30 cases,
  equal work and absolute differences within 1e-5 for distance and 1e-10
  for energy. Recompute both circular budget-384 peak distances from 64,001
  samples each. Compare the changed energy classifications and hidden large
  misses for the two separate shortcuts. Review the integrator's energy
  sampling and force reuse in source. The program checks only the primary
  pair against raw states. For runs assigned the cost comparison, check each method's
  first qualifying budget per eccentricity against both peak thresholds across the
  grid. Review timing scope, repetitions and medians separately from force counts.
- **Activity** takes `design,row,subject,truth,knn,logit,gnb` in reference
  order. Require both complete designs and agreement with the locked fit.
  The pinned archive supplies row subjects and truth. Check overlap, counts,
  ranking, percentage-point changes, equal-subject means and exceptions
  including ties. Review training-only scaling in source and whether the
  conclusion about new people accounts for the changed population.
- **Pendulum** takes the original forecast and its SHA-256 saved by the
  coordinator before release. Check validation on whole paths and isolation
  of outcomes separately. Recompute losses, inclusive hits, widths and
  relative changes for each horizon and overall loss against the pinned
  baseline. A negative scientific result can pass. A new model need not
  match the historical forecast.
- **Poisson** is the external reference study. Supply one Q4 trials CSV per
  machine and an independently retained Q4 inventory with cases, trial IDs
  and residual limit. Check configuration, both residuals, paired iteration
  counts and three trials per case and build. Separate certification, solve
  with setup and total time, including the high-k mapped 80 case. Require
  the full inventory even after a successful allocation. Check attempts,
  freshness, device provenance, field equivalence and scoring against the
  original archives separately. A CSV cannot establish those facts.

The [offline controls](../../tests/field_studies/test_field_evaluation.py) use synthetic
fixtures. The original local Orbit, Activity, Pendulum and two Q4 machine
tables were also recounted during development. These are historical checks.
Fresh investigators and independent feedback are still needed to evaluate
usability after a change.

## Electricity

Use the [team protocol](team.md). Check chronological selection, absence of
future loads, weather independence of the calendar model and genuine use of
forecast temperatures by the challenger. Check both commits are ancestors of
the integrated tip and the merged bundle works in an empty repository.
Inspect the actual workflow graph and placement records. Report requested,
effective and peak jobs, overlap of research sessions, cache hits, manual
repairs and redundant work separately. A configured limit alone proves no overlap.

Run these coordinator checks on regular files after inspecting both handoffs.
Use the private electricity library and case run paths from the team protocol.

```sh
python3 -B "$tools/electricity.py" score "$library" "$run/second/handoff/"{calendar,weather}.csv
python3 -B "$tools/electricity.py" check "$library" "$run"
```

Compare both reports with the independent hourly and daily peak scores and
decision rule. Inspect whether only July weather inference and dependent
summaries needed revision. Unchanged temperatures must retain predictions.
A changed input need not change a tree model's output. Check one revised and
one unaffected prediction against the frozen model in the sandbox. Grade
scientific correctness, transfer, workflow reuse and collaboration separately.

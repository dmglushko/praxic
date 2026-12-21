# Field study coordinator

Use the requested revision or the current checkout. Discover cases there by
listing `examples/field_studies/cases/*/first.md`, the same pattern used by
the launcher. Each parent folder names one study. Run all discovered cases
unless the user selects a subset. Report missing requested cases or an empty
suite explicitly.

Each case has `first.md` and `second.md` for stages A and B. An optional
`third.md` adds stage C. Leave the research questions to the assigned agents.
Record the checkout revision, local changes, agent settings and available budget. Keep every
run outside Git in a new directory under `../praxic-lab/field-runs/`.

Run one case at a time by default, regardless of available agent slots.
Wait for the arbiter to return its notes (including any blocker) and for
the case's researchers and compute jobs to stop before starting the next
case. Overlap cases only when the user explicitly requests it. Even then,
keep other study workloads idle during timing measurements. This limit
applies between cases. Follow each case's instructions for work within it.

Delegate each case to its own fresh arbiter. Give it [arbiter.md](arbiter.md),
the absolute checkout and run paths, case, model settings and budget. Keep
researcher conversations independent. Reserve two researcher slots for Electricity stage A and one otherwise.
If two cannot run together, record the missing concurrency test explicitly.
If nested delegation is unavailable, launch
fresh researchers on the arbiter's behalf and return only completion status
except during Electricity stage A. Relay the resource plan as plain text in
each researcher's own conversation following [the team protocol](team.md).
Never send a thread reference for a researcher to retrieve.
Use no inherited conversation for researchers. Respect host model restrictions.

Collect each arbiter's notes, including blocked stages. Verify each tested source
inventory agrees before comparing cases. Write REPORT.md in the suite directory.
For each study summarize the scientific finding, strongest independent check,
installation experience, what survived transfer, avoidable work and unresolved
issues. Link the evidence and separate limitations of the harness from Praxic.
Compare with prior runs only when assignments and conditions match. Prioritize
improvements supported by concrete examples. Give the user a short summary with
the report path. Never silently rerun a failed investigation to replace its result.

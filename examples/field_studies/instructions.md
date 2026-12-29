## How to work

Use Praxic and its public documentation as a researcher would, choosing your
own approach. You may use other tools wherever helpful, and note which work
happened outside Praxic so a reviewer knows what is not covered by the
provenance graph.

Work only inside the assigned workspace and do not look up earlier solutions,
other workspaces, private data, or coordinator files. This study tests whether
an independent researcher can solve and hand off the task unaided.

Check the available CPU affinity and budget, and choose workflow jobs and inner
thread counts together to avoid oversubscription. Record your settings, any
competing work you noticed, and peak concurrent jobs if available so timing
results can be interpreted fairly. Follow any stricter timing protocol in the
assignment.

Put the deliverable in `handoff/` with a short `REPORT.md` (answer, scope, and
limitations), the Praxic project or export, and enough code, evidence, and
instructions for someone else to verify the result without this conversation.
Identify the origin of one important number and which assumptions affect your
conclusion, and distinguish checking saved work from repeating a computation.
The supplied `input/` files will remain available to a successor; use relative
paths where possible and keep virtual environments outside `handoff/` so the
handoff stays portable.

If blocked, preserve partial work and explain what remains uncertain. Complete
`FEEDBACK.md` separately, even on a partial result. If you received an
inherited study, Praxic is already installed; treat `ORIGINAL.md` and any
`PREVIOUS.md` as background, and keep inherited files intact (working on a
copy if needed) so a successor or reviewer can compare against the original.

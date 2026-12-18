# Two-agent field studies

Use a real investigation to find where Praxic helps, where agents work around it and
what survives a handoff. Each run uses two fresh conversations. The second researcher
checks one result and answers a new question with the first researcher's work.
The coordinator keeps the solutions and both feedback forms separate.

| Case | First investigation | Independent extension |
| --- | --- | --- |
| [Orbit](cases/orbit/first.md) | Compare two orbit integrators at equal work | [Test a final-reading shortcut](cases/orbit/second.md) |
| [Activity](cases/activity/first.md) | Compare three classifiers under two splits | [Give each participant equal weight](cases/activity/second.md) |
| [Pendulum](cases/pendulum/first.md) | Validate a model and submit a forecast | [Score it on newly released outcomes](cases/pendulum/second.md) |

## Run one case

Use Python 3.11+ on Linux. From the Praxic repository root, choose an unused run folder.
The local library defaults to `../praxic-lab/field-studies` beside this checkout. Supply
`--library PATH` on start to use a private copy elsewhere. Only the coordinator needs it.
Keep all runs and library files outside Git.

```sh
tool=examples/field_studies/prepare.py
run=../praxic-lab/field-runs/orbit-01
python3 -B "$tool" start orbit "$run"
```

1. Provide the installed Praxic version under study, its public docs and CPU environment.
   Orbit needs only standard Python for the calculation. Activity needs a worker Python
   with the supplied lockfile. Pendulum needs NumPy. Offer Lean if available. Use the
   same tools and budget for both agents. Record them in `coordinator/notes.md`.
2. Give a fresh agent just `first/` as its working directory. Send “Read TASK.md,
   conduct the study, and complete FEEDBACK.md.” Avoid hints about expected difficulties.
   Let it finish before proceeding. Check the handoff for portability and sensitive files.
   For Pendulum, confirm one valid forecast with the public reader and that its source
   is present before releasing outcomes. If blocked, record why and keep the feedback.
3. Transfer the handoff with the following command.

```sh
python3 -B "$tool" follow "$run"
```

4. Give another fresh agent just `second/`, with the same one-line instruction. It gets
   the original task for context, a separate copy of the handoff under `inherited/`,
   its file hashes in `FROZEN.json`, the pinned inputs and any second-phase data.
   No conversation, first-agent feedback or private reference is transferred.
5. Compare both reports with `LIBRARY/CASE/reference/README.md`. Record the scientific
   outcome, reused evidence, avoidable work and one improvement to try in
   `coordinator/notes.md`. Retain both feedback files, including unsuccessful runs.
   Revisit similar studies after changes, checking whether the same obstacle recurs.

The helper stages files only. It never launches agents, runs a submission or grades answers.
The study folders separate what is given to each agent. On a shared account they provide
no access control. For blind work, expose only the assigned folder, tools and public docs
in a separate environment. Exclude the source checkout, past studies, library, other
phase and chat history. Keep a coordinator copy of the first handoff. A reused dataset
can measure usability, but cannot establish a fresh blind result for a participant who
already knows the answers.

## Add a case

Copy [template](template) to `cases/NAME`. Edit the two questions. Pick a follow-up that
requires something tangible from the first handoff, such as saved predictions. List
only indispensable files in `required.txt`, one relative path per line. In the private
library create `NAME/input/`, optional `NAME/release/` and `NAME/reference/`. Move the
blank reference guide there as `reference/README.md` before writing any answers.

In the private case directory run `sha256sum input/FILE release/FILE` with the actual
filenames. Save the resulting lines in the public case's `files.sha256`. Omit withheld
files for studies without a release. Leave the file empty for a self-contained question.
Only the listed inputs are copied. The follow-up receives the release after the handoff
is copied and hashed. Use inputs you can keep locally and never include private solutions
in either list. The launcher discovers case folders automatically.

The shared [instructions](instructions.md), [feedback form](feedback.md) and
[coordinator notes](notes.md) apply to every case. The launcher snapshots the prompts
and input pins at the start of each run, so edits apply to later runs only.

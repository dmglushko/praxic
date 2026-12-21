# Praxic field studies

Ask an agent with the shared `$praxic-field-studies` skill to “run the field
studies” or name a case. Without the skill, give it the [coordinator prompt](coordinator.md).
The coordinator delegates one [arbiter](arbiter.md) per case. Each arbiter sends
the same [launch prompt](researcher.md) to a fresh researcher for each stage.
The first researcher [installs Praxic](install.md) and starts with no project.
The others get the same source version already installed in fresh environments.

The coordinator runs one complete case at a time unless you explicitly request
parallel cases. It keeps timing measurements separate from other study work.
This is a coordinator instruction. Separate invocations share no lock.

[Electricity](team.md) starts with two independent researchers working in
parallel. Reserve two researcher slots for this case. Each installs Praxic.

| Case | A | B | C |
| --- | --- | --- | --- |
| Electricity | [Calendar and weather forecasts](cases/electricity/first.md) | [Merge and compare](cases/electricity/second.md) | [Correct the weather](cases/electricity/third.md) |
| Orbit | [Accuracy versus work and time](cases/orbit/first.md) | [Test a final-reading shortcut](cases/orbit/second.md) | |
| Activity | [Three models, two populations](cases/activity/first.md) | [Investigate other models](cases/activity/second.md) | [Weight each participant equally](cases/activity/third.md) |
| Pendulum | [Forecast a hidden disturbance's effects](cases/pendulum/first.md) | [Balance a double pendulum](cases/pendulum/second.md) | [Compare decision latency and balance](cases/pendulum/third.md) |

Use the [evaluation guide](evaluation.md) to assess each stage. The separate
[workflow evaluation](../workflow_evaluation/README.md) covers scheduling and recovery.

## Run one case manually

Use Linux with Bubblewrap, Python 3.11+ with venv and pip, and a Python version
with wheels for the selected dependencies. Local Activity runs use Python 3.14.
The private library defaults to `../praxic-lab/field-studies`. Supply `--library PATH`
to start for a different library. Use a new run directory outside Git.

```sh
tools=examples/field_studies
run=../praxic-lab/field-runs/activity-02
python3 -B "$tools/prepare.py" start activity "$run"
python3 -B "$tools/lab.py" setup "$run/first"
python3 -B "$tools/lab.py" check "$run/first" cat TASK.md
```

Launch researcher A. After the arbiter checks the submission, run the following
for B. Repeat for C where applicable, changing `second` to `third` in setup.

```sh
python3 -B "$tools/prepare.py" follow "$run"
python3 -B "$tools/evaluate.py" handoff "$run"
python3 -B "$tools/lab.py" setup "$run/second"
```

The agent host launches researchers. The scripts stage workspaces, freeze
handoffs and run individual commands. B receives A's handoff in `inherited/`.
C receives B's in `inherited/` and A's in `original/` except in Electricity,
where C gets only B's integrated submission. The prior tasks are
background only. Each transfer has a SHA-256 inventory. Keep private copies
and all feedback outside the handoffs. Earlier two-stage runs retain their
original assignments. Never resume one as a new three-stage experiment.

## Environment and limits

Setup copies package sources and public guides from the checkout, including local
edits. It excludes the decision log because it describes the pilot. It obtains dependency wheels from `~/.cache/praxic/field-wheels`, using
pip's configured index on cache misses, and records file hashes under
`coordinator/environment.json`. Researchers work offline in /work. Use
`distribution/README.md` and `distribution/docs/` for documentation. The optional
local Lean toolchain is mounted at /lean when present. Setup checks tool discovery
and Lean startup in that sandbox. The host's Praxic installation and prior projects are outside the sandbox.

The launcher inherits Linux CPU affinity and leaves BLAS, OpenMP and Lean
thread counts to the researcher and runtime except for Activity A, which
sets numerical thread limits to two to match the reference predictions.
Check the available CPUs and
[workflow job limits](../../docs/running.md#job-limit-and-failures) together. A study can run several
jobs at once and each job may start threads. For a smaller allocation launch
the coordinator under the desired CPU affinity. Keep single-thread measurements
where the scientific protocol requires them.

Bubblewrap confines commands launched through lab.py. It hides the checkout,
other workspaces and the private library, clears the environment, isolates the
network and mounts inputs and inherited submissions read-only. An agent with
other host tools can bypass this boundary. For enforced blind runs restrict its
executor to this workspace at the host level. Record instruction-only routing
as such. A reused dataset cannot establish fresh blindness for someone familiar
with the answers.

## Add a case

Copy [template](template) to `cases/NAME`. Edit the two questions. Add `third.md` and `second-required.txt` for a third stage. Add an optional `case.json` to declare extra Python packages (`requirements`), stage-specific helper files (`stage_files`), per-file release stages (`release_phase`), per-stage generated seeds (`stage_seeds`), or pre-release checks (`pre_release_check`). Pick a follow-up that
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

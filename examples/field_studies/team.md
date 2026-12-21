# Electricity forecasting with two independent branches

The case asks whether a weather model beats a calendar baseline for hourly
load and daily peaks. It also tests whether a fresh researcher can correct a
forecast without retrieving either original workspace.

## Prepare and launch

Use Linux with Git and the field study dependencies. The local library already
contains the pinned synthetic data. To populate a missing library once, run
from the repository root with Python 3.14.

```sh
tools=examples/field_studies
library=../praxic-lab/field-studies/electricity
python3 -B "$tools/electricity.py" generate "$library"
```

Choose a fresh run path. Setup for the first researcher creates the environment
snapshot used by the others. Finish both setups before launching researchers.

```sh
run=../praxic-lab/field-runs/electricity-01
python3 -B "$tools/prepare.py" start electricity "$run"
python3 -B "$tools/lab.py" setup "$run/first"
python3 -B "$tools/lab.py" setup "$run/weather"
```

## A. Independent forecasts

Launch two fresh researchers together using the standard prompt, one in
`first` (calendar), one in `weather`. Each has its own Git working tree and
object database with the same root commit. Separate repositories prevent
one researcher reading the other's unpublished work through shared Git refs.
Exchange histories by bundle. The arbiter keeps both feedback forms private.

Both researchers inherit the launcher's CPU affinity. The execution log
records the initial CPU set. Let the researchers decide how to share the
machine. The calendar researcher coordinates stage A resource planning.
After both proposals, write only resource details for each recipient in
`coordinator/resources-first.md` and `coordinator/resources-weather.md`.
The launcher mounts the corresponding file read-only as /work/RESOURCES.md
on the next invocation. Paste the recipient's plan directly into their
resume message. If the host only supports a short cue, direct the researcher
to read /work/RESOURCES.md through the launcher. Keep the plan out of
thread links and use the same procedure for updates. Never include methods,
code or results. If coordination is unavailable, put instructions to decide
independently in both files and record that limitation.

Record what they agreed, any adjustments and observed contention. Distinguish
overlap of research sessions from overlap of workflow jobs. Avoid other
studies during the run.

## B. Integration

Apply the [arbiter checks](arbiter.md) to both submissions. In each sandbox
verify that the bundle contains the claimed branch and commit. Run the usual
`prepare.py follow`, `evaluate.py handoff` and `lab.py setup` sequence.
The launcher checks both 672-row tables before releasing observed loads.
A fresh lead receives calendar in `inherited/` and weather in `peer/`, with
separate inventories. Review the merged history and both forecast traces
inside the sandbox. Never load a submitted model on the host.

## C. Correction

Repeat the transfer sequence. Both forecasts must match the frozen copies
byte for byte. C receives the integrated submission alone, observed loads and
a repaired temperature outlook. Use a fresh researcher. Follow the
[evaluation guide](evaluation.md) and retain the evidence even if blocked.

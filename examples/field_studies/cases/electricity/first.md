# Can we forecast tomorrow's hourly electricity demand?

Your assignment is **ROLE**. Work independently on your branch in `code/`.
You share the machine with the other researcher. Before heavy computation,
send the arbiter a short resource proposal in your reply and end that turn.
Use the resource plan in the resume message. If it is absent, read
/work/RESOURCES.md through the usual sandbox command.
If the plan is missing or unclear, ask the arbiter in your reply and pause.
Never open a thread link or use a host tool to retrieve a message. The calendar
researcher coordinates the plan with the weather researcher through the
arbiter. Decide together how to schedule work, use memory and choose jobs
and threads. Adjust as needed. Share only resource information. Record
your decisions and any contention in FEEDBACK.md.

Use the synthetic grid's UTC hourly history in input/history.csv (load in MW
and archived forecast temperature in °C). Forecast every date and hour in
input/outlook.csv. At midnight UTC the full day's temperature forecast is
available. No loads after the training period are available, even for
previous test days. Don't use later days' forecasts.

Calendar researcher: fit a statistical baseline using historical loads and
calendar features only. Ignore temperatures, including during selection.
Weather researcher: fit a machine learning model using calendar features
and that hour's forecast temperature. Include a temperature sensitivity check.

Use chronological validation within history. Choose by mean absolute hourly
error in MW, also considering absolute error in daily peak magnitude. Freeze
one fitted model. Use Praxic's workflow manager for independent forecast
weeks feeding a combined table. Choose concurrency to fit your plan. Record
requested, effective and peak jobs, thread settings and observed reuse.
Preserve the fitted model and inputs needed to repeat a single week.

Commit your source under ROLE/ in code/. Run
`git -C code bundle create ../handoff/source.bundle HEAD refs/heads/dm/ROLE`.
Include the commit ID, validation results and inference instructions in the
report. Supply handoff/forecast.csv with header date,hour,mw and exactly one
finite nonnegative prediction per outlook row. Keep Git metadata out of the handoff.

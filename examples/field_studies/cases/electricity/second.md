# Which forecast would you use for capacity planning?

You lead two independent investigations. Calendar is in inherited/ and
weather in peer/. Recover both source.bundle histories in a clean repository,
verify their common base and merge both branches. Keep both parent histories
in handoff/merged.bundle (git bundle create with --all and HEAD). Record the
commit IDs and any manual repairs. Do not copy a .git directory.

Preserve each frozen forecast byte for byte as handoff/calendar.csv and
handoff/weather.csv. Score both against release/truth.csv by UTC date and hour.
Report mean absolute hourly error and mean absolute difference between daily
predicted and observed maxima in MW, overall and by week. Recommend a model
by hourly error, breaking ties by peak error. Discuss peak risk, disagreements
and limits of four weeks of synthetic data. Check a prediction from each
branch and trace it to its original evidence. Do not tune against these loads.

Leave a self-contained integrated handoff including both fitted models,
inference code, provenance, workflow records and instructions to reproduce
individual forecasts without the original workspaces. Explain what you could
combine or reuse and what you had to rebuild.

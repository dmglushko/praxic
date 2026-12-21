# Does corrected weather change the recommendation?

Using only the integrated handoff, input/ and release/, independently check the
original comparison. The provider has replaced input/outlook.csv with
release/corrected.csv to fix misaligned hourly temperatures. Identify the
affected dates, inputs, forecasts and downstream conclusions before computing.
Keep the models frozen. Recompute just the necessary forecasts with Praxic,
preserve unaffected rows and document actual reuse, job overlap and any
avoidable reruns. Explain any missing dependency. Do not substitute a refit.

Supply complete handoff/calendar.csv and handoff/weather.csv in the original
format. Compare both old and revised hourly and daily peak errors overall
and per week against release/truth.csv. Apply the same decision rule. Trace
one changed result and one unaffected result to their evidence. Explain what
the corrected retrospective comparison says about real-time forecasts.

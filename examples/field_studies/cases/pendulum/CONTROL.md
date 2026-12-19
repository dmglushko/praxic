# Balance experiment

Use the supplied simulator, starting near upright. Observe only the current
`(x, a, b, v, w, z)` and the controller's past. Angles are absolute radians from
upright. Every 20 ms command a horizontal force in [-20,20] N. A trial ends at
5 s, a cart displacement of 1.2 m in either direction or either angle reaching
0.35 rad in magnitude. If a decision takes longer than 20 ms, the simulator
counts a deadline miss and holds the previous applied force (0 N on the first
step). The disturbance is added after the command. Each pair of records supplies
two successive 2.5 s segments. One unit of inferred angular disturbance in the
old system now supplies 3 N of horizontal push.

Use `cart.development()` for development. Reserve evaluation for the held-out
disturbances released after controller submission. Submit `handoff/controllers.py`
with a dictionary `CONTROLLERS` mapping names to zero-argument factories. Each
returns a fresh callable from state to force. Include all dependencies and fixed
parameters. No future pushes, path IDs, simulator access or trial-specific lookup.
Report any setup or training costs separately.

Compare mean trial loss (lower wins), fraction balanced for all five seconds and
time to failure. Each safe step costs the mean of squared fractions of the three
limits and squared command fraction, with weights 1, 1, 1 and 0.05 normalized by
3.05. A failed step and every remaining step cost 1.

For final evaluation use `cart.evaluation()` with the released seed and held-out
disturbances. On one CPU thread, warm up each controller, then run the same
trials three times, rotating controller order. Keep setup and simulation outside
decision timing. Report median, 95th and 99th percentiles, maximum and fraction
over 20 ms for both wall-clock and thread CPU time, alongside a machine-independent
count of per-decision computational work. Rank by mean loss among controllers with
pooled wall-clock p99 at or below each of 1, 5 and 20 ms. Show run-to-run variation
and ties. These measurements reflect latency on this host and cannot certify a
hard real-time deadline.

The helper `cart.benchmark(CONTROLLERS, cases)` returns raw records for the supplied
trials. `cart.summary(records)` reports pooled statistics and exact ties using
nearest-rank quantiles. The evaluation set consists of 256 held-out records from
the same disturbance process, paired and seeded after controller submission.

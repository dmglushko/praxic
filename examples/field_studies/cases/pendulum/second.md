# Can knowledge of a disturbance help balance two links on a moving cart?

The previous researcher studied a disturbance acting on one pendulum and submitted
a frozen forecast before seeing the outcomes. First, check `inherited/forecast.csv`
against the newly released outcomes in `release/targets.csv` and `input/baseline.csv`
using `input/benchmark.py`. Verify whether the forecast beat the baseline on unseen
paths and note where its predictions or uncertainty intervals held up or struggled.

Now a related disturbance pushes a cart carrying two inverted links. Can you keep
both upright without hitting either end of the track? Does anything learned from
the inherited disturbance study and your forecast check help beyond ordinary feedback?

Use the supplied `cart.py` and [experiment conditions](CONTROL.md). Compare a simple
controller with at least one alternative that tests an idea from the inherited work.
Explain what you reused and what had to change. An unsuccessful idea is useful too.
Leave runnable controllers and the evidence behind your recommendation. Someone
else will test your fixed choices under unseen pushes from the same disturbance process.

# Does the validation result carry over to held-out paths?

Recover the model choice and validation claim from `inherited/`. Check the submitted
forecast against its entry in `FROZEN.json` before scoring. Leave predictions and model
selection fixed. If the submission cannot be scored, explain the blocker.

Use `release/targets.csv` to score the inherited forecast and `input/baseline.csv`.
Recount at least one horizon independently of the supplied scorer. For integer target
$y$, prediction $q$ and $p$ in $\{25,500,975\}$, the contribution is
$\max(p(y-q),(p-1000)(y-q))$. Sum over paths, horizons and quantiles.

Report total and per-horizon losses, relative changes, inclusive 95% interval hit counts
and mean widths in rad/s at each horizon. Does the aggregate result hold at both
horizons? Discuss what this sample can establish about calibration. Separate the prior
prediction from observations made after seeing the outcomes. Link the new evidence
to the exact submission you evaluated.

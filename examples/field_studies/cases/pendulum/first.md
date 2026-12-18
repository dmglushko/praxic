# Forecast a pendulum with unknown forcing

Can you improve the supplied probabilistic baseline? Investigate the forcing using
`input/train.npy` (1,024 independent complete paths) and validate on whole training
paths. Fit on training data only. For each of the 512 test paths, use only its own
observed history in `input/prefix.npy` through index 127.

The state is unwrapped angle $a$ in radians and angular velocity $v$ in rad/s.
At $dt=0.02$ seconds, $v_{t+1}=v_t+dt(-9.81\sin a_t-0.35v_t+d_t)$ and
$a_{t+1}=a_t+dt\,v_{t+1}$ with unknown $d_t$. Forecast the 0.025, 0.5 and 0.975 quantiles
of velocity at indices 132 and 152. The objective is lower total pinball loss across
all paths, horizons and quantiles. The baseline uses unconditional training residual
quantiles added to an unforced rollout. See `input/benchmark.py` for the exact rules.

Use its `write` function with a (512, 2, 3) array in rad/s to save one
`handoff/forecast.csv`. Validate with `read_forecasts`. Include the source and decisions
needed to regenerate that submission, a validation comparison with the baseline and a
statement of what you expect on unseen paths. Distinguish your evidence about the
forcing from conjecture. Stop at submission. Test outcomes are withheld.

# Try a machine adapter

This prototype uses an installed Python file for a whole pool. The file
can serve every study. Use a disposable directory and only trusted code.
The adapter runs with your permissions, even during preview and polling.

## A workstation without a scheduler

Run these commands from a checkout on Linux. They use this host only.

```sh
export PRAXIC_MACHINES="$PWD/examples/machines"
export BENCH_HOME="$(mktemp -d)"
python3 -m examples.machines.check bench "$BENCH_HOME/preview"
python3 -m examples.machines.check bench "$BENCH_HOME/trial" --run
python3 -m praxic --root "$BENCH_HOME/trial" --json show addition.out
```

[check.py](check.py) requires a new study directory. By default it only
previews a two-minute job. With `--run` it submits one worker, adds a
second copy operation, closes the pool, checks both outputs and leaves the
report and logs for inspection. Keep both environment variables set while
using the trial. A timeout leaves the pool alone. Check it with `collect`.

[bench.py](bench.py) is the complete adapter. It calls three commands in
[workstation.py](workstation.py), a stand-in for a machine's existing tools.
`start` immediately runs the supplied script in a new session and returns
a ticket containing the PID and start time. `list` compares the receipts
with Linux process records. `stop` uses a process file descriptor to signal
only the matching process. Use one host and process namespace. Nothing
reserves the machine against other users or enforces a memory limit.

## Write your own

Put `NAME.py` in `~/.config/praxic/machines` or the absolute directory
`PRAXIC_MACHINES`. Choose it with `study.submit("result", machine="NAME")`
or `praxic submit result --machine NAME`. The built-in name `slurm` is
reserved. To use node memory and require exclusive Slurm jobs, the whole
file can be this small.

```python
from praxic.workflow.slurm import Slurm

class Adapter(Slurm):
    def resources(self, size, extra):
        return [*super().resources(size, extra), "--exclusive"]
```

The [default adapter](../../praxic/workflow/delftblue.py) instead requests
tasks and rounded memory per CPU. It recognizes DelftBlue diagnostics.
For another kind of machine, start from `bench.py` and implement three methods
on [Machine](../../praxic/workflow/machines.py).

* `command(name, script, size, **options)` returns a list of arguments.
  Validate or refuse unsupported resources here. Never submit in this method.
  Size has nodes, minutes and per-node cores, GPUs and memory in MiB.
  Praxic already multiplied cores by ranks. The request must run
  `sh SCRIPT` once with access to the same paths. Preserve the exact request
  name so that a lost reply can be recovered. The default `submit(command)`
  expects a successful exit and one ticket on stdout. Override it for other
  protocols. Never retry a request after a timeout.
* `poll(requests, *, timeout)` returns a `Queue`. Requests maps each exact
  name to its ticket, or `None` if the reply was lost. Report all matches
  with `queue.active(name, ticket, state)` or `queue.ended(name, ticket, state)`.
  Only report active capacity if work can still run there. Omit unknowns,
  raise on failed queries, respect the timeout, and change nothing. Workers
  can also poll. A ticket must stay unique for this machine.
* `cancel(jobs)` asks the machine to stop those tickets. Cancellation
  alone never proves a worker stopped.

Run the preview first. Before trusting a site, test an actual disposable job,
compare the request and placement, cancel during a command, and simulate a
lost receipt and an incorrect end report with local stand-ins. See
[the tests](../../tests/workflow/unit/test_machines.py) for those probes.
A successful trial cannot establish that the real site handles every failure.

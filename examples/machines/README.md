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
or `praxic submit result --machine NAME`. Start the file name with a letter
or digit and use ASCII letters, digits, underscores and hyphens. The
built-in name `slurm` is reserved. Praxic calls `Adapter()` without
arguments, so name the class `Adapter`. To use node memory and require
exclusive Slurm jobs, the whole file can be this small.

```python
from praxic.workflow.slurm import Slurm

class Adapter(Slurm):
    def resources(self, size, extra):
        return [*super().resources(size, extra), "--exclusive"]
```

The [default adapter](../../praxic/workflow/delftblue.py) instead requests
tasks and rounded memory per CPU. It recognizes DelftBlue diagnostics.
For another kind of machine, start from [bench.py](bench.py). Import the
base class and the type returned by `poll` in your adapter file.

```python
from praxic.workflow.machines import Machine, Queue, Rejected
```

Each call gets a fresh `Adapter` in a new Python process. Keep receipts in
the service or shared storage. You can import helpers next to your adapter.
Praxic replaces `PYTHONPATH` to select its own installation. Install other
dependencies in the Python environment. Only the adapter file is checked
against its recorded digest. Prints are discarded. Raise `praxic.Error` to
show a message directly. Unexpected errors identify the line in your
adapter that raised the error or called the failing library.
Including startup, the prototype allows 65 seconds for submission, five
seconds for polling and cancellation and 30 seconds per other call. The
option check also reads the Slurm settings. A poll that times out leaves
the job unresolved. After a submission timeout check the scheduler before retrying.

### Prepare and submit

`command(name, script, size, **options)` runs during preview and planning.
The request name is a string and `script` is a `pathlib.Path`. Use
`str(script)` in a request. This method must have no side effects.
The first request name has 29 characters, for example
`praxic-20261230-090000-abc123`. Later names append `-2`, `-3` and so on.
If the service limits name length, reject names that will be shortened
or keep an exact mapping in shared storage. Preview uses a shorter name.
Return an argument list. By default
`submit(command)` runs it once and expects success and a single ticket on
stdout. For a service with an API you can return a JSON object and implement
`submit(request)` to send it. The preview shows the same object with
`<POOL>` in place of the pool ID. Keep credentials out of previews.

- The keys of `size` are `nodes`, `minutes`, `cores`, `gpus` and `memory`.
  The last three are per node. Praxic already multiplied cores by ranks.
  `memory(size, extra)` defaults to the requested MiB or 2048 MiB per
  core. Slurm can return `None` if a site option sets the budget.
  Praxic handles `jobs` and `python`.
- Options include only the supplied `partition`, `account`, `constraint`,
  `qos` and `extra` (an argument list). Name only the ones you support in
  the signature. Override `check_options(options)` for value checks needed
  even if all results are reused. Call `super().check_options(options)`
  for the signature and `check_extra` checks.
- Arrange one start of the supplied executable script on the shared
  filesystem. Preserve its exact request name and disable automatic restarts.
  Praxic sets `PYTHONPATH` and `PRAXIC_MACHINES`, and captures worker output
  in `logs/worker-NAME`. Set the scheduler output location in `command`.
  The Slurm adapter uses `script.parent / "logs/slurm-%j"`. This includes
  startup output if the directory is still invisible to the worker.
  Supply only the allocated devices in `CUDA_VISIBLE_DEVICES`. Outside Slurm,
  set `PRAXIC_JOB_PARTITION` to the actual partition when known. A requested
  partition might differ from where the worker ran.
- A ticket is one printable string without whitespace or a leading hyphen.
  `123[4].server` works. It must identify this one request until collection.
  Raise `praxic.workflow.machines.Rejected` only in `submit` and only when
  you know that the machine refused the request. Report invalid options
  in `command` with `praxic.Error`.
  If a limit can pass when other jobs end, `Rejected(reason, later=True)`
  lets `praxic follow --machine NAME` wait and try again. Otherwise it stops
  on a refusal. For every uncertain reply, including a timeout, raise another exception.
  Never retry a submission in the adapter.

For example, a service can reject a request before accepting any work.
Keep that case separate from a missing reply.

```python
def submit(self, request):
    reply = service.start(request)
    if reply.refused:
        raise Rejected(reply.reason)
    return reply.ticket

def hint(self, request):
    return f"Look up {request['name']} in the service log before retrying"
```

The optional `hint` supplies advice after a submission error. It receives
the saved name, slot, cores, memory and reason, with stdout if available.

### Poll and cancel

`poll(requests, *, timeout)` returns a `Queue`. Each exact request name maps
to its ticket, or `None` if Praxic lost the reply. Waiting workers also call
`poll`, so make the adapter and service available from worker nodes.
Workers can start before their inputs are ready and wait within the job's
time limit. Allow enough time for that wait. `Machine.slurm_dependencies`
defaults to `False`. The Slurm adapter sets it to `True` to accept automatic
`--dependency` options for jobs on the same machine and adapter version.
Jobs on other machines still rely on workers waiting for files.

Report all matches, including other names for requested tickets, with
`queue.active(name, ticket, state)` or `queue.ended(name, ticket, state)`.
Omit unknowns, raise on failed queries, respect the timeout and change
nothing. Never infer an end from absence. An end means the job and all its
processes have stopped and can never restart. A false end for a silent
remote worker can let a retry overlap it. If Praxic has already blocked
the worker from starting, the slot stays closed even if later listed as
active. Otherwise a false active report blocks confirmation while the
adapter keeps reporting it. If the file is unavailable, independent
confirmation can still release the pool. Check all jobs and workers first.

`cancel(jobs)` receives a dictionary mapping each ticket to the expected
request name, for example `{"123[4].server": "praxic-20261230-090000-abc123"}`.
Check that the names still match before signalling. Praxic marks the pool for
workers first and checks for conflicting owners in the study and queue.
Use one machine name per service. Two different names or separate studies
do not share a ticket registry. Cancellation alone never proves a worker
stopped.

### Check the adapter

Run the preview first. Before trusting a site, test a disposable job,
compare the request and placement, cancel during a command, and simulate
a lost receipt and an incorrect end report with local stand-ins. See
[the tests](../../tests/workflow/unit/test_machines.py), including the
queued Slurm site with a simulated remote worker. A successful trial
cannot establish that the real site handles every failure.

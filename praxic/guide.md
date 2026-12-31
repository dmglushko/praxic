# Guide

`praxic guide` prints this page and `praxic COMMAND --help` lists options.
Use full option names. Get complete JSON with `praxic --json COMMAND`.
Python mirrors the CLI via `praxic.open_study(directory)`.
Inspect `praxic.Study.public_methods` for the supported Python calls. Other
attributes such as `records`, `bind` and `producer` are internal.
New to a study? Start with `praxic status`.

## Why Praxic works this way

Praxic builds one dependency graph for a study so that:
1. **A skeptical reviewer can trace any conclusion** back to the exact inputs,
   code, and assumptions it rests on.
2. **Praxic can safely reuse results** whenever their inputs have not changed.

Three building blocks make up the graph:
- **Data:** a named file, small stored value, result, or **claim** (a statement).
- **Operation:** a step turning data into data: a command, a human/agent
  judgment, or a Lean proof.
- **Assumption:** data no operation produces (source code, parameters,
  prebuilt binaries, unsupported claims).

## Describe a step and run it

```bash
praxic init
praxic file solver.py
praxic file matrix data/matrix.txt
praxic template solve "python3 {code:path} {matrix:path} {threads:value} {solution}" -o solution
praxic use solve -i code=solver.py -i matrix=matrix -i threads:=4 -o solution=solution-4
praxic run
praxic read solution-4
```

A **template** defines how to run a command; `praxic use` binds it to specific
data to create an operation.
- `name=data` references existing data.
- `name:=json` creates inline data (quote strings for the shell, e.g.
  `-i 'device:="RTX 3050"'`). In Python `use` and `clone` take a data name
  or `praxic.Text("RTX 3050")` for literal text. `study.value("device", "RTX 3050")`
  stores the string directly. `study.read("device")` returns bytes.
- To share a setting across operations, name it once (`praxic value threads 4`
  or `praxic file`) so changing it marks downstream results out of date.
- Give operations and data distinct names. Redeclare them to make changes. Praxic
  refuses to add an input to a template already in use; give the new template
  (and operation `--name`, if set) a fresh name instead of silently altering
  existing operations.

On shared storage, starting the CLI for every declaration can be slow. Group
declarations in one Python transaction so they commit or roll back together:

```python
import praxic

with praxic.open_study(".", create=True) as study:
    with study.edit():
        study.file("solver.py")
        study.file("matrix", "data/matrix.txt")
        study.template("solve", "python3 {code:path} {matrix:path} {threads:value} {solution}",
                       outputs=["solution"])
        study.use("solve", inputs={"code": "solver.py", "matrix": "matrix", "threads": 4},
                  outputs={"solution": "solution-4"})
    print(study.plan("solution-4"))
```

### How inputs and outputs are passed

Outputs (`{name}`) are always files. Every input in a command must say whether
the program gets a **path** or its **value** (its text contents). By default
Praxic hides your file's original name so renaming a file does not trigger
reruns unless the program actually cares about the name:

| In the template | Program sees | What counts for reuse |
| --- | --- | --- |
| `{x:path}` | `in-x` | Contents only |
| `{x:path=m.txt}` | `m.txt` | Contents only (use when extension or fixed name matters) |
| `{x:path:own}` | Original filename | Contents and filename (not folder) |
| `{x:value}` | File contents as text | Contents |

- Outputs mentioned in the command become `out-name` by default; unmentioned
  outputs (`-o report`) keep their name. Use `-o plot=plot.png` when a program
  checks the output extension. Prefixes (`in-`, `out-`) keep bare names free
  for the program's own directories.
- **Folders of inputs:** end the port name with `/` (`{parts/:path}`), then
  bind members with `-i parts/a.csv=DATA` (in Python: `{"parts/": {"a.csv": "DATA"}}`).
  The path is `parts`. Member names count for reuse. See `show OPERATION`.
- **Repeated measurements:** Praxic reuses identical runs. To keep repeats
  distinct, put `-i repeat=` (Python `inputs={"repeat": None}`) on the template.
  Bind `repeat:=1`, `repeat:=2`, etc. The command never sees it.

## How commands run

- **Empty work directory:** a command runs in a fresh directory holding only
  its declared inputs, so forgotten files fail loudly instead of silently
  using untracked state. Declare extra files a script reads (such as
  `-i helper=helper.py` in the template). Pack directory outputs into an
  archive, and extract input archives into a private subdirectory.
- **No shell:** commands execute directly, and bare shell operators (`&&`, `|`,
  `;`, `>`, `2>&1`) are rejected so hidden shell behavior does not bypass
  tracking. Put shell logic or code containing `{braces}` in a declared script,
  or invoke `bash -c 'sort "$1" > "$2"' bash {data:path} {out}`.
- **Environment:** commands inherit `PATH`, `HOME`, `CUDA_VISIBLE_DEVICES`, and
  thread limits (`OMP_NUM_THREADS` = reserved `cores`, default 1). Capture any
  other needed variable with `--env NAME` (recorded in the template; **never
  capture secrets**). Installed libraries and absolute paths are not tracked
  and appear under `environment_not_declared` in traces.
- **Resources:** reserve with `-r cores=`, `memory=` (MiB), `gpus=`, `nodes=`,
  `ranks=` (per node), and `seconds=` (timeout, default 3600). `-r cores=threads` reads
  a whole number from an input. Changing `cores`, `gpus`, `nodes`, or `ranks`
  invalidates results because the program can observe them; memory and time
  limits do not. Among ready operations workers prefer longer limits, then
  larger requests. Ties follow readiness, then target order. In mixed pools
  GPU work takes priority over CPU work another kind can run. Small additions
  can delay a wide request indefinitely. Pause additions to let cores free up.
  Local commands see only their assigned CPUs. Runs share GPUs offered through
  `CUDA_VISIBLE_DEVICES` across studies. CPU work continues when GPUs are busy.
- **MPI:** several ranks start through `srun` on Slurm. On one machine without
  Slurm they need `mpiexec` and `taskset` on the search path. Let one rank
  write each output.
- **Memory sizing:** `max_process_rss_mib` in `praxic show` is the peak of a
  single process, not the simultaneous total of a parallel build. Size parallel
  builds from a standalone test run with headroom (e.g. via `sacct` on Slurm).

## Build the executable from source

A prebuilt binary declared with `praxic file` is an opaque assumption where
traces stop. Make compilation an operation and pass its output binary to the
compute step so a reviewer can trace results all the way back to source:

```bash
cc --version > compiler.txt
praxic init
praxic file square.c
praxic file compiler.txt
praxic template compile 'cc -O2 {source:path=square.c} -o {binary}' -i compiler= -o binary
praxic use compile -i source=square.c -i compiler=compiler.txt -o binary=square
praxic template compute '{program:path} {x:value} {answer}' -o answer
praxic use compute -i program=square -i x:=7 -o answer=square-7
praxic run square-7 && praxic trace square-7
```

`-i compiler=` makes the compiler version count for reuse without passing it to
`cc`. Praxic sets execute permission automatically only when `{program:path}`
is the first argument; if you wrap a binary in a shell script (e.g. to capture
stdout), `chmod u+x "$1"` inside the wrapper.

Traces follow the **current** declarations, while `check` compares full digests
against what actually ran. Copy the study before editing source if you want to
preserve the exact build graph.

## Let results choose the next steps

A command can decide what to compute next. It writes a JSON list of steps, and its
template says which output that is. Praxic declares the steps, runs them, and goes
on until a decision is an empty list.

This refines a mesh until the error is small enough. `solve.py` writes
`{"panels": 10, "error": 0.1}`, and `refine.py` holds the rule:

```python
import json, sys

solution, tolerance, following = sys.argv[1], float(sys.argv[2]), sys.argv[3]
found = json.load(open(solution))
n = 2 * found["panels"]
steps = [] if found["error"] <= tolerance else [
    {"use": "solve", "name": f"solve-{n}", "inputs": {"code": "solve.py"},
     "values": {"panels": n}, "outputs": {"solution": f"solution-{n}"}},
    {"use": "refine", "name": f"refine-{n}",
     "inputs": {"rule": "refine.py", "solution": f"solution-{n}", "tolerance": "tolerance"},
     "outputs": {"next": f"next-{n}"}}]
json.dump(steps, open(following, "w"))
```

```bash
praxic file solve.py
praxic file refine.py
praxic value tolerance 0.02
praxic template solve "python3 {code:path} {panels:value} {solution}" -o solution
praxic template refine "python3 {rule:path} {solution:path} {tolerance:value} {next}" \
  -o next --chooses next
praxic use solve --name solve-10 -i code=solve.py -i panels:=10 -o solution=solution-10
praxic use refine --name refine-10 -i rule=refine.py -i solution=solution-10 \
  -i tolerance=tolerance -o next=next-10
praxic run next-10         # goes on to solve-20, solve-40 and solve-80
praxic trace solution-40   # shows "chosen by next-20", which rests on refine.py and solution-20
```

In Python use `study.template(..., outputs=["next"], chooses="next")`.

**To compare branches**, give a rule all their scores as inputs and let it name the
step for the best one. Always call that step and its output the same, whichever branch wins:

```json
[{"use": "report", "name": "finish", "inputs": {"solution": "solution-b"}, "outputs": {"report": "best"}}]
```

`best` then exists after the first run and you can build on it. If another branch wins
later, `best` is computed again from that one. The same helps at the end of a refinement.

**To start one rule from several cases**, give it a prefix as an input, such as
`-i 'case:="steep"'`, and put it before every name that it writes (`steep-solve-20`).
Each name belongs to one decision, so without a prefix the second case is refused.

- **A step** says what `use` needs. `inputs` name data, and `values` are contents,
  like `:=`. Give each step its own `name` and `outputs`, for example with the number of
  panels. A step can be a decision again, as above. Templates and shared
  inputs have to be declared before. Give each file of a folder input by itself
  (`"parts/a.csv"`).
- **If something changes**, the next run asks the rule again. The same
  choice repeats nothing else. Steps that are no longer wanted get the state `no
  longer chosen`, and what you built on them is `unsupported`. This includes the
  `values` of such a step. Their results stay until you `remove STEP --cascade`, and are
  used again if the rule comes back to them. To keep a step whatever the
  rule says, declare it yourself with the same `use`.
- **If you withdraw a decision** or something it rests on, its steps do not run until you
  restore it.
- **`run` exits `0`** only if nothing failed and everything you named is up to date. A named claim
  that needs review or a withdrawn input gives `1`, as with `follow`. **Without names** both
  exit `0` once everything that they can run is done, so `praxic run && praxic prove FOLDER` works.
  They still list claims that need review and what is withdrawn, also values and claims that no step
  uses. A rule on a template counts as a use only if a step inherits it.
  Ask `praxic check` if the whole study is up to date.
- **`plan`** lists steps under "Waits for a decision" while a new decision could
  still drop them. They do not run before that.
- **If a rule fails**, its log is in the report like for any command, and other branches
  go on. If it writes something that Praxic cannot declare, no step of it is
  declared, and the decision is `not followed` until you fix the rule. The run exits `1`,
  also if you only named a later result.
- **If a step cannot be prepared**, for example because its program is not installed, a local
  `run` stops with exit `2` before it starts any other step of that round.
- **A rule cannot change what it rests on**, such as its own step or the result it read.
  It also cannot take an output with a result away from a step. Give the changed step a new
  name for that.
- **A search that never ends** stops after 100 steps from one decision that you declared.
  Declare the template again with `--limit 500` to allow more, then run again.

### Keep it going without you

`praxic run` has to stay alive, because it reads each decision and starts what
follows. On Slurm use `follow`, which takes the options of `submit`:

```bash
praxic follow next-10 --cores 4 --minutes 120 --partition compute
```

It is a small process on the host where you would call `submit`. It looks every 30
seconds (`--every`), gives new steps to jobs that are still there, submits new jobs
otherwise, and ends when nothing is left to do. The jobs wait two minutes for new
steps (`--idle-seconds`), and you pay for that.

| Exit | Meaning | What to do |
| --- | --- | --- |
| `0` | Everything you named is up to date. Without names, everything that can run is done | |
| `1` | It ended without that. Something failed, was dropped or withdrawn, needs your review or may still be running | Read the report |
| `2` | It was refused, crashed or gave up, for example because Slurm did not answer or the disk was full for ten minutes | Fix it if needed and start it again |

If it dies, the jobs finish the work they have and nothing is lost. Start the
same command again and it takes over the same jobs. A user service does this for you:

```bash
systemd-run --user --unit=refine --working-directory="$PWD" --setenv=PATH \
    -p Restart=on-failure -p RestartPreventExitStatus=1 -p RestartSec=60 \
    -p StartLimitIntervalSec=30min -p StartLimitBurst=5 \
    "$(command -v praxic)" follow next-10 --cores 4
journalctl --user -u refine
```

It starts again after a crash or exit `2`, but not if it is refused five times in a row. Every
`praxic` command exits `2` after a crash, so `1` is always an answer. **To end the study for good**,
first stop the service (`systemctl --user stop refine`), then run `praxic cancel POOL`.
**It ends when you log out** unless `loginctl show-user "$USER" -p Linger` says `yes`. Turn
that on with `loginctl enable-linger`. If your site does not allow it, ask the administrators.

- **Failed work** is not tried again until you change it or `submit` it yourself, also not
  as a step with another name. When steps share a command, its failure counts
  for the inputs it actually received and each step's requested limits.
  Each step remembers the attempt even if you remove another step or a
  decision swaps their inputs. Reusing a result can clear the failure mark
  on that result without making `follow` retry the failed command.
  The report names the command that failed even if you asked only for another
  step that needs the same work. A command running when its job ended,
  for example at walltime, gets three allocations. Steps that had no turn yet
  do not count. A restarted follower counts from zero.
- **A step that cannot start** counts as failed, and the others go on. Examples are a step too large
  for the job options, a program that is not installed or a deleted input file.
- **Your own pools stay yours.** `follow` waits for work that you submitted, but adds
  nothing to those pools and does not close them. It closes its own when it ends.
- **If Slurm does not answer**, it says `Waiting` and submits nothing until it does.
- **If `sbatch` itself fails**, a job may exist all the same. Its steps stay reserved, so nothing
  runs twice, and `follow` keeps looking for the job. If only such steps are left for ten
  minutes, it exits `1` and names the pool. Look with `squeue`, and if there is no such job,
  run `praxic collect POOL --confirm-ended` and start again.
- **If Slurm refuses the job options**, also of only one of several jobs, it stops at once with
  exit `2`. If you only reached a limit on your jobs, it closes its own idle jobs and tries again,
  as long as a job that it needs still works and for ten minutes after that.
- **After `praxic cancel POOL`** the follower stops too. If you start it again, it continues. If the
  pool is one that you submitted, it stops only if the next plan would start
  the unfinished work again. A step that can use another command's result
  can still go ahead with that command.

For a local run, let the service execute
`sh -c 'praxic collect; praxic run next-10'`, because the first `run` after a crash only
reports what was interrupted. `run` does not wait `--idle-seconds` in a round with a decision.
See [the limits](../docs/limitations.md#results-that-choose-the-next-steps).

## Check, trace, and compare

An operation name selects all its outputs for `run` or `trace`. Reusing one
file can leave a sibling log unrun. Request both by naming the operation.
For a single file or one side of a comparison, choose one output.
Data names take precedence over template names.
Use explicit data names to drop bytes or withdraw or restore data.

- `praxic verify` checks distinct stored copies and looks for missing sources.
  `praxic check [NAMES...]` counts data names. Exit 0 means all are
  `current` or `assumed` (a claim without support). Exit 1 means at least
  one is missing, withdrawn, unsupported, waiting on inputs, out of date,
  needs review or has no result (`failed`, `blocked` or `not run`).
  A current table can still contain bad scores. To require an empty flags
  file, run a validator such as `sh -c 'test ! -s {flags:path} && touch {ok}'`.
  Bind its `ok` output as a required input of the final report.
- `praxic plan [NAMES...]` previews commands and work files from collected
  results. JSON `run` can include work already in `pending`. Check
  `unknown_pools` when files cannot establish worker status. A real run
  can skip downstream work if reruns give identical bytes.
  `--fresh` requires names and repeats their producers for **all** outputs.
- `status`, `check`, `plan`, `list`, `show` and `trace` distinguish pending work,
  failures with logs and blocked steps with a remaining failed ancestor.
  An earlier result can stay current after a failed repeat. Collect a
  successful retry to clear the mark. Changed inputs or declarations hide
  it. Pending work matches by name. `show` gives `last_outcome`
  with `last_failure` or `last_blocked` for the collected attempt. If a parent failed again,
  `last_blocked.cause_batch` identifies that retry.
- `praxic show RESULT` gives job details and the command that ran (JSON
  `run.argv`, null if unrecorded). JSON `run.input_digests` gives full input
  hashes from that run. Use `study.show(name)["digest"]` for the stored datum
  and `show OPERATION` for today's declaration.
  Use `--operation` or `--template` to disambiguate.
- `praxic clone OP -i ... -o ...` copies inline values and shares named inputs.
  `praxic compare A B` shows which inputs differ.
- `trace NAME` follows inputs back to assumptions. Limit `trace` or `check`
  to immediate inputs with `--levels 1`, including for freshness. For
  `affects NAME`, the limit only controls which downstream results appear.
- `assumptions` lists assumptions. `withdraw NAME "reason"` invalidates data
  until `restore NAME`. Use `remove NAME` for unused declarations, which takes
  along inline values that nothing else uses, and
  `remove --template NAME` to retire a template for new operations.
- `praxic view graph.html` exports an interactive graph.
- Freeze any notes or predictions declared as inputs so later edits do not
  invalidate earlier runs.

### Find results and compare a sweep

```bash
praxic list --state pending     # includes finished work awaiting collection
praxic list --state 'out of date'
praxic list --template solve --input panels=160 --name 'solution-*'
praxic list --template solve --table --field solution:/rise/1
praxic --json list --template solve --table
praxic list --template solve --csv --field timing:/seconds
```

Filters combine. Use `--state` for freshness, `failed`, `blocked`, `queued`,
`running` or `pending`. Tables include `last_outcome` for failed or blocked work.
`--name` matches a data or operation name using shell patterns.
Use `--input PORT=TEXT` once per port. It compares current input contents,
including a claim's Lean statement, removing a final line ending for value
arguments. In Python use
`study.listing(template="solve", inputs={"panels": 160})`.

`--table` or `study.table("solve", fields=["timing:/seconds"])` gives one row
per operation with a matching output. It pairs today's inputs with each
result's **last stored** value and state. Check the state before using a value.
`@name` points to a file or long value. Absent bytes leave an empty CSV cell
or JSON null. Repeat `--field OUTPUT:/pointer` to read specific JSON fields.
Use `~1` for a slash, `~0` for a tilde and `0` for the first array item.
Numbers keep their original spelling in text, JSON and CSV. Python returns
integers and `Decimal` values. `NaN` and infinities are shown too, except with
`--json`, which cannot hold them. It shows null and names the result in `warnings`
when a field you asked for is or contains such a number.

## Claims, reuse rules, and judgments

By default, every output depends on every input. When you know an input does
not affect an output, record that as an explicit claim so reuse stays
traceable:

```bash
praxic claim threads-irrelevant "The number of threads does not matter"
praxic ignore threads --template solve -o solution \
  --because threads-irrelevant --given code=solver.py
praxic map solution-8
```

- `ignore` allows reuse across values of that input; traces show the claim in
  its place. Withdrawing the claim puts reliant results out of date. Add
  `--preview` to `ignore` or `depend` to see which results a rule reaches
  without changing anything. Both `--because` and the data in `--given`
  accept an operation with one result.
- `depend --operation OP` overrides a template rule for one operation;
  `depend --because CLAIM` vouches for an input that still triggers reruns when
  changed; `praxic inherit` restores the template rule.
- In Python, `praxic.irrelevant(8, because="threads-irrelevant", given={"code": "solver.py"})`
  marks a value irrelevant once so you can pass it into many `study.use()` calls.
- **Scope (`--given` vs `--always`):** `--given code=solver.py` ties the claim
  to that program so changing `solver.py` suspends reuse until you re-check and
  run `praxic confirm CLAIM`. Use `--always` only when the claim holds for any
  inputs.
- **Judgments:** `praxic judge CLAIM -e EVIDENCE --who NAME --reasoning "..."`
  turns a bare claim into one backed by evidence and written reasoning. If the
  evidence changes, the claim becomes `needs review` (re-check, then `confirm`
  or `judge` again). A claim never excuses its own evidence.
- **Keep failed attempts** (or state how many you tried in the reasoning): the
  best of twenty variants is weaker evidence than the only one tried.

## Lean proofs

Set `PRAXIC_LEAN` or put `lean` on `PATH` (tested with Lean 4.37.0). Export
study numbers and claims into `Praxic.lean`, prove theorems against them, and
register the proofs:

```bash
praxic claim safe "The error is below one percent" --lean "error < 1 / 100"
praxic export proof error=convergence:/error safe=safe
# write theorem `error_is_small : safe` in proof/ importing Praxic
praxic prove proof
```

Every theorem becomes an operation linked to the exact results, lemmas, and
axioms it used. A theorem whose type is an exported claim proves that claim;
for others, pass `--proves THEOREM=CLAIM` to `praxic prove`. Use
`--import MODULE` on `praxic export` when `Praxic.lean` needs your own
definitions. Unproved `axiom`s appear as assumptions, `sorry` theorems are
skipped as `unfinished`, and `meaning:CLAIM` remains an explicit assumption for
whether the Lean statement matches the prose. Export numbers instead of typing
them by hand so their origin stays tracked. Exporting `convergence:/error`
records which data and field to keep using on later checks.

If `result:/n` is also a data name, `praxic export proof n=result:/n` uses
that name. Use `praxic export proof n=result:/n --field n` for field `/n`
of `result` (in Python, `fields=["n"]`). The export reports `literal` or
`field` under `selection` and records the choice in `Praxic.lean`.

For an old export, `prove` uses the full name if declared, otherwise the
field. Missing or stale contents give an error without switching sources.
If both can be exported, `prove` stops before rewriting the file and prints
both commands. Export once with your choice, then run `prove` again.

## Slurm

```bash
praxic submit --dry-run --jobs 1 --cores 4 --memory 8192 --minutes 120 --partition compute
# Check the request, then repeat without --dry-run to submit.
praxic collect
```

`--dry-run` (Python `dry_run=True`) shows allocations and `sbatch` commands
from collected results without reserving work or contacting Slurm. This
job fits four independent one-core operations of 2048 MiB each.

Real submission collects first and may skip or refuse work. It reserves
operations before calling Slurm. Save the ID for `praxic --json collect POOL`.
Workers stop one minute before walltime, even during a longer command.
Spares stay for compatible work in case another worker dies, at the cost
of the allocation. Three vanished workers fail an operation. Clean stops
do not count. Jobs use `--no-requeue`
and wait up to five seconds for startup files. After a lost worker, collect
and resubmit unfinished targets.

- `collect POOL` exits `0` once workers have stopped and **all operations,
  including additions**, succeeded without `worker_conflicts`. If two workers
  shared a single-use slot, check the logs before using timings. Exit `1` means
  running or unsuccessful, `2` a command error. While running, `unfinished`
  includes queued and running steps. Check `succeeded` even if Slurm says `COMPLETED`.
- `praxic --json status` samples files. Its counts can span several moments.
  For concurrency, compare `run.started` and `run.seconds` on the same host.
  `collect` polls Slurm and imports results. `jobs` lists live jobs. In the
  archive check `job_ids`, `job_outcomes` and `unfinished`. A job can fail
  before any command starts, leaving `failed` empty.
- Finished and failed batches, also local ones, archive full logs and
  `report.json` under `.praxic/history/BATCH`. For failures, `logs` names the
  files, `executions` has the exit status, timing and host, and `interrupted` names what was
  running when the workers ended. For successful
  runs, use `praxic show RESULT`.
- `run` and `submit` auto-collect and stop once for a new failure or an
  uncertain submission. With targets, only problems those targets depend on
  stop them. Others give a warning until you `collect` them.
- `praxic cancel BATCH` stops local or Slurm work, also when Praxic cannot tell
  what every worker is doing. Poll until the batch ends. Finished results are kept.
- A damaged result file is reported as a failure and stays in the archive.
  Close and collect the pool, then rerun that operation.
- Compute nodes need the same shared path. **Change a study from one host at
  a time.** Locks may be local. Manage a `run` on the host that started it,
  even inside an allocation. Elsewhere use `status` or
  `praxic.open_study(".", read_only=True)`. Remote progress can lag.
- `running: true` includes workers whose end is unknown. Check `warnings`
  and Slurm `workers[].lifetime`. Each job needs a terminal scheduler state
  or a single-use worker exit. A live process or active scheduler state
  keeps the pool open. Only after independently
  verifying **every** worker stopped, use `collect POOL --confirm-ended`.
  This also works while Slurm cannot be reached, with a warning that nobody
  checked. It can archive a live pool. A job or worker that Praxic can see
  still refuses it, so stop that first. If a pool still cannot be collected,
  `collect POOL --set-aside` moves it to `.praxic/set-aside` without
  importing results, and its work can run again (exit `1`).
- By default each job requests one task per node with enough cores, GPUs, and host memory
  for the largest operation (default 2048 MiB/CPU). Pass `--cores`, `--memory`
  (MiB per node), or `--extra=--exclusive` to `submit`. Multi-rank/node
  templates launch via `srun` (`cores` is per rank, `ranks` per node).
- **GPU comparisons.** Pass `--partition` directly so Praxic can check requested
  GPU results and worker reuse. CPU readers skip warnings for earlier inputs.
  Declare the expected device, verify it inside the benchmark and repeat with
  `submit RESULT --fresh --partition QUEUE`.

### Mix CPU and GPU jobs

Repeat `--worker` for each kind. This empty-study example copies a mesh
label and records the solver's visible GPU. Adjust the partitions first.

```bash
praxic init
praxic template prepare "sh -c 'echo mesh > {o}'" -o o -r memory=3000
praxic use prepare -o o=mesh
praxic template solve "sh -c 'cat {x:path} > {o}; echo \$CUDA_VISIBLE_DEVICES >> {o}'" -o o -r gpus=1
praxic use solve -i x=mesh -o o=solution
praxic template inspect "cp {x:path} {o}" -o o -r memory=3000
praxic use inspect -i x=solution -o o=post
praxic submit post --worker cores=2,memory=4096,partition=cpu \
                   --worker cores=1,memory=2048,gpus=1,partition=gpu,minutes=5
praxic --json collect BATCH   # use the printed ID and repeat until running is false
praxic read post
```

With local Slurm stand-ins and simulated device 7, this printed `mesh`
and `7`. In Python use `study.submit("post", workers=[dict(cores=2,
memory=4096, partition="cpu"), dict(memory=2048, gpus=1, partition="gpu",
minutes=5)])`.

- Each kind defaults to one job, one node, one core, 2048 MiB per core,
  zero GPUs and 60 minutes. Put job options including `jobs`, `account`
  and `qos` inside each kind. For lists like `extra` or values containing
  commas, pass a JSON object instead. Keep `--fresh` and `--idle-seconds`
  outside. Each command must fit a single job.
- A GPU job can spend its entire allocation waiting for a mesh. To avoid
  that cost, finish and collect the mesh before submitting the solve.
  In mixed pools a ready GPU command can take priority for cores, memory
  and whole-job use. This only defers CPU work another live kind can run.
  With zero idle time GPU jobs can leave when CPU workers cover all remaining
  work.
- Check `workers` and `waiting` in collection or under `pools[POOL]` in
  JSON status. Kinds follow request order. If submission stops halfway,
  collect the pool and resolve any uncertain reply before retrying.

### Give a running pool more work

A pool is the local worker of one `run` or the jobs of one `submit`, and its
ID is the first batch ID. When a result tells you what to compute next, give
that to the same jobs instead of waiting in the queue again:

```bash
praxic submit coarse --cores 4 --idle-seconds 120   # copy the ID into POOL
praxic --json collect "$POOL"    # repeat until coarse is finished
praxic read coarse
# Declare fine here, or change the input of a collected operation.
praxic add "$POOL" fine
praxic close "$POOL"             # no more additions, accepted work continues
praxic --json collect "$POOL"    # repeat until running is false
```

For `praxic run coarse --idle-seconds 120`, use the same commands in another
terminal. In Python, use `study.submit(..., idle_seconds=120)["pool"]`,
`study.add(pool, "fine")` and `study.close_pool(pool)`.
If a rule can decide instead of you, [use `follow`](#keep-it-going-without-you).

- **By default workers leave when the work runs out**, so you can only add
  while something is running or pending. A positive `--idle-seconds` keeps
  every worker until all accepted work finishes, then starts the wait.
  You pay for GPUs through CPU-only work and the wait. Use zero to allow
  early departures. Walltime still applies. Network filesystems can delay
  pickup by 30 to 60 seconds, so avoid short waits.
- **Collect a parent before adding its child.** Once you have collected an
  operation, you can also correct its input and add it again while others run.
- `add` answers `already queued` for a repeated request and `current` if
  nothing needs running. Each operation must fit a live or pending job.
  Retry if a worker left during admission.
- With additions, `collect POOL` gives `pool_counts` across all batches.
  A retry counts separately. Lists cover the initial batch. See `additions`
  or `collect POOL.1` for each added batch. Resubmit `unfinished` targets
  after workers stop.

### Keep a pool or collector running after an agent exits

A session can take `tmux` and `nohup` with it. Where user services are
available, save this as `collect.py` on the same host. Adjust the names.

```python
import sys, time, praxic

with praxic.open_study(".") as study:
    pool = sys.argv[1]
    while (report := study.collect(pool)[pool])["running"]:
        time.sleep(30)
    if not report["succeeded"]:
        for batch, part in {pool: report, **report.get("additions", {})}.items():
            print(batch, part["failed"], part["blocked"], part["unfinished"])
        raise SystemExit(f"Inspect praxic collect {pool}")
    names = ["summary.json", "plot"]
    check = study.check(*names)
    if not check["current"]:
        raise SystemExit(check["problems"])
    print(study.save("results", names)["folder"])
```

From the study root, with the right Python environment active, run

```bash
unit=praxic-collect-$POOL
systemd-run --user --unit="$unit" --working-directory="$PWD" --setenv=PATH \
    "$(command -v python3)" collect.py "$POOL"
journalctl --user -u "$unit"
```

For a local pool use a different unit name and replace the Python command
with `"$(command -v praxic)" run coarse`. Pass GPU settings explicitly.
Check the service before retrying a launch. A pool can take time to appear
in `status`. Surviving logout requires the user manager to stay running.

### Revising a memory request

Praxic converts node memory to Slurm's per-CPU request by rounding up
`memory / cores`. Check that figure against the partition's per-CPU limit
before submitting.

- If the job size needs changing, adjust `submit --cores` or `--memory`.
- If a command's `-r memory` was wrong, redeclare `praxic template` with the
  **same name** and updated `-r memory` (existing operations inherit it; no
  need to repeat `use`). Check with `praxic show OPERATION` (or
  `study.template_spec("name")["resources"]` in Python).
- A definite refusal, such as an invalid QoS, ends that request. `collect POOL`
  keeps `submission_error`. Earlier accepted jobs can still be active.
- After an interruption or ambiguous reply, look up the `unconfirmed` name
  in `squeue` and `sacct`, then retry `collect`. If no job can still run,
  `praxic collect POOL --confirm-ended` overrides missing or stale accounting.
  A live queue entry or local process still blocks it.

### Using modules

Load modules before declaring templates and capture needed search paths with
`--env` (e.g. `--env LD_LIBRARY_PATH --env CMAKE_PREFIX_PATH`), plus a
toolchain version input so library changes count.

Single-rank, single-node jobs receive no `SLURM_*` variables so wrappers stay
portable; do not use `SLURM_JOB_ID` to detect whether you are on a cluster
(check for `/etc/profile.d/modules.sh` instead, and inspect `run.job_id` and
`run.partition` in `praxic --json show RESULT` for provenance).

## Storage

`.praxic/` stores `study.db` and content-addressed `blobs/`.
- `praxic drop NAME...` deletes result bytes while keeping their graph nodes;
  `praxic clean` removes unreferenced earlier runs. Finish collecting all
  batches before `drop` or `clean`.
- In Python, finish `with study.edit():` before calling `run`, `submit`, `add`,
  `close_pool`, `collect`, `cancel`, `clean`, or `drop`, because a database rollback cannot
  undo filesystem changes or cluster jobs.
- `praxic path NAME` prints a checked file path. Python returns a string.
  Use `open(study.path(name))` or `pathlib.Path(study.path(name))`.
- `praxic save DIR origin` writes `DIR/origin` relative to the study.
  Python `study.save("out", ["origin"])` can add a suffix like `.sha256`.
  Choose `origin=label` or `{"origin": "label"}` for an exact filename.
  JSON `files` and `digests` map data names to filenames and expected
  SHA-256 hashes of the exported bytes. `--check`
  (`check=True`) verifies without writing. Matching files can still be stale.

## Hand over and combine

**Close and collect every pool with the old version before switching.** A first listing can miss an older pool that has
no recorded ID. Stop edits and new work in all studies, including nested
ones. Keep both versions installed separately.

1. On the original host, use the submitting version. Save `--json status`
   and job receipts. Close open pools and wait. Verify each ID with `squeue`
   and `sacct`, or check local launcher and runner exits. Older jobs can
   restart. Avoid `--confirm-ended` just to upgrade.
2. Save `--json collect POOL` for each pool. Review failed, blocked and
   unfinished work in the base and **each addition**. Run `--json collect`
   for notices. Check `status` for active, unreadable or unresolved pools.
3. Once clear, back up the entire study including `.praxic/` and sources at
   relative paths. Keep the backup and old executable.
4. Compare old and new `status`, `check`, `verify`, `plan`, a sample `trace`
   and named archive reports. Test the new version on a separate copy before
   switching. Use `collect ID` for old failures. Upgrading does not rebuild
   the failure history used by `check`.

`praxic import upstream base` copies the graph under `base/`. Import again
to propagate changes and withdrawals. Source files stay in place. To move
the combined study, preserve paths such as `upstream/inputs/source.py`.
The imported graph needs no second copy of `upstream/.praxic` for checks.

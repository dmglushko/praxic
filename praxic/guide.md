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

If another machine changes the study before such a block ends, the block raises
`praxic.Conflict` and saves nothing. Run it again on the new state. Single calls
and commands do that by themselves.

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
follows. For submitted jobs use `follow`, which takes the job options of `submit`:

```bash
praxic follow next-10 --cores 4 --minutes 120 --partition compute
```

Use `--machine NAME` for an installed adapter. You can use `--select` and
`--include-hidden` as with `run`. The selection uses what is in the study
when `follow` starts. It keeps those targets and follows their decisions.
To preview the first jobs or repeat work
even if it is current, use `submit --dry-run` or `submit --fresh` respectively.
You can name a step once the decision has declared it. Until then name the
decision itself.

`follow` is a small process on the host where you would call `submit`. It looks every 30
seconds (`--every`), gives new steps to jobs that are still there, submits new jobs
otherwise, and ends when nothing is left to do. The jobs wait two minutes for new
steps (`--idle-seconds`), and you pay for that.

| Exit | Meaning | What to do |
| --- | --- | --- |
| `0` | Everything you named is up to date. Without names, everything that can run is done | |
| `1` | It ended without that. Something failed, was dropped or withdrawn, needs your review or may still be running | Read the report |
| `2` | It was refused, crashed or gave up, for example because Slurm did not answer or the disk was full for ten minutes | Fix it if needed and start it again |

A pool may also contain work you did not ask `follow` to finish. Check the warnings
for problems with that work, even on exit `0`. If `follow` ends without a report,
`praxic collect` still shows the problems it found. A restarted follower can
use its open jobs to retry interrupted work. Its report lists earlier
interruptions of the requested work under `earlier_interruptions`. This
leaves unrelated notices from those earlier archives unread.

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
  If a step already waits for another batch, `follow` watches both and can supply
  a corrected input without submitting the waiting step again. If the input
  fails, `awaits` says which work it blocked. Fix the command or submit it
  again yourself before restarting `follow`.
- **If the machine does not answer**, it says `Waiting` and submits nothing until it does.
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

- `praxic verify` checks distinct stored copies and says what the study does not
  hold. In JSON, `lacks` has one line for each kind of gap: missing sources, deleted
  or damaged bytes, lost logs, installed programs, proofs that cannot be checked again here. It is empty
  only if no gap is known. The other fields name the results concerned. `data_complete` and exit 0
  mean that declared files, stored bytes and the numbered changes are present and undamaged.
  Restore missing or damaged changes from a backup. Never delete them to try to repair the study.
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
  until `restore NAME`. Use `remove NAME` for unused declarations and
  `remove --template NAME` to retire a template for new operations.
  Values written inside a chosen step go with that step. For steps declared
  by hand they stay. To declare the step again use the saved name, for
  example `-i n=work.n`, or remove that value first.
- `praxic view graph.html` exports an interactive graph.
- Freeze any notes or predictions declared as inputs so later edits do not
  invalidate earlier runs.

### Choose data by tag and state

Tag data in your own words, then choose it by those words and by what Praxic
knows about it. Tags never change a result, its freshness or its reuse.

```bash
praxic tag final solution-4 convergence --about "Used in the paper"
praxic tag dead-end solve-17 solve-18 --hide     # an operation stands for all its results
praxic list -s 'final and stale'                  # what is final but not up to date
praxic run -s 'final and stale'
praxic check -s 'not dead-end'
```

`--select CONDITION` (`-s`, in Python `select="final and stale"`) takes the
place of names in `list`, `check`, `plan`, `run`, `submit`, `follow`, `add`, `save`, `drop`,
`remove`, `trace`, `affects`, `withdraw`, `restore`, `view`, `tag` and `untag`. It
means the same in all of them. Give it as one text, quoted if it has spaces.

| In a condition | Matches |
| --- | --- |
| `final` | data with this tag |
| `current`, `assumed`, `not-run`, `out-of-date`, `waiting`, `needs-review`, `withdrawn`, `unsupported`, `missing`, `not-followed`, `no-longer-chosen` | the state in `check`, with hyphens |
| `stale` | everything not up to date: any state except `current` and `assumed`. This is what makes `check` fail |
| `failed`, `blocked` | the last attempt, even if an earlier result is still current. Without an earlier result this is the state, instead of `not-run` |
| `pending`, `queued`, `running` | work in a pool. `pending` includes finished work awaiting collection |
| `awaiting-input` | queued work that needs what another batch still computes. `waiting` is something else: a result whose inputs changed |
| `hidden` | data that a tag hides by default |
| `name:'sol*'` | data, or all results of an operation, by name or shell pattern |
| `template:solve` | results of this template |
| `input:panels=160` | results whose operation has this input content now |

- Combine with `and`, `or`, `not` and parentheses. `not` takes just the next
  term. Mixing `and` with `or` needs parentheses.
- Use `stale` to find work to redo. `out-of-date` means only that inputs or the
  command changed. After an edit of a mesh, a figure made from its solution is
  `waiting` for that solution, and a first run that failed is `failed`, no longer
  `not-run`. All of these are `stale`. A current result whose repeat failed is not,
  so ask for `failed` too if you want it. A claim that needs review is `stale`.
- `assumed` finds the claims that nothing supports yet. `unsupported` is what rests on something withdrawn.
- Put odd text in double quotes, as a JSON string: `-s 'input:device="RTX 3050"'`.
  In Python use `json.dumps(text)`. A value argument matches without its final
  line ending. For a claim give the Lean statement too.
- An unknown tag, state, name, template or input is an error, because a typo after
  `not` would choose everything. A tag you know with no data left just matches nothing.
  A text after `input:PORT=` is not checked.
- Give names or a condition, not both. A condition that matches nothing does
  nothing, which `selected: 0` shows. `tag` then does not create or change the tag either.
- `praxic tags` lists all tags, `untag TAG NAME` takes one off and `remove --tag TAG`
  forgets it everywhere. No tag can have the word of a state, or be called `run`. A first use reports similar tags, in case of a typo.
- A tag stays with the name when you declare the data again, also with other
  inputs. So `final and stale` finds figures to redo. Clones start without tags. A
  new output name does too, and `use` reports `tags_lost`. To rename a tag, `tag NEW -s OLD`
  and `remove --tag OLD`.

**Hidden tags.** `tag TAG --hide` leaves data with this tag out of `list`, `status`,
`check` and `view`, and out of any command that you give no names (`praxic run`).
`--show` undoes it. A value given inside an operation hides with its results.

- Every such answer has a `hidden` entry with the number left out by tag and
  by state. In `--json status` it is under `check`. With `--csv` it goes to stderr. No entry means that nothing was left out.
- Bring them back with `--include-hidden` (`include_hidden=True`) or by
  asking for the tag or `hidden` in the condition. A word after `not` asks for nothing, so
  `final or (not old and failed)` never touches a final result that is also `old`. Data that you name are always there.
- Hiding only shortens lists. `current`, `counts` and the exit code of `check` cover
  hidden data too. Leave them out on purpose with `check -s 'not hidden'`.
- `run` without names exits by the work it did. Exit 0 can leave hidden work that is
  stale or failed. Then `current` is false if any is stale, and `hidden` counts both.
  Use `check` to ask if everything is up to date.
- Views still show hidden data with a problem (not up to date, or a failed attempt)
  if something visible rests on them. `hidden.included` names these with their tags and
  state, and also a hidden output in a visible table row.
- Actions leave the same data alone, since you did not ask for them. `hidden.needed` names
  them. An action does take hidden data that its work needs, such as an old mesh
  for a new plot, and `hidden.included` names what it touched.
- Hidden work in a pool goes on and gets corrected inputs like any other. Its state then says
  `awaiting input`. `awaits`, `elsewhere`, `feeds` and `unreached` name it in any case.
- With a condition or without names, `submit` and `add` list work that other batches already have
  under `elsewhere`. Both refuse if you explicitly name such work alongside unrelated new work.
  Even when submission would be refused, `submit --dry-run` lists queued operations under
  `elsewhere` and only new work under `run`. If everything is still queued, `run` is empty
  and a real submission refuses.
- `remove` refuses to take hidden data along that you did not ask for.
- `save --check` also compares files of hidden results that are in the folder.
  `not_checked` lists those without a file, since a plain `save` does not write them.
  If hidden results share a file name, the file counts for the one it matches.
- `save` without names, also with a condition, refuses if a result would be the same file as
  a hidden one, even one that the condition does not match. Then name what to
  save and give it another file: `save out sample.csv=other.csv`.
- `save` and `drop` with a condition take only stored results. `not_stored_results`
  lists what else matches, such as source files, claims and results that never ran.
  `save --check` with a condition exits `1` if it found no file to check.
- What `trace` and `affects` find is never shortened by default. With `-s`, hidden data are left out
  as starting points, and `hidden` says so. `assumptions`, `verify` and `collect` hide nothing.
- `trace NAME --exclude-hidden` (`exclude_hidden=True`) leaves familiar assumptions and
  steps out of a long trace. Use it to read many traces, not to review a result.
  - `hidden` counts what is gone, and each step says how many of its own inputs are (`left_out`).
  - What lies behind a hidden step stays. `through_hidden` names the next data that are shown.
  - Hidden data that are stale or whose last attempt failed stay, with their state in
    `hidden.included`. A hidden step still waiting for its first result can say `not run, awaiting input`.
    Steps with a claim that does not count and those where `--levels` stopped also stay.
  - The state of the result, inputs that a claim stands in for, and programs that were not
    declared are the same as in the full trace. The last two can name hidden data.
  - For assumptions alone, use `list -s 'assumed and not hidden'`.

### Compare a sweep

```bash
praxic list --table solve --field solution:/rise/1
praxic --json list --table solve -s 'input:panels=160 and not failed'
praxic list --table solve --csv --field timing:/seconds
```

`--table TEMPLATE` or `study.table("solve", fields=["timing:/seconds"])` gives one row
per operation with a matching output. It pairs today's inputs with each
result's **last stored** value and state. Check the state before using a value.
Columns `last_outcome` for failed or blocked work, `pending` and `tags.OUTPUT` appear when needed.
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
  turns a bare claim into one backed by evidence and written reasoning. It counts
  only for the words, the Lean statement and the evidence that were judged. If any
  of these changes, also through `claim` or another import, the claim becomes
  `needs review` and excuses no input until someone looks again. `praxic show CLAIM`
  says what it was and is now. Then `confirm` it, or `judge` it with other words. Repeating
  the same `judge` call is no new look. A claim never excuses its own evidence.
- **Judging together:** `judge` and `confirm` are refused if someone changed the
  claim or its evidence during the call. Look at it again, and call again if you
  still agree. Read the claim right before you confirm it, because
  Praxic cannot know which version you read before the call.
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
whether the Lean statement matches the prose. It quotes both and gives the Lean
statements of exported claims in the theorem's type, even inside definitions
and implicit arguments. When Lean hides arguments or universe levels, Praxic
also shows the explicit form. A proof is `out of date` once the claim says
something else. A judgment of `meaning:CLAIM` needs review when `prove` changes
any of these words.

Export numbers instead of typing them by hand so their origin stays tracked.
Exporting `convergence:/error` records which data and field to keep using on
later checks.

If `result:/n` is also a data name, `praxic export proof n=result:/n` uses
that name. Use `praxic export proof n=result:/n --field n` for field `/n`
of `result` (in Python, `fields=["n"]`). The export reports `literal` or
`field` under `selection` and records the choice in `Praxic.lean`.

For an old export, `prove` uses the full name if declared, otherwise the
field. Missing or stale contents give an error without switching sources.
If both can be exported, `prove` stops before rewriting the file and prints
both commands. Export once with your choice, then run `prove` again.

## Try another machine (prototype)

Choose one machine per pool with `praxic submit result --machine lab` or
`study.submit("result", machine="lab")`. The built-in default is `slurm`.
For `lab`, install a trusted `lab.py` in `~/.config/praxic/machines` or
the absolute directory in `PRAXIC_MACHINES`. Every study can use that file.
This example requests memory per node and exclusive access on a Slurm site.

```python
from praxic.workflow.slurm import Slurm

class Adapter(Slurm):
    def resources(self, size, extra):
        return [*super().resources(size, extra), "--exclusive"]
```

Check `praxic submit result --machine lab --dry-run` first. For another
scheduler, implement `command`, `poll` and `cancel` on
`praxic.workflow.machines.Machine`. The default submission reads one job ID
from stdout. You can also prepare a JSON object and implement `submit` for
a service API. See the [workstation example and trial](../examples/machines/README.md)
for available options, environment and checks. Each external call starts a
new process. Including startup, it has 30 seconds, except for five seconds
to poll or cancel and 65 seconds to submit. If planning times out, check the
adapter with `--dry-run`. If submission times out, check the machine and
collect the pool before retrying. It may already have a job.
Multiple nodes still need Slurm steps. All
workers must see the same paths. If you set `PRAXIC_MACHINES`, Praxic puts
that directory in the worker script, including for Slurm jobs submitted with
`--extra=--export=NONE`. A waiting worker may need another machine's adapter
to check whether its input can still arrive.

Keep the adapter and its environment installed until the pool ends. Adapter
code runs with your permissions, including during preview. `collect`, `add`
and `cancel` use the recorded machine and check the external file's digest.
`show RESULT` gives the original machine, pool and zero-based slot. Use that
index in `collect POOL`'s `job_ids` to find the ticket. An adapter change
alone leaves results current. Declare machine-sensitive inputs explicitly.

After a lost reply Praxic searches by exact request name. An empty listing,
an ambiguous match or a conflicting ticket keeps the work reserved. A
definite refusal or end can close a slot before any worker starts. Once
Praxic has blocked startup, the slot stays closed even if the machine
later lists the job as active. Otherwise a live queue entry, local process
or recent worker heartbeat takes precedence. After killing a worker,
allow a minute for recent signs of life to expire.

If a worker vanishes and only the machine reports an end, collection warns
which job it relied on. If you have not seen that warning, `run`, `submit`
and `add` stop before retrying unfinished work and name the operations
at risk. Check that the job really stopped before retrying.
A wrong report could let old work overlap a retry. Check every job and
worker before using `collect POOL --confirm-ended`. Never rerun a launch
script to recover a job.

`cancel POOL` first asks workers to stop through the study folder. If
writing the note fails, Praxic still tries to stop identified jobs through
the machine. If workers have already stopped, you get a warning to collect.
If the machine cannot be reached, check and stop its jobs directly. If
an adapter reports a different name for a ticket, Praxic reports both names,
keeps the work reserved and ignores that job's state until a successful
queue check shows only the expected name. A worker can still report its own
exit. Praxic remembers the conflict even if the check ends with `Busy`.
Praxic never cancels a disputed ticket. On Slurm a number may have been
reused, a job renamed or accounting left behind during a queue outage.
Check the owner with `sacct -D -j NUMBER` before using `scancel` or
`--confirm-ended`. A live job under that number blocks confirmation.
When a machine fails, `collect` without a name collects the other readable
pools before reporting the error. For GPU comparisons, both preview and
submission warn on reuse across machine names.
Outside Slurm the adapter can report the actual partition by setting
`PRAXIC_JOB_PARTITION` for the worker.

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
  runs, use `praxic show RESULT`. To inspect earlier or failed attempts,
  use [history](#find-an-earlier-run).
- `run` and `submit` auto-collect and stop once for a new failure or an
  uncertain submission. With targets, only problems those targets depend on
  stop them. Others give a warning until you `collect` them.
- `praxic cancel BATCH` stops local or Slurm work, also when Praxic cannot tell
  what every worker is doing. It names other batches still waiting for unpublished results,
  even if `scancel` fails. Cancelled batches and waits Praxic cannot read may be absent.
  Poll until the batch ends. Finished results are kept.
- A damaged result file is reported as a failure and stays in the archive.
  Close and collect the pool, then rerun that operation.
- Compute nodes need the same shared path. Agents on several login or compute
  nodes can [change one study together](#several-machines). Manage a `run` on the host
  that started it, even inside an allocation. Remote progress can lag.
- `running: true` includes workers whose end is unknown. Check `warnings`
  and Slurm `workers[].lifetime`. Each job needs a terminal scheduler state
  or a single-use worker exit. A live process or active scheduler state
  keeps the pool open. Only after independently
  verifying **every** worker stopped, use `collect POOL --confirm-ended`.
  This also works while Slurm cannot be reached, with a warning that nobody
  checked. It can archive a live pool. A job or worker that Praxic can see
  still refuses it, so stop that first. If a pool still cannot be collected,
  `collect POOL --set-aside` moves it to `.praxic/set-aside` without
  importing results, and its work can run again (exit `1`). It keeps even damaged
  `jobs.json` and `imported.json` under names ending in `.previous-...` and
  rebuilds those records from the study so you can restore the pool later.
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
  that cost, submit the solve separately. Its job then waits in the queue.
  In mixed pools a ready GPU command can take priority for cores, memory
  and whole-job use. This only defers CPU work another live kind can run.
  With zero idle time GPU jobs can leave when CPU workers cover all remaining
  work.
- Check `workers` and `waiting` in collection or under `pools[POOL]` in
  JSON status. Kinds follow request order. If submission stops halfway,
  collect the pool and resolve any uncertain reply before retrying.

### Start the next step before its inputs exist

You can `run`, `submit` or `add` work whose inputs another run or pool still
computes. It becomes a new batch that waits for them:

```bash
praxic submit mesh                 # a long job
praxic submit solution             # needs mesh, and starts nothing twice
praxic --json show solution        # pending.waiting says what it waits for
praxic --json collect "$POOL"      # the pool of solution. See awaits and blocked
```

The second report lists the operation and its batch under `awaits`.

- **When the input arrives**, the waiting workers take it without a client.
  You can collect the batches in any order. Collecting the solution also imports
  the mesh it used. If the machine that made the mesh is unreachable, plain
  `collect` still imports both results from their files and reports the machine
  error. The mesh pool stays open until you resolve it. If the mesh manifest or
  the result itself is missing, restore the files and retry collection. Praxic
  keeps the solution for that retry.
- **If the input fails**, is cancelled or loses all its workers, what needs it is
  `blocked`, `collect` gives the reason under `awaits` and exits with `1`.
  Correct the input and submit the last target again.
- **A correction can still arrive in time.** If the waiting batch has not given
  up, for example because its job is still in the Slurm queue, submit the target again.
  Only the corrected input runs, also if other operations make it now. `elsewhere` names the batch
  that has the rest, and `feeds` lists what will use the new results. `run` then exits with `1`, because your
  target is not done yet. In Python `run` returns `succeeded=False` in this case.
  Use `follow` to wait for the other batch.
  If the waiting batch gave up an input at the same moment, its work is under `unreached` and the
  command exits with `1`. Collect that batch and submit the target again.
  Jobs in the queue were only held back until the failed attempt ended. They can now start before the
  correction is done and then wait inside their walltime. A warning names them. If the correction
  takes long, cancel them and submit their work again.
- **If you change an input** after its run began, work that waits for it still uses
  the old value unless a newer run takes over first. `check` then says that the
  result is not current. New work on the changed input is refused until the old
  run ends or you cancel it.
- An input that has a usable result is not waited for, even if somebody repeats
  it with `--fresh`. A warning says so. To build on the repeat, name both in one step:
  `praxic submit mesh solution --fresh` runs the mesh again and then the solution. This also
  works while the mesh is already being repeated, and for steps between the two that you do not
  name. If the repeat fails, the solution is `blocked`.
- **Slurm jobs** that could do nothing yet can stay in the queue with
  `--dependency=afterany` on the jobs they need, so that waiting costs no
  allocation. If that pool has an idle time, they only wait for its jobs to start. See the
  condition with `submit --dry-run`, or pass your own, such as
  `--extra=--dependency=singleton`. Praxic adds conditions only for jobs on
  the same machine with the same adapter version and undisputed IDs.
  If a job has other work, needs a local run or waits across machines, it
  can start and wait inside its walltime. The same applies to adapters
  that cannot hold jobs in the queue. Allow time for the inputs to arrive.
- A local `run` waits in the foreground and says for what. Interrupt it as usual.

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
- You can add a child [before its parent finishes](#start-the-next-step-before-its-inputs-exist).
  Once you have collected an operation, you can also correct its input and add
  it again while others run.
- `add` answers `already queued` for a repeated request and `current` if
  nothing needs running. Each operation must fit a live or pending job.
  Retry if a worker left during admission.
- With additions, `collect POOL` gives `pool_counts` across all batches.
  A retry counts separately. Lists cover the initial batch. See `additions`
  or `collect POOL.1` for each added batch. Resubmit `unfinished` targets
  after workers stop.

### Keep a pool or collector running after an agent exits

A session can take `tmux` and `nohup` with it. Where user services are
available, save this as `collect.py`. Adjust the names.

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
- Slurm can reuse job numbers. See [how Praxic checks names](#try-another-machine-prototype).
- After an interruption or ambiguous reply, look up the `unconfirmed` name
  in `squeue` and `sacct`, then retry `collect`. If no job can still run,
  `praxic collect POOL --confirm-ended` overrides missing or stale accounting.
  A local process or a live queue entry under one of your numbers or names still blocks it,
  whoever it belongs to. So does active accounting while the queue does not answer.

### Using modules

Load modules before declaring templates and capture needed search paths with
`--env` (e.g. `--env LD_LIBRARY_PATH --env CMAKE_PREFIX_PATH`), plus a
toolchain version input so library changes count.

Single-rank, single-node jobs receive no `SLURM_*` variables so wrappers stay
portable; do not use `SLURM_JOB_ID` to detect whether you are on a cluster
(check for `/etc/profile.d/modules.sh` instead, and inspect `run.job_id` and
`run.partition` in `praxic --json show RESULT` for provenance).

## Find an earlier run

```bash
praxic history solution-4
praxic --json history solution-4
praxic history                         # all collected commands and space used
praxic history --limit 536870912       # keep up to 512 MiB, trim now
praxic history --remove 7              # use the number printed by history
```

History omits judgments, Lean proofs, work that never started and runs from before format 17.
Name a step or any result it made, even one you removed. Each row describes
one execution, oldest collected first. It gives the time, state, inputs,
log and paths for reading or copying files. JSON includes the command's
execution details, the original output file for each port under `outputs`,
and all names and ports under `names`. A command reused by several steps
appears once. A failed repeat leaves any previous binding alone. Check
`praxic check RESULT` for freshness. A history file by itself cannot supply
an input, satisfy a check, reach Lean or make Praxic reuse a command.

For example, after running the [first example](#describe-a-step-and-run-it)
twice with different inputs, save the first solution and compare it with
the present one.

```python
import shutil
import praxic

with praxic.open_study(".") as study:
    first = study.history("solution-4")["runs"][0]
    old = first["files"][first["outputs"]["solution"]]
    if "path" in old:
        shutil.copyfile(old["path"], "earlier")
        study.save(".", {"solution-4": "present"})
```

```bash
diff -u earlier present
```

For a checkpoint, use the relative name printed by history, such as
`first["files"]["restart/checkpoint"]`. Treat all paths as read-only.
Copy a file you need before another agent lowers the limit or starts more work.
Collect a pool to see its attempts. A path into a running pool can move
when collection archives it. Ask for history again.

The default is **15 GiB per study**. `study.history(limit=0)` drops nonempty
private files and keeps the records and logs. Successful outputs are protected
while available for reuse, even if a different run replaced them. `clean`
releases unbound runs from reuse. Their files then share the limit with
partial outputs, checkpoints and other regular files left in scratch.
Changing a staged input's mode or times leaves no history file if its
bytes are unchanged. If you edit its contents, history keeps the edited file.

Equal files can share disk space through hard links, including links to
stored inputs and results. Each retained path still counts its full length
toward the limit and `used`, even for sparse files. Five 10 MB checkpoints
can occupy 10 MB together and count as 50 MB. Removing one releases only
its name. The last link releases the space. The original sources, reusable
results, logs and records have no separate charge against this limit.
Older history stays as stored. If the filesystem refuses a link, Praxic
keeps separate copies.
A detached process that keeps writing can exceed the limit until the next trim,
so wait for all writers before the command exits.

Each worker skips files beyond its allowance for that batch. On collection,
a file larger than the study limit goes first. Then the oldest collected
files go until the total fits. The record gives the time and reason under
`dropped` and `reason`. Raising the limit cannot restore deleted files.

`study.history(remove=7)` forgets the execution under **all** its names
and releases its private files. Collect unfinished work first. If any
result still points to it, replace or remove that result first. This leaves
pool reports, their logs and failure notices intact. Run `clean` to release
unreferenced stored copies. This is not a way to erase sensitive information.

## Storage

`.praxic/` stores the records in `changes/` and content-addressed `blobs/`.
`changes/` keeps a small file for every change. `copies/` only saves time and can be deleted, for example
when your disk quota is full and `clean` is refused.
- `praxic drop NAME...` deletes result bytes while keeping their graph nodes;
  `praxic clean` releases unbound runs from reuse and applies the history limit.
  Finish collecting all
  batches before `drop` or `clean`.
- In Python, finish `with study.edit():` before calling `run`, `submit`, `follow`, `add`,
  `close_pool`, `collect`, `cancel`, `clean`, `drop` or changing history, because a database rollback cannot
  undo filesystem changes or cluster jobs.
- `praxic path NAME` prints a checked file path. Python returns a string.
  Use `open(study.path(name))` or `pathlib.Path(study.path(name))`.
- `praxic save DIR origin` writes `DIR/origin` relative to the study.
  Python `study.save("out", ["origin"])` can add a suffix like `.sha256`.
  Choose `origin=label` or `{"origin": "label"}` for an exact filename.
  JSON `files` and `digests` map data names to filenames and expected
  SHA-256 hashes of the exported bytes. `--check`
  (`check=True`) verifies without writing. Matching files can still be stale.

## Several machines

Agents on different machines can change a study at the same time if they reach it
over a shared filesystem with hard links, such as NFS or Lustre.

- A change that another machine overtook is made again on the new state, or refused
  as a whole. Only `with study.edit():` blocks need your help: catch
  `praxic.Conflict` and run the block again.
- In `run`, `submit` and `add`, a state word in `--select` means the state when
  this call first saw the item, so `final and stale` still asks for the steps
  of a decision the call just made current. Before each reservation Praxic
  checks the source files, names, tags and hiding again, including newly tagged data.
  A tag removed during the call matches nothing from then on. The report still
  lists work already done.
  If the plan keeps changing, they stop after ten attempts. Unrelated edits do not restart
  preparation. `follow` explains when the plan changes, pauses until the next
  check and gives up after ten minutes without progress.
- If Praxic cannot see a change it read before, it waits up to five seconds. Check that the
  named file is visible and try again. A different id means you should reopen the study
  and check your last changes.
- One process at a time holds a claim to update existing pools or remove
  stored copies. Another process that needs the claim waits briefly. If you get
  `Busy`, try again. Starting a new pool waits for earlier claims to end,
  then can reserve work without taking a claim. Running commands, waiting
  for a submission reply and checking for news usually leave the claim free.
- If `Busy` names a claim on another machine, Praxic cannot tell whether the
  holder is still alive. Verify that it stopped, for example with
  `ssh HOST ps -p PID` or because the machine is down. Then use the
  command from the message, `praxic take-over CLAIM`. If the process still runs, its
  next change is refused. Do not rely on that: it may be just moving a pool to the archive.
  A process that died on your own machine needs no confirmation.
- A local `run` elsewhere holds only its own operations. Use other targets, or wait.
- Two followers can work towards the same targets. They take turns collecting and reserving
  work. Neither holds the claim while sleeping or waiting for the machine to accept a job.
- Manage Slurm pools from a machine of the cluster that has the jobs. After interrupting
  a submission, use `collect POOL` to check which jobs were accepted. If the reply names
  two clusters, check and stop the jobs on both before using `collect POOL --confirm-ended`.
- Your machine can see changes from another one late, on NFS up to about a minute. You then
  read an older whole state. A change based on it is refused, not mixed in.

If several users share a study, all of them need to write in its folder and in everything below, for
example with a common group, `chmod g+s` on the folder and `umask 002`.

Never delete or replace files in `.praxic/changes`, also not old ones, and keep all of them when you copy
or move a study. Copy while nobody changes it. Try a new cluster first with
`python3 -B -m tests.two_nodes` from a checkout of Praxic: once between two compute nodes, and once between a
login node and a compute node. It needs an empty folder, submits nothing, and explains itself with `--help`.
Each node reports how often the test retried its own reads and how long that took. The count excludes
time waiting for another machine to send a message and retries inside Praxic.

## Hand over and combine

### Give someone a part of a study

```bash
praxic extract /tmp/review safe        # a claim, a result or an operation, or several
praxic --root /tmp/review status
praxic --root /tmp/review verify       # what it lacks
praxic --root /tmp/review trace safe
```

The new folder is an ordinary study with the same names. It holds everything `safe`
rests on: files, programs, runs with their commands and logs, claims, judgments and
their evidence. The reviewer needs neither your study nor your files, and can change, run
or judge things there. Your study stays as it is. Without names you get the whole study.
A [condition](#choose-data-by-tag-and-state) works too: `praxic extract /tmp/paper --select 'final and current'`.

- `praxic extract DIR` starts relative folders at the study, like `save`. The folder must be new.
- Results can be out of date, failed or never run. The report lists
  those under `not_current`, and the part gives the same states and reasons.
  The reports from `extract`, `verify` and `import` name unfinished work,
  its machine when submitted and what it was waiting for. Completed runs
  keep their recorded machine, pool and slot. The part has only collected
  results. Jobs and waits stay in the original study. Run the missing steps in the part or import a later copy.
- Your files are copied as they are now. If one changed after the run, the part also
  has the bytes that the run used. Files from outside the study go under `outside/`.
- A step brings the decision that chose it, the rule and its limit. A decision
  brings the steps it chose, including earlier ones it no longer wants.
  Each step keeps its last failed command, inputs, limits and available log.
  A future choice might need other data or templates. Include them too or
  extract the whole study. After import the rule looks up names and declares
  steps under the import prefix, even when it runs again.
- An operation brings all its results. A proof brings everything that its `Praxic.lean` exports, since it
  does not compile without them. Then `praxic prove` works in the part too.
- `extract` exits with 0 once the folder is written, even if something is missing. For a script, use the
  exit code of `verify` in the new folder.
- Tags come along with their notes. If a tag hides something in the part, the report says so under
  `hidden`. A condition leaves hidden matches out and counts them, unless you ask for them. The whole study includes them.
- If the program that Praxic started was installed on the machine, `verify` names it. It is not
  copied. What it loads or starts itself is unknown to Praxic.
- To bring a part into another study, use `praxic import /tmp/review checked`. Keep the
  folder, because the files stay there. For a newer version, extract to
  another folder and import that under the same prefix. Changes and withdrawals then reach what you
  built on it. See [Import a study](#import-a-study) for what happens to your own changes.

In Python: `study.extract("/tmp/review", ["safe"])`.

### Switch to another version of Praxic

**Close and collect every pool with the old version before switching.** A first listing can miss an older pool that has
no recorded ID. Stop edits and new work in all studies, including nested
ones. Keep both versions installed separately. Reading a study in formats 9 to 16 leaves
it unchanged. The first write upgrades it to format 17. Older workers cannot run
the new batches (format 14). You can acknowledge an already archived format 16
failure with `praxic collect ID` in the new version. History starts with new executions. An upgrade
cannot reconstruct earlier bindings or recover deleted files. Use the original checkout for studies from the
separate machine adapter, decision and shared study prototypes.

1. On the original host, use the submitting version. Save `--json status`
   and job receipts. Close open pools and wait. Verify each ID on its machine
   (on Slurm use `squeue` and `sacct`), or check local launcher and runner exits. Older jobs can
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

### Import a study

`praxic import upstream base` copies the graph under `base/`, with logs, failures and earlier
runs that can be reused. It also brings run history under the prefix. Repeating
the import keeps one entry per execution. A part takes the history of the steps
and results it includes, with the original limit. Import keeps your own limit.
Import again to propagate changes and withdrawals. You can work under
`base/` too. By default Praxic records what each import brought and compares the two versions.

- What changed only there is updated here, and what changed only here stays. The report lists
  yours under `kept_from_here`.
- What changed on both sides is refused. An operation counts as one thing, together with its
  outputs and rules. So does a claim with its statement and its judgment or proof. If you judged
  a claim, or named it as the reason of a rule, and they changed its text, you have to look again. Nothing is
  imported then, and the message says what to do.
- What you withdrew stays withdrawn until you restore it, whatever happens there.
- What you removed comes back if it is still there, and `came_back` names it. That is also how
  you take just one of their changes after a refusal. Remove yours and import again.
  To question a result, withdraw it.
- If you ran an imported operation yourself, your result stays while it is up to date, unless
  theirs changed since the last import and is up to date too. This is not about which run is later. If theirs
  replaces yours, it is listed under `replaced_results`.
- If only your study could follow a decision, importing the same study again
  keeps your steps and lists the decision under `kept_from_here`. If their run
  or what they made of it changes, the report names the decision under
  `replaced_results` when their choice replaces yours.
- If a note changed on both sides, yours stays and is listed under `kept_from_here`.
- `released` lists results that lost the operation behind them, because it no longer
  makes them there. If it got another name there, the old one is removed here, unless you still use it.
  Then the import is refused.
- `no_longer_there` lists names that are gone there. They stay here. After importing a
  part, `not_in_this_part` lists names that earlier imports brought and this one does not have.
- `no_longer_withdrawn` lists everything that an import had withdrawn and that counts again now.
- `older` appears if you import a version that was taken before the last one you imported. It
  puts everything back as it was then. This compares the times when parts were taken, so it
  misses a new part of an old part.
- A claim that says something else now is refused if an imported operation relies on it and is not in this part.
  Take a part that has both.

#### Discard experiments under a prefix

Suppose you changed `base/tolerance` and ran a finer calculation. Importing the
same study again keeps your tolerance and the steps it chose. To go back to
what is in the other study now, use either command below.

```bash
praxic import upstream base --discard-changes
```

```python
study.import_study("upstream", "base", discard_changes=True)
```

**This removes your additions under `base/` and replaces your edits, even if both
sides changed.** The extra steps disappear too. You get their results, files,
templates, decisions, claims, notes, withdrawals and tags, including which data
are hidden. The report lists the names `replaced` and `removed`. There is no
backup. Earlier runs remain available for reuse as usual until `clean`.

A whole copy made with `extract FOLDER` counts as the whole study.
A selected part, even if copied again, leaves omitted names from earlier
imports in place with their tags. If a tag also comes with the part, its
hiding setting applies wherever you use that tag. Your own additions under
the prefix still go. Importing gives a rule or judgment no new evidence
or confirmation.

Work outside `base/` stays. Its results can become out of date if an input
changes. An outside decision becomes `not followed` if a step it chose under
`base/` disappears. If outside work would lose an input, a template or a
tag, Praxic names the dependency and refuses the import. Change that
dependency first. Collect any unfinished work on the affected steps before
discarding changes.

#### Files and tags

Import outside `study.edit()`. If an earlier Praxic made the imports in your study, names that differ from
theirs count as yours and the import is refused. Import the version you have once more first. It is
equal, so Praxic knows from then on where it came from. Or use another prefix.

Source files stay in place. To move
the combined study, preserve paths such as `upstream/inputs/source.py`.
The imported graph needs no second copy of `upstream/.praxic` for checks.
Tags come along as `base/TAG`, so their "final" stays apart from yours. A hidden
tag stays hidden until you `tag base/TAG --show`. By default importing again updates only
which data the import tagged. Tags you add to imported data stay, also a `base/` tag that the import
had already put there. A note from the other study is taken over only while the tag has none here,
so your own `--about` stays and theirs does not follow later edits. If you take an imported tag off some data, it
stays off. If you delete an unused tag, importing the whole study brings it back with its note
and visibility. The report lists each tag the import creates under `created_tags`.
`kept_tags` names each incoming tag whose note, visibility or set of tagged data differs here,
even if you put it on data outside the import. For data outside a selected part, assignments
made only by earlier imports under the same prefix do not count as differences.
`lost_tags` lists your own tags on names that are gone.
An odd prefix works too, in double quotes if it has parentheses.

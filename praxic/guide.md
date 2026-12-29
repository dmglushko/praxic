# Guide

`praxic guide` prints this page and `praxic COMMAND --help` lists the options of
a command. Commands print short text, or everything as JSON with
`praxic --json COMMAND`. Python has the same operations as methods of
`praxic.open_study(directory)`, and returns what `--json` prints.

Lost, or new to a study someone else made? `praxic status` says where it stands
and what to do next.

Using C, C++ or another compiled language?
[Build the executable from source](#build-the-executable-from-source)
in the study so a reviewer can trace a result back to the code.

## The idea

- **Data** is a name with contents. The contents are a file of yours, a small file
  that Praxic keeps, or the result of an operation. A **claim** is data that
  makes a statement.
- An **operation** turns data into other data. There are three kinds: a command,
  a judgment by a person or an agent, and a Lean proof.
- An **assumption** is data that no operation produces. Code, parameters and
  unsupported claims are all assumptions.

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

A **template** says how to run something, as you would type it in a terminal.
`praxic use` creates a real operation from it. `name=data` uses existing data and
`name:=json` makes new data with these contents. For text, quote the JSON
string inside the shell argument. For example, `-i 'device:="RTX 3050"'`
gives the operation its own text. In Python a plain string names existing
data, even for `{device:value}`. If you see `There is no data named` and
meant literal text, write `inputs={"device": praxic.Text("RTX 3050")}`.
Both `use` and `clone` accept this form. A clone gets its own copy of an
inline value. A named input
such as `-i device=model` stays shared. Praxic refuses to overwrite an unrelated
source named `operation.device`. Choose another operation name or name the input
explicitly.

An output is written as `{name}` and is always a file. For each input the template
must say how the command gets it, as a **path** or as a **value**:

| In the command | The command gets | What counts |
| --- | --- | --- |
| `{matrix:path}` | A file called `in-matrix` | Its contents |
| `{matrix:path=m.txt}` | A file called `m.txt` | Its contents |
| `{matrix:path:own}` | A file with its own name, here `matrix.txt` | Its contents and that name |
| `{threads:value}` | The contents themselves, as text | The contents |

Here it runs `python3 in-code in-matrix 4 out-solution`. The prefixes leave
`matrix/` and `solution/` free for the script. `praxic plan` lists the work files
of each planned command, and a failure reports them too. Any data can be passed as a path
or as a value, also a result. Praxic does not look at what a value means.
It drops one line break at the end, and refuses contents that are not text or
are too large for a command line.

To share a setting, give it a name with `praxic value threads 4` and use
`-i threads=threads`. After `praxic value threads 8`, everything that uses it is
out of date. If you prefer to edit a file, `praxic file threads threads.txt`
works the same.

Several operations can share a template, and an operation can use results that do
not exist yet. Declaring something again under the same name replaces it, so you
can keep a study in a script and run the script repeatedly. Praxic refuses
to add an input to a template already in use. If you need another input,
such as a wrapper script, give the new template and its result fresh names.
If you set `--name`, choose a new operation name too. In Python the same
applies to `name=` in `study.use()`. Reusing an operation name replaces
that operation and can remove the old result names.

On shared storage, starting the CLI for every declaration can be slow.
Open the study once and group the changes in one edit. Use `edit()` on the
open study. Let errors leave the block so the whole edit rolls back.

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

Things to know about commands:

- A command runs in an empty directory that contains only its inputs. **Declare
  every file it reads**, also the ones it does not name:
  `-i helper=helper.py` in the template puts that input there as `helper.py`.
- No shell interprets the command. New declarations reject common bare
  operators such as `&&`, `|`, `;`, `>`, `1>>` and `2>&1` as separate words. A word like
  `a>b` stays one argument. To pass a literal operator, quote it inside
  the template string (for example `"echo '>'"`) or use a Python argument
  list. For actual redirection or pipelines, declare a script or pass the
  inputs as positional arguments to a shell. For example,
  `bash -c 'sort "$1" > "$2"' bash {data:path} {out}`.
- Any `{word}` in braces is an input or output. Put code with braces in a file.
- It sees your `PATH`, `HOME`, `CUDA_VISIBLE_DEVICES`, and thread limits such as
  `OMP_NUM_THREADS`, which equal the `cores` it reserves (one by default).
  To capture another variable, add `--env NAME` to the template.
- Absolute paths and installed libraries are not checked. Traces list machines
  and programs without a matching build under `environment_not_declared`.
- Outputs are single files. An output the command never mentions keeps
  the name you give it. For example, `-o report` without `{report}` expects
  the program to write `report`. If an output is missing, the error gives
  its port and expected file name. Pack a directory into an archive.
- Extract archives in a private subdirectory. A script can still overwrite
  a work file.
- A script that opens a file by a fixed name needs that name in the template:
  `{driver:path=driver}`, or `-o result=result` for an output. Praxic refuses
  an automatic name like `in-x` if another input or output is called `in-x`.
  Each file or directory name can take at most 255 bytes. A template that already
  has bare names keeps them when you declare it again.
- **A command does not see what your file is called**, so you can rename it and
  nothing runs again. If the program looks at the ending, choose a name that has
  it: `{mesh:path=mesh.json}`. For an output that is `-o plot=plot.png`.
- If the program reads something from the name, like the station in
  `station-042.csv`, write `{data:path:own}`. The name then counts like the
  contents, but the folder never does. A result has the name that its template
  gave it. What Praxic keeps, like `threads:=4`, has no name of its own.
- Two files of one command cannot have the same name. With `:own` that can happen,
  for example with two results of the same template.
- `-r cores=4` reserves resources: `cores`, `memory` in MiB, `gpus`, `nodes`,
  `ranks` per node, and `seconds` as the time limit (one hour by default).
  `-r cores=threads` takes the amount from the input `threads`, which must then
  contain a whole number and cannot be a result. Changing the
  cores, GPUs, nodes or ranks of a template puts its results out of date, because
  the command can notice them. More memory or time does not.
- On a shared machine, agree which devices are free before offering one to
  a local worker with `CUDA_VISIBLE_DEVICES=0 praxic run RESULT`. A local
  run with this variable unset has no GPUs. The variable limits visibility
  within a worker. Local runs by the same user coordinate matching GPU
  identifiers across studies. While a GPU is busy the operation stays
  queued and independent CPU work can run. Slurm controls devices inside
  its jobs.
- An input that ends in a slash is a **folder of files**. With `{parts/:path}` in the
  command, give `-i parts/a.csv=DATA -i parts/b.csv=OTHER`, any number of them. In
  Python that is `{"parts/": {"a.csv": "DATA", "b.csv": "OTHER"}}`. The command sees
  the names you give here, so they count. `{parts/:path=raw}` renames the folder.

**Repeated measurements** need an input that tells them apart. Otherwise the
second one is the same computation and Praxic reuses the first. Add
`-i repeat=` to the template and give each operation another `repeat:=1`. In
Python that is `inputs={"repeat": None}` in the template and `{"repeat": 1}` in
the operation. `praxic show RESULT` has the time and the cores.

**Sizing host memory.** `max_process_rss_mib` in `praxic show RESULT` is the largest
resident set of a single process reported by Linux
[`wait4`](https://man7.org/linux/man-pages/man2/wait4.2.html), in MiB.
Commands launched through `srun` omit it. Several compilers can be resident
at once. **Do not size a parallel build from this number.**

First run one representative operation alone with generous memory at the
intended parallelism. Check the site's memory accounting, for example
`sacct -j JOB -o JobID,AllocCPUS,MaxRSS,MaxRSSTask`. Slurm's
[`MaxRSS`](https://slurm.schedmd.com/sacct.html) is a maximum for one
task in a job step. The batch step can include the worker and other commands.
Allow headroom for missed peaks and larger cases. Use `-r memory` for the
command's combined demand per node and `--memory` for the job, allowing for
all concurrent commands and the worker.

## Build the executable from source

If you declare a prebuilt binary with `praxic file`, its bytes are an
assumption. A trace stops there even if you also declare the source file.
Make compilation one operation and pass its output to the next as the program.

Try this in an empty directory with a C compiler called `cc`.

```bash
cat > square.c <<'EOF'
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    if (argc != 3) return 1;
    int x = atoi(argv[1]);
    FILE *out = fopen(argv[2], "w");
    if (!out) return 1;
    fprintf(out, "%d\n", x * x);
    return fclose(out) != 0;
}
EOF
cc --version > compiler.txt
praxic init
praxic file square.c
praxic file compiler.txt
praxic template compile 'cc -O2 {source:path=square.c} -o {binary}' -i compiler= -o binary
praxic use compile -i source=square.c -i compiler=compiler.txt -o binary=square
praxic template compute '{program:path} {x:value} {answer}' -o answer
praxic use compute -i program=square -i x:=7 -o answer=square-7
praxic run square-7
praxic read square-7
praxic trace square-7
```

`read` prints 49. Under `Steps`, follow `square-7` to the binary `square`
and then to `square.c` and `compiler.txt`. To start at the binary, run
`praxic trace square`. Use the same `program=square` for more cases.

`-i compiler=` makes the version report count for reuse without passing it
to the command. Refresh it when the compiler changes. The report alone
cannot identify every installed header or library.

### Check the build later

After the run, before editing the source or changing any inputs,
[copy the study and its inputs](#hand-over-and-combine).
In the copy, check both results and inspect the two steps.

```bash
praxic verify && praxic check square square-7
praxic trace square-7
praxic show compile:square   # current compiler command and input names
praxic show square.c         # current source path and digest
praxic show square           # binary digest and inputs used to build it
praxic show square-7         # result digest and program that ran
```

In this example, `run.inputs.source` for `square` shows the first 12 characters
of the source digest. `check` compares the full digests.
The full digest of `square` matches `run.program.digest` for `square-7`.

When the program matches a build visible under `Steps`, the trace lists
only the machine for that run under `Recorded, but not declared as inputs`.
The compiler still appears there. If the program input is currently a
prebuilt file, its path and digest appear too. The same applies if you
left the build out with `--levels 1`.
If the command's recipe has changed, the trace keeps the recorded program
path and digest. The new template may give that path to another input.

**The trace follows the current declarations.** A run records the bytes
used at each input. If you replace a prebuilt program with a later build
that produces identical bytes, the result stays current and the trace now
leads to that build. The digest alone cannot tell you which build supplied
the program at the time. Keep the original declarations with the copy.

If you change `x * x` to
`x * x * x`, it still names `square.c`. The stored copies pass `verify`
and `read` still prints 49. But `check square square-7` identifies the
changed source and reports `square` as `out of date` and `square-7` as `waiting`.
If you rebuild only `square`, the old result still comes from the earlier
binary. The trace now shows `in-program`, the worker's copy of that binary,
and says its digest differs from `square`. Run `praxic run square-7` to
compute the new answer.

### Capture stdout

Suppose your C++ program takes no arguments and prints the answer. Start
in a fresh directory with a copy of `energy.cpp`. Keep the `.cpp` extension
in `{source:path=energy.cpp}` so the compiler sees it.

In the C example, `{program:path}` comes first, so Praxic makes the working
copy executable. Here Bash comes first. The wrapper must set execute
permission itself to avoid `Permission denied`.

```bash
c++ --version > compiler.txt
praxic init
praxic file energy.cpp
praxic file compiler.txt
praxic template compile 'c++ -O2 {source:path=energy.cpp} -o {binary}' -i compiler= -o binary
praxic use compile -i source=energy.cpp -i compiler=compiler.txt -o binary=energy

cat > capture.sh <<'EOF'
set -e
chmod u+x "$1"
exec "./$1" > "$2"
EOF
praxic file capture.sh
praxic template capture 'bash {wrapper:path} {program:path} {out}' -o out
praxic use capture -i wrapper=capture.sh -i program=energy -o out=energy-total
praxic run energy-total
praxic read energy-total
praxic trace energy-total
```

In `praxic show energy-total`, `run.program` describes Bash. Follow `energy`
in the trace to its build.

For a local `#include "stats.hpp"`, declare `praxic file stats.hpp` before
the build and add `-i header=stats.hpp` to both `template compile` and
`use compile`. The first sets the name the compiler sees and the second
supplies the file. For a larger project, declare the build script and a
frozen source archive including the headers and build files.
See [Using modules](#using-modules) for an example.

## What is up to date?

`praxic check` compares every result with the current inputs. It runs nothing,
and exits with 1 if something is not up to date.

| State | Meaning |
| --- | --- |
| `current` | Its run used exactly what the graph says now, and so did everything above it |
| `assumed` | A claim that nothing supports. Fine to use, but not established |
| `not run` | No result yet |
| `out of date` | An input or the command changed. `reasons` says which |
| `waiting` | Its own run fits, but something above it is not current |
| `needs review` | The evidence of a judgment changed |
| `withdrawn`, `unsupported` | You withdrew it, or something it rests on |
| `missing` | The file is gone |

`praxic run` brings results up to date, all of them or those you name. It reuses
any earlier run with the same inputs, so undoing an edit costs nothing. If a
rerun gives the same bytes as before, nothing after it runs again.
`--levels 1` checks a result against its own inputs only.

`praxic plan RESULT` uses the results collected so far. It changes nothing.
A build can appear in the plan while a worker is already building it, or
after it finishes but before collection. Use `praxic status` to find the
batch ID, then `praxic --json collect BATCH` to import finished results.
If `running` is true and the build is in `unfinished`, collect again later.
Plan again after collecting the build.

From a second terminal, `praxic status` shows counts per batch and names
failed operations. Use `praxic --json status` for individual operations on
local or Slurm workers. If a batch appears under `unreadable`, check the
reason and use the submitting version for older formats.
Look up `operations[BATCH][OPERATION]` for `queued`, `running`, `finished`,
`failed`, `blocked` or `unfinished`. Queued includes waiting for inputs.
Running means a worker has claimed the command. Operations sharing that
command share its progress. Finished includes reuse. Status reads files
only, so a remote worker's last claim can outlive it. Use
`praxic collect BATCH` to poll Slurm and import published results.
It reports the same states under `operations` for that batch. A true
`submitting` means the job list can still change.

Use `praxic cancel BATCH` for a local run or Slurm submission. This requests
a stop. Poll until the batch ends. A failed `scancel` leaves the stop
request in place for workers. Retry cancellation after a submission reply
or scheduler error. A result published during cancellation still counts.
Once submission is settled, collecting a finished operation releases its
name even if other operations in that batch are still running. See [giving a pool more work](#give-a-running-pool-more-work).

In the report from `study.run()` or `praxic --json run`, `ran` lists the
operations executed successfully and `reused` lists the names of results
taken from earlier runs.
`unchanged` counts operations in the requested work and its dependencies
whose results were already in place. Each operation counts once, however
many files it produces. For example, if a new scoring step writes two CSVs
from an archive made by one current operation, `ran` lists the scorer and
`unchanged` is 1 for the archive producer. Repeat the same request without
edits and `ran` is empty while `unchanged` is 2.

If you declare predictions or notes as inputs, keep a frozen copy in each
study. Appending later notes to a shared file can trigger expensive reruns.

To compare two versions of a program, declare the new one as another file and
clone the operation:

```bash
praxic file solver-v2.py
praxic clone solve:solution-4 -i code=solver-v2.py -o solution=solution-v2
praxic run
praxic compare solution-4 solution-v2
```

`compare` lists where the two results come from different inputs.
`praxic run NAME --fresh` repeats a run on purpose.

## What does it rest on?

Use `praxic list` to find the name to give `trace` or `read`. A file written
by `save` can have a different name from the result in the study.

```bash
praxic trace solution-4       # back to its assumptions
praxic affects matrix         # everything a change would touch
praxic assumptions            # of the whole study
praxic withdraw matrix "Wrong sample"
praxic view graph.html        # the graph as a page
```

If `trace` lists the executable as an assumption, the study records which
binary ran. To follow the trace to the source, [record the build](#build-the-executable-from-source).
If another study already built it, [import that study](#hand-over-and-combine)
and use its prefixed result name as the program input.
If the trace reaches the source, [check the build](#check-the-build-later)
to see whether the source still matches.

To identify a Slurm job, follow the trace to the output of the cluster
command. Run `praxic --json show RESULT` on that output. Look for
`run.job_id`, `run.partition` and, for GPU work, `run.gpus`. A later
score has its own run. On one node with one rank, the worker can record
the job ID even though the [wrapper](#using-modules) receives no `SLURM_JOB_ID`.

## Which input matters?

By default every output of an operation depends on every input. If you know
better, say so with a claim:

```bash
praxic claim threads-irrelevant "The number of threads does not matter"
praxic ignore threads --template solve -o solution \
  --because threads-irrelevant --given code=solver.py
praxic map solution-8
```

```text
Map of solve-8, from the template solve
            code     matrix   threads
  solution  depends  depends  no
  timing    depends  depends  depends
solution, threads: no, because of threads-irrelevant
```

This **map** belongs to the operation. The template has a general one, and an
operation follows it unless it says something else. The map is worked out from
what you said, so it is always up to date.

- **`ignore`** says that an output does not depend on an input. Results from other
  values of that input are then reused, and tracing shows the claim instead of the
  input. Each result still remembers what was really used and which claim
  allowed it. If you withdraw the claim, results that relied on it go out of
  date and the others stay.
- **`depend`** says that it does. With `--operation solve-8` this replaces what the
  template says, for that input and the outputs you name. `praxic inherit`
  takes it back, and the template counts again.
- **`depend --because solver-correct`** vouches for an input that does matter, for
  example "the solver is correct" for its code. Tracing goes to the claim, but
  changing the code still causes a rerun. If you withdraw the claim, the results
  become `unsupported`.

`-o` limits a statement to some outputs. The number of threads matters for a
timing. What you say about a template also counts for operations that exist
already. `--preview` shows which results it reaches, without changing anything.

**What was the claim made for?** `--given code=solver.py` says that it was made for
this program. If the program or the command changes, the claim stops counting
until you look at it again and call `praxic confirm threads-irrelevant`. Running
your study script again is not enough. Use `--always` for a claim that
holds whatever the other inputs are. Praxic cannot know which one is right, so
you have to choose.

Good to know:

- One output and input can have several claims. One that counts is enough.
- A claim that needs review, is withdrawn or rests on something out of date does
  not allow reuse. `praxic trace` and `praxic map` say why a claim does not count.
- If an operation has a statement of its own and its claim stops counting, the
  output depends on the input. It does not fall back to the template.
- An input that never matters can be marked once in Python and used in many
  operations: `eight = praxic.irrelevant(8, because="threads-irrelevant",
  given={"code": "solver.py"})`, then `inputs={"threads": eight, ...}`. This writes the
  same statements for each operation, and drops them when you use another input.
- `praxic remove --template solve` allows no new operations. Those that use the
  template keep it, and it disappears with the last one.

If one output can be reused and another is missing, the command runs and all
outputs come from the new run. Name only the result you need to avoid that.

## Judgments

```bash
praxic judge threads-irrelevant -e difference --who "Ada" \
  --reasoning "The difference is far below the accuracy we need"
```

A judgment turns a bare claim into one with a reason and evidence. The written
reasoning is an input that nothing produces, so traces show it as the
assumption. When the evidence changes, the claim needs review. Look at it again,
then use `praxic confirm CLAIM --who NAME` or judge with new reasoning.

Keep failed attempts, or say in the reasoning how many there were. The best of twenty
variants is weaker evidence than the only one you tried, and nobody else can see that.

A claim cannot support itself. For the results that serve as its evidence it does
not count, and they are listed under `evidence_kept_exact`. If such a result
was reused thanks to the claim, using it as evidence puts it out of date. It has
to run with its own inputs first, then you can judge again.

## Lean

Set `PRAXIC_LEAN` to a Lean release, the directory that contains `bin/lean`, or
put `lean` on the `PATH`. Praxic is tested with Lean 4.37.0.

```bash
praxic claim safe "The error is below one percent" --lean "error < 1 / 100"
praxic export proof error=convergence:/error safe=safe
```

This writes `proof/Praxic.lean`. Each number becomes an exact rational `error`
with the axiom `error_eq`. `data:/a/b` picks a number out of a JSON result. A
claim becomes a proposition, here `safe`, with the axiom `safe_holds`. Write your
own files next to it:

```lean
import Praxic
open Praxic

theorem error_is_small : safe := by
  unfold safe
  have := error_eq
  grind
```

```bash
praxic prove proof
```

You declare nothing for a proof. Every theorem becomes an operation, linked to
exactly the results, claims, lemmas and axioms it used.

- A theorem whose type is an exported claim proves that claim. For other claims
  use `--proves THEOREM=CLAIM`. Whether the Lean statement says what the text
  means is an assumption of its own, called `meaning:CLAIM`.
- An `axiom` in your files becomes a claim that nobody supports yet.
- Theorems with `sorry` are listed as `unfinished` and not recorded.
- A number you type by hand has no origin. Export it instead.
- Praxic writes `Praxic.lean` again before each check, so new results reach the
  proof. `--import MODULE` lets it use your definitions.
- A directory with a Lake file is built with Lake.

## Slurm

```bash
praxic submit --jobs 4 --minutes 120 --partition compute
praxic collect
```

Each job is a worker that takes operations until none are left, so many short
ones share a job. Save the batch ID from `submit`. Use `praxic --json collect BATCH`
to import finished results and check that particular batch, even after another
client collected it. Without a name, `collect` looks at active batches and
failures archived before their report reached the caller. A named poll
by pool ID reports the whole pool. Naming an addition imports the pool
and returns just that addition. Named requests to run, submit, collect or cancel
warn about unread failures in other batches. The warning leaves those
reports unread. Use `collect` to see them.
An empty answer says nothing about earlier jobs.

- Exit 0 means all reported batches finished successfully. Exit 1 means a batch
  is still running or has failed, blocked or unfinished operations. Exit 2
  means the command itself failed.
- While `running` is true, poll again later. `jobs` lists live jobs and
  `job_ids` lists all jobs. The report includes earlier polls' completed work.
  When jobs end, check `failed`, `blocked` and `unfinished` even if Slurm says
  `COMPLETED`. Workers stop a minute before the job limit. Allow time for
  the longest command, then submit again to finish the rest. Spares wait
  for unfinished work until the batch ends or their allocation runs out.
  Waiting consumes allocation. Request fewer jobs for a long tail of work.
  After three vanished workers a survivor reports a failure. Clean stops
  and walltime expiry do not count.
- The final report names its `archive` at `.praxic/history/BATCH`. It holds
  `report.json`, the manifest, worker results and full logs in `logs/`.
  Command logs start with the task's zero-based index in the manifest.
  Local runs keep an archive on success and failure. In the JSON report,
  look up failed commands under `executions`. Successful runs keep details in
  `show RESULT` and the archive's numbered `results/` files. The `log_file` is relative to
  the archive. A negative `returncode` gives the signal number with a minus
  sign. A zero exit can still fail if an output is missing or cannot be saved.
  For failures and work left unfinished, `logs` maps operation names to
  paths under that directory, or an empty list if no command log exists.
  While active, paths are relative to `.praxic/batches/BATCH`.
  Check `worker_logs`, `stopped` and any `job_outcomes` for early exits.
  If a log is empty, check whether
  the script redirected its errors to a temporary file. A shell trap may
  have deleted it. Send diagnostics to stderr before removing the file.
  `clean` leaves archives alone. Move them elsewhere when space is tight.
- `run` and `submit` collect automatically. With targets, they check batches
  containing requested operations or their dependencies. Unrelated failures
  stay available for collection. Without targets, they check all batches.
  A new relevant failure or uncertain submission stops the command. Inspect it with
  `praxic collect BATCH`, then retry. Check the current graph with
  `praxic check RESULT...` after collection, especially if inputs changed.
  If polling or import fails, check each saved batch ID and retry collection.
  Praxic checks the queue and imports all selected batches before archiving
  any of them. A failure and an uncertain submission can appear together.
  If printing the report is interrupted, the next unqualified `collect`,
  `run` or `submit` reports the failure again. Once delivered, an old
  failure stays in explicit collection reports without stopping another
  automatic collection. A later failure gets its own notice.
- A damaged result is reported as a failed operation. Praxic imports
  intact results and keeps the damaged file in the final archive. Use
  `praxic close POOL`, wait for the workers to finish and collect the pool
  before rerunning a command with a damaged result. If the collector reports
  a stale listing, retry collection once the filesystem shows the file.

### Combine CPU and GPU jobs

For a declared target called `post`, repeat `--worker` with one JSON object
per kind. For instance, ask for two CPU jobs and one GPU job.

```bash
praxic submit post \
  --worker '{"jobs":2,"cores":4,"memory":4096,"partition":"cpu","extra":["--exclusive"]}' \
  --worker '{"cores":2,"memory":2048,"gpus":1,"partition":"gpu","account":"lab","minutes":30}'
```

In Python pass a list of dictionaries as `workers`. Each kind takes
`jobs`, `cores`, `memory` (MiB), `gpus`, `nodes`, `minutes`, `partition`,
`account`, `qos`, `constraint`, `python` and `extra` (a list of arguments).
Put job options inside the objects. `--idle-seconds` and `--fresh` still
apply to the whole request. Each object defaults to one job, one node,
one core, 2048 MiB per core, zero GPUs and 60 minutes. Without `--worker`,
`submit` still sizes each job for the largest requests.

Each command must fit a single job, including cores for all ranks per
node. Praxic checks the whole plan before asking Slurm. A command's
time limit is an upper bound. Choose job minutes for the expected work,
waiting time and one minute for shutdown.

Here is a complete example for an empty study. Substitute your partitions
and account. The commands copy text and record the devices they see.
With local Slurm stand-ins and simulated device 7, this printed `mesh`,
`-1`, `7`, `-1` on separate lines. The two CPU steps need more host memory
than the GPU job offers.

```python
import time
import praxic

with praxic.open_study(".", create=True) as study:
    for name, parent, resources in [
        ("mesh", None, {"memory": 3000}),
        ("solve", "mesh", {"gpus": 1}),
        ("post", "solve", {"memory": 3000}),
    ]:
        command = "cat {src:path} > {out}" if parent else "echo mesh > {out}"
        study.template(name, ["sh", "-c", command + "; echo $CUDA_VISIBLE_DEVICES >> {out}"],
                       outputs=["out"], resources=resources)
        study.use(name, name="do-" + name, inputs={"src": parent} if parent else {},
                  outputs={"out": name})

    pool = study.submit("post", workers=[
        dict(cores=1, memory=4096, partition="cpu", extra=["--exclusive"]),
        dict(cores=1, memory=2048, gpus=1, minutes=5, partition="gpu", account="lab"),
    ])["pool"]
    while (report := study.collect(pool)[pool])["running"]:
        time.sleep(1)
    if report["failed"] or report["unfinished"] or report["blocked"]:
        raise RuntimeError(report)
    print(study.read("post").decode())
```

Jobs may start in any order. A worker stays for commands it can run,
including a child waiting for inputs and work it could take over after a
crash. This can spend an entire GPU allocation waiting for a CPU job.
If the wait costs too much, collect the mesh before submitting the solve.
GPU workers try ready GPU requests first within a batch. They can still
take smaller CPU work, even if a GPU request becomes ready moments later.

Check `pools[POOL].workers` in JSON status and `workers` in collection.
Each entry shows its kind (numbered from one in request order), size,
job ID and state. Status reads shared files. Collect queries Slurm.
`waiting` explains missing workers by operation, including dependencies.
A pending job can still start. If submission stops halfway, keep the
reported pool ID and collect it. Resolve an [unconfirmed reply](#recovering-an-interrupted-submission)
before retrying. Accepted jobs can finish independent work. After the
pool ends, submit any unfinished targets with enough capacity and time.

### Give a running pool more work

A pool is the local worker of one `run` or the jobs of one `submit`. Its ID
is the first batch ID. Start it with work that needs running. If everything
is current, no pool starts. For example, in a study with a declared
`coarse` result, run `praxic submit coarse --cores 4 --idle-seconds 120`.
Copy the ID into `POOL`. After inspecting the result and declaring the next
step, use the same allocation.

```bash
praxic status
praxic --json collect "$POOL"    # repeat until coarse is finished
praxic read coarse
# Declare fine here, or change the input of a collected operation.
praxic add "$POOL" fine
praxic close "$POOL"
praxic --json collect "$POOL"    # repeat until running is false
```

With `praxic run coarse --idle-seconds 120`, leave that terminal running.
The CLI prints the pool ID and idle wait to standard error. Use the same
commands in another terminal. You can also find the ID in `status`.
Any client with write access to this study on the submitting host can
add work, close the pool or cancel it. Close stops further additions and
ends idle waiting. Accepted work continues. Cancel also stops commands.

- **By default workers leave as soon as the work runs out.** With zero
  wait, add while work is still running or pending. A positive wait starts
  when a worker sees no remaining work it can do. In mixed pools each
  worker leaves separately. Waiting uses allocation, including
  on spare workers. It cannot extend walltime. Workers poll shared files.
  NFS can cache a missing entry for 30 to 60 seconds. Short waits leave
  little time to inspect a result and can expire before you issue `add`.
- Use `collect POOL` before adding a child of an earlier operation.
  Unfinished parents cannot cross batches. A collected result can feed a
  new command while unrelated commands run. You can also change the
  input and add the same operation again immediately after collecting it.
  After collecting a failure, correct the input or recipe and ask for the
  child again. Praxic can plan the corrected parent and child together.
- `add` returns the pool, batch ID and state. Repeating the same pending
  request says `already queued`. A conflicting request tells you what to
  collect. A reusable result says `current` and needs no batch. Use
  `--fresh` to repeat a measurement deliberately. After a lost reply,
  collect before retrying, especially with `--fresh`.
- Check `pools[POOL].batches` and `operations[BATCH]` in JSON status.
  In `collect POOL`, the first batch is at the top level and each addition
  has its own report in `additions[BATCH]`. Text summarizes queued,
  running and finished operations.
  Use `praxic --json collect POOL.1` or `study.collect("POOL.1")` with the
  actual addition ID to inspect one. Its `running` refers to that addition
  and `pool_running` to the jobs. Cancel takes the pool ID and affects
  all its batches. Check each report, even after
  a successful correction. The original failure stays visible. Addition
  log paths start at its `directory` inside the pool or its archive.
  `closed` means admission ended. Jobs can still be running.
- Workers take turns between ready batches as resources become free.
  An addition cannot interrupt a running command. Every new command must
  fit a remaining live or confirmed pending job. If a worker leaves during
  admission, retry the rejected addition. If the pool closed,
  jobs ended, or time ran out, collect and submit any unfinished targets
  again. An accepted addition can lose its workers before it starts.

Here is a complete example for an empty study on Slurm. In a test with local
stand-ins for the Slurm commands, one submission printed 16 and then 64.
Both runs of `trial` stay in the record.

```python
import time
import praxic

with praxic.open_study(".", create=True) as study:
    study.value("size", 4)
    study.template("square", ["sh", "-c", "echo $(({n:value} * {n:value})) > {answer}"],
                   outputs=["answer"])
    study.use("square", name="trial", inputs={"n": "size"})
    pool = study.submit("trial.answer", minutes=10, idle_seconds=120)["pool"]

    def result(batch):
        while True:
            report = study.collect(pool)[pool]
            part = report if batch == pool else report["additions"][batch]
            if part["failed"] or part["blocked"] or (part["unfinished"] and not report["running"]):
                raise RuntimeError(report)
            if not part["unfinished"]:
                return int(study.read("trial.answer"))
            time.sleep(1)

    try:
        first = result(pool)
        print(first)
        if first < 50:
            study.value("size", 8)
            added = study.add(pool, "trial.answer")
            print(result(added["batch"]))
    finally:
        if pool in study.status()["running"]:
            study.close_pool(pool)
    while study.collect(pool)[pool]["running"]:
        time.sleep(1)
```

### Collect, check and save in one process

On shared storage, you can avoid three CLI starts by opening the study
once. Save this as `export.py` and run `python3 export.py BATCH` from the
study directory with the batch ID from `submit`. Replace the result names
with your own. The script stops before writing if work is outstanding,
an earlier failure needs attention or a selected result is out of date.

```python
import sys
import praxic

with praxic.open_study(".") as study:
    reports = study.collect(sys.argv[1])
    for batch in reports.values():
        if batch["running"] or batch["failed"] or batch["blocked"] or batch["unfinished"]:
            raise SystemExit(reports)
    names = ["summary.json", "plot"]
    check = study.check(*names)
    if not check["current"]:
        raise SystemExit(check["problems"])
    print(study.save("results", names)["folder"])
```

### Recovering an interrupted submission

If `submit` stops before printing a job ID, run `praxic status` and
`praxic --json collect BATCH` on the same cluster. Praxic saves the job name
before asking Slurm and tries to recover the ID from the queue or accounting
records. A partial submission can still have running jobs.

If `sbatch` printed a number and then failed or printed extra lines,
look for `sbatch_stdout` in the collection report. Use that number to help
find the job. Praxic checks the job name before adding the ID to `job_ids`.
A warning mentioning a bad option or account does not prove rejection.
Even with a familiar refusal, conflicting or unknown `sbatch:` messages
leave the submission uncertain. Praxic ignores lines marked `warning:`
or `info:` and site notices without the `sbatch:` prefix.

An `unconfirmed` name means the request might have reached Slurm. Praxic
imports completed work, keeps the batch open and reports `running` until
the uncertainty is resolved. Check that exact name in `squeue --me -o "%i %T %j"`
and `sacct -X -S YYYY-MM-DD -o JobID,JobName%60,State` from the submission
date. Accounting can lag. Retry collection first. Only if you have established
that no job can still start or run, use `praxic collect BATCH --confirm-ended`.
This also overrides stale accounting that still says `RUNNING` after a
job has ended. It cannot override a job in the queue, a submission still in
progress or a live local worker. An accepted confirmation releases the
reservation and preserves results and logs.
If Slurm rejected a memory request, [revise it](#revising-a-memory-request)
before resubmitting the same targets. Keep the operation and output names.

### Revising a memory request

Before submitting, divide the job's MiB per node by its CPUs per node and
round up. Compare that number with the partition's limit per CPU. For
example, 19000 MiB on two CPUs needs 9500 MiB per CPU. If the limit is
8000, three CPUs would fit the same budget at 6334 MiB per CPU.

If `sbatch` fails, the message shows this division for the job Praxic
requested. If you supplied a Slurm memory option in `--extra`, check that
option directly. Praxic does not check the partition limit.

If Praxic says `Submission uncertain`, follow the
[recovery steps](#recovering-an-interrupted-submission) before retrying.
When the batch ends with unfinished work and no job ID for the request,
`collect` repeats the advice in `warnings`. The figures come from the
original submission even if you have since changed the template.

If only the job size needs changing, adjust `submit --cores` or `--memory`.
Keep enough for the largest command and leave headroom for the worker.

If the command's reservation was wrong, repeat the full `praxic template`
command with the **same name** and a corrected `-r memory=AMOUNT`. In Python
repeat `study.template()` with the corrected `resources`. This updates all
operations using that template. Check the resources with `praxic show OPERATION`.
Use the name you gave the operation or, by default, `TEMPLATE:FIRST_OUTPUT`.
For example, after `praxic use solve -o result=solve`, run
`praxic show solve:solve`. The shorter `praxic show solve` shows the output.
In Python, check `study.template_spec("solve")["resources"]`. Then plan
and submit the original targets. There is no need to repeat `use`.
A new operation claiming the same output would get an `already produced by`
error.

### Job sizes and shared studies

- The study directory must be on a filesystem that the nodes see at the same
  path. Only the machine where you call `praxic` opens the database.
- Use one login host per study. When another client is updating batches,
  retry a busy command after it finishes. If a batch already owns the
  operation, collect it later. Independent operations can run together.
  After a local launcher dies, use `collect` on the same host to recover
  completed work and release unfinished operations.
- If two login hosts submitted the same operation, collection stops
  before choosing a result. Wait for both jobs to end. Save a copy of the
  study, inspect the two named directories under `.praxic/batches`, and
  move the batch you want to set aside outside that directory. Collect the
  remaining batch. Keep the copy for any other results from the first one.
- A job can run operations needing fewer nodes than the allocation.
  Multi-node steps occupy the whole worker. Each job requests one task per node
  and, with automatic sizing, enough cores, GPUs and host memory
  for the largest request of each kind. With no memory request the default
  is 2048 MiB per CPU. Use `submit --cores 2 --memory 8192` for 8192 MiB per
  node. Slurm gets 4096 MiB per CPU (rounded up as needed). The worker
  reserves each command's `-r memory` from the node budget. An undeclared
  amount counts as zero. GPU memory is separate.
- `--extra=--exclusive` passes another option to `sbatch`. To supply Slurm's
  memory option yourself, omit both `--memory` and `-r memory`. In that case
  the worker cannot account for memory. Use `--jobs N` for several workers.
  Leave job names to Praxic. Use job options directly for CPU and GPU
  counts, nodes, time and partition. Avoid arrays and conflicting overrides.
- Check the partition's limit on running jobs per user. If it is one, share
  one worker among many short operations.
- A command with several ranks or nodes starts through `srun` on Slurm.
  Outside Slurm, multiple ranks on one machine require `mpiexec` and
  `taskset` on the search path. All ranks share the operation's reserved
  CPUs and GPUs. Arrange for one rank to write each output. Template
  `cores` are per rank, `ranks` per node. A template with `-r cores=2 -r ranks=3`
  reserves six CPUs per node, with two threads per rank. Job `--cores`, host
  memory and GPU counts are per node.

### Using modules

Load the toolchain before declaring templates and submitting jobs.
To give a command the module's search paths without loading the modules
in every script, capture the variables it needs. For example, load a module
that sets both paths below. Here `build.sh` takes the source archive as
`$1` and writes the executable to `$2`.

```bash
praxic file build.sh
praxic file source.tar
praxic template build 'bash {script:path} {source:path} {binary}' -o binary \
  --env LD_LIBRARY_PATH --env CMAKE_PREFIX_PATH
praxic use build -i script=build.sh -i source=source.tar -o binary=solver
```

In Python use `env=["LD_LIBRARY_PATH", "CMAKE_PREFIX_PATH"]` or a dictionary
of names and values. Missing variables are errors. Praxic records the actual
values at declaration in the template. They travel with the study and are
visible in `praxic show build` and batch files. **Never capture secrets.**
Redeclare after changing modules. Changed values count for reuse. Files at
those paths can change independently, so declare version information too.
The submitting shell still supplies `PATH`, and the worker controls GPU
visibility, thread limits, temporary storage and Slurm settings.

On one node with one rank the command receives no `SLURM_*` variables,
even inside an allocation. A missing `SLURM_JOB_ID` does not mean the run
was local. For the actual job, inspect `run.job_id` and `run.partition` in
`praxic --json show RESULT`. The worker passes Slurm variables to `srun`
when launching several ranks or nodes. You cannot capture them with `--env`.

For a wrapper shared between a laptop and a cluster, check for the
module setup script before loading libraries. Testing `SLURM_JOB_ID` here
can skip the load and leave a single-rank command without its libraries.
Use `OMP_NUM_THREADS` for the cores reserved for this command per rank.
The worker can have more cores.

For example, declare `bash {wrapper:path} {exe:path} {result}` for a program
that accepts `--threads` and writes to stdout. This wrapper assumes only
the cluster has this setup script and the laptop already has the libraries.
Adapt the path and module names to your installation.

```bash
set -e
threads=$OMP_NUM_THREADS
if [[ -r /etc/profile.d/modules.sh ]]; then
    source /etc/profile.d/modules.sh
    module load 2025 gcc/13.3.0 cuda/12.9
fi
export OMP_NUM_THREADS="$threads"
chmod u+x "$1"
exec "./$1" --threads "$threads" > "$2"
```

Declare the toolchain version as an input if it affects the result.
Praxic tracks the wrapper's contents, but cannot see which modules it loaded.

Slurm jobs use the submitting Praxic installation even from a directory
containing another checkout. Leave that installation in place. `run.env` in
`praxic --json show RESULT` lists the captured settings a run received.

### Measuring GPU performance

`--partition` only places new work. It does not change the inputs. If a
GPU result came from a different or unknown partition, an explicit partition
request gives a warning in `submit`, even when no job is needed. A worker
may discover reuse only after an input is computed. In that case look for
`warnings` in `collect` or the command that collected automatically. Pass
`--partition` directly to `submit`. Praxic refuses it in `--extra` because
the choice matters even if nothing is submitted.
See `praxic show RESULT` for the host, assigned GPU
IDs and, when Slurm provides them, the actual partition and job ID.

For a comparison, make the model, slice profile, toolchain and repetition
inputs. Check the actual hardware against those inputs inside the benchmark.
A command with one rank on one node can run on a cluster without seeing
`SLURM_JOB_ID`. If you only check the device when that variable is set,
you can skip the check on a real GPU job.
A partition can contain different devices, and a device ID can change between
allocations. Name separate outputs for separate measurements. To test a
repeat without keeping both names, use
`praxic submit RESULT --fresh --partition QUEUE`. Each named operation runs
even if another command in the batch has identical inputs. Success replaces
the binding of the named result. Its inputs can still be reused.

## Storage

`.praxic` holds the graph in `study.db` and copies of all inputs and outputs in
`blobs`. `praxic drop NAME...` deletes the bytes of results and keeps their
place. They are computed again when something needs them or when you name them in
`praxic run`. `praxic clean` forgets earlier runs that no result comes from.
Finish collecting all batches before using `drop` or `clean`. A worker may
already have stored identical bytes for another result.
Praxic keeps no log of edits.

In Python, finish `with study.edit():` before calling `run`, `submit`,
`add`, `close_pool`, `collect`, `cancel`, `clean` or `drop`. These methods change files or jobs
that a database rollback cannot restore.

`praxic read NAME` prints a result. If the next command in a pipeline
closes its input early, Praxic finishes any changes to the study and
exits quietly with status 141 if it cannot finish writing its report.
With `pipefail`, this can make the pipeline fail even if `head` got
everything it needed. Check `praxic status` before repeating work.
`praxic path NAME` locates a checked copy. To sample a large result, use
`head -c 1600 "$(praxic path field)"`.

Use `save` to put results next to a report.

```bash
praxic save results summary.json plot=figure.png
praxic save results summary.json plot=figure.png --check   # do they still match?
```

**Relative folders start at the study directory.** If you open `trial` from
its parent, `study.save("raw", names)` writes to `trial/raw`. To use `raw`
in the Python process's working directory, import `Path` from `pathlib` and
pass `Path("raw").resolve()` when writing and checking. Both calls return
the directory Praxic used in `report["folder"]`.

**Checking writes nothing.** If the destination is empty, `--check` or
`check=True` reports every requested file as missing. To write and then
verify the same two files in Python, make two calls.

```python
import praxic

with praxic.open_study(".") as study:
    names = {"summary.json": "summary.json", "plot": "figure.png"}
    study.save("results", names)
    report = study.save("results", names, check=True)
    if report["missing"] or report["differ"] or report["not_current"]:
        raise RuntimeError(report)
```

The CLI exits 1 for missing or different files. The example also checks
`not_current` because saved files can still match an outdated result.

## Hand over and combine

Collect all jobs before handing a study to someone else. Copy the study
directory, including `.praxic` and the declared source files. At the destination
run `praxic verify && praxic check`. The first checks stored copies and
exits 1 for missing sources too (`missing_sources` in JSON). The `sources`
map in JSON lists all declared source paths, even when present. The second
checks whether the results match the current inputs. An edited source can
pass verification and leave a result out of date. Both checks work read-only.
Use `check TARGET` for one result and `trace TARGET` for its inputs.
`verify` checks stored copies across the whole study and takes no target.

Files outside the directory do not travel with it. Declare them with a relative
path, like `../shared/data.csv`, and move both together, or say where a file is
now with `praxic file NAME PATH`.

```bash
praxic import ../weather-study weather
```

This copies another study into yours with `weather/` before every name. You can
build on its results, and if you withdraw something in it, your conclusions lose
their support too. Later changes there arrive when you import again.

# Agent guide

Use the installed `praxic` command or `python3 -B -m praxic_evidence` from
a trusted source checkout. Point it at an experiment with `--root`. Run
the installed CLI from outside an untrusted project. Global flags precede
the command. Use the full returned ID whenever referring to a record.

## Review a handoff

Begin with `praxic --root copy review ID --snapshot PIN`. Read the
[review guide](core.md) for proof-specific gates, external files, fresh
verification, reproduction on a copy and the `praxic/1` JSON protocol.
Use `find` to locate a record. Retain the immutable ID for automation.

## Investigate a scientific conclusion with the lower-level commands

1. Use [the Python interface](science.md) to define experiments, results,
   assumptions and hypotheses. [A worked submission](engines.md#declare-a-file-graph)
   runs a local file graph with explicit recording and reuse criteria.
2. Read `science brief ID` for current assumptions and related notes.
   Use `science symbols ID` to identify the readings behind a formula and
   `science status ID` to check the role, deduction, live support and
   each proof's blocked premises. A supported conclusion may still depend
   on unchecked assumptions. A checked deduction survives the withdrawal
   of a premise even when it loses all current support.
3. Use `science trace ID --files` to see the underlying executions. Use
   `science impact ID` to follow a proposed correction forward, or
   `science impact SHA256 --digest` to find uses of a specific file.
   `science what-if ID1 ID2` previews the effect of losing both sources.
4. For a handoff, obtain the expected record inventory digest separately.
   Pass `--snapshot SHA256` to these queries. For a fresh kernel check,
   use `science replay ID --snapshot SHA256 --toolchain PATH --require-supported`.
   Ordinary lookups use saved reports. Check unrelated controls with
   `science replay --all --snapshot SHA256 --toolchain PATH`.
   See the [handoff walkthrough](handoff.md) and [replay limits](science.md#verify-a-handoff).

## Work with a Lean project

Use the [ordinary Lean workflow](lean-projects.md) for a file or a directory
of modules. Run imports and replay only with trusted code and libraries.

1. If starting with an observation, use `science export-lean DIR --bind reading=ID`.
   In Lean, import `Praxic` and use `Praxic.reading_eq` to rewrite the value.
2. Run `science import-lean DIR --toolchain PATH`. Add `--target Name=ID`
   to check an independently written theorem against an existing proposition.
3. Inspect `science brief ID`, `science lean-source PROOF_ID` and
   `science catalog --role Assumption --status unresolved`. Add `--math`
   to the catalog to find individual definitions and library declarations.
4. Record the scientific judgement with
   `science support ID --evidence RESULT_ID --reason TEXT` or explicitly take
   the assumption on trust with `science accept ID --reason TEXT`. Check the
   affected statements again. An incomplete proof still requires a proof.

## Run a saved experiment

Find the plan ID in `science catalog`. Check `science history PLAN_ID` for
previous attempts. To change the [local job limit](engines.md#set-a-job-limit),
use `science configure PLAN_ID --jobs 4`. Its JSON result contains the
derived plan's `id` and saved `jobs`. Run trusted code with
`science run PLAN_ID --run-id NAME`, using the derived ID and a new name
when the plan changes. For an interrupted attempt, let active workers
finish and repeat the original command. Check `placement.peak_jobs` in
version 2 local reports for actual stage overlap. Cached and recovered
results keep the original producer and supply no fresh timing.

## Work with the calibration records

The commands below also cover the original calibration and comparison
checkers. Their narrower claims use `use`, `trace` and `impact` without
the `science` prefix.

## First observation

```bash
project=$(mktemp -d)
record() { praxic --root "$project" --study trial --json "$@"; }
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
record init
out=$(record run --timeout 5 -- "$(command -v python3)" -c 'print("[102,100]")' | field stdout)
measure() { record measure --artifact "$out" --case A --date 2026-03-01 --unit mm "$@" | field id; }
x=$(measure --subject sensor --pointer /0)
r=$(measure --subject reference --pointer /1)
a=$(record assume --subject reference --unit mm --bound 1 --reason 'First certificate' | field id)
c=$(record claim "$x" --limit 3 | field id)
record justify "$c" --reference "$r" --assumption "$a"
before=$(record save "$c" | field id)
change=$(record audit --subject reference --unit mm --case A --bound 2 --reason 'Batch A correction' | field id)
record use "$c"
record impact "$change" --since "$before"
record use "$c" --at "$before"
```

The live claim is now `open`. The earlier snapshot reports `supported`.
The original verdict and its inventory are accessible using `show "$before"`.

## Command reference

Use `brief CLAIM [--at VERDICT]` for a short text summary. `read ARTIFACT` emits
the raw bytes. Other commands emit JSON by default. `--json` selects compact
JSON and encodes artifact bytes as Base64.
Successful inspection exits 0 even for a negative or unresolved result.
Read `status` and `issues`. An unsuccessful `run`, `trial` or `flow run` exits 1 with
the execution result on stdout. Invalid requests exit 2 with a JSON
diagnostic on stderr. Use `COMMAND --help` for the argument list.

| Goal | Command |
| --- | --- |
| Create a project | `init` |
| Record a process | `run [--cwd DIR] [--code FILE] [--input FILE] [--conditions JSON] [--timeout SECONDS] [--token KEY] [--retry-of EXECUTION] -- /path/to/program ARG ...` |
| Add external evidence | `import FILE` |
| Record a finding or failed idea | `note TEXT [--about ID ...]` |
| Extract or declare an integer | `measure --subject NAME --case CASE --date YYYY-MM-DD --unit UNIT [--artifact ID] [--pointer POINTER] [--value INT]` |
| Bound a reference | `assume --subject NAME --unit UNIT --bound INT --reason TEXT` |
| Correct a bound or raise a challenge | `audit --subject NAME --unit UNIT [--bound INT] [--uncertain] --reason TEXT` |
| State a claim | `claim MEASUREMENT --limit INT`, `equals MEASUREMENT INT`, `all CLAIM ...` |
| Supply another sufficient argument | `justify CLAIM --reference MEASUREMENT --assumption ID` |
| Dispute a particular record | `object ID --reason TEXT` |
| Record a trusted resolution | `dispose OBJECTION --reason TEXT` |
| Explicitly save an evaluation | `save CLAIM [--at VERDICT]` |
| Inspect the catalog | `list [--kind KIND] [--in-study NAME]`, `show ID` |
| Retrieve verified bytes | `read ARTIFACT`, `read ARTIFACT --diagnostic` for failed or partial process logs, `read --blob DIGEST` for stored bytes alone |
| Preview, run or resume a workflow | `flow plan PLAN [--run-id NAME]`, `flow run PLAN --run-id NAME`, `flow status NAME` |
| Recheck using the current checker | `use CLAIM [--at VERDICT]` |
| Follow dependencies | `trace ID [--files] [--at VERDICT]`, `impact ID [--at VERDICT] [--since VERDICT]`, `impact --digest DIGEST` |

Repeat `--code`, `--input` or `--about` once per item. File paths for
`run` resolve relative to the child's working directory. Supply the actual
interpreter explicitly, including for scripts with a shebang. Other commands
resolve paths from the CLI working directory. Only use `run` with trusted
programs. A submitted command can modify the filesystem.

A JSON pointer selects an integer from the artifact. Use the empty string
for a single integer, `/0` for the first array item and `/A` for object key A.
Escape a tilde as `~0` and slash as `~1`. A supplied value must agree.
Without a pointer the value is declared and cannot pass extraction checks.

Assumptions and audits accept optional `--case`, `--since` and `--until`
(inclusive ISO dates). Use stable project-wide subject identities across
studies. Omitting the case or dates extends coverage to all cases or times.
An audit of the estimate calls its use in an accuracy argument into question.
An exact equality describes the bytes observed, irrespective of calibration.

## Continue an experiment

Start with `list --kind workflow_run` to find the study and run ID. Pass
`--study NAME` before `flow status RUN_ID`. A [local workflow](workflows.md)
can use earlier files or measurements and record why it chose the next step.
Use the same run ID to resume. Use a new ID for a separate experiment.
Inspect `cached` and `drift` before relying on reused outputs.

Use `list --kind verdict` to find historical checks. `show VERDICT` returns the
saved assessment. `brief CLAIM --at VERDICT` rechecks that inventory against
the files available now. A missing blob can change the answer even if the
inventory digest is unchanged.

## Find the studies behind a file version

1. Run `trace CLAIM --files` and select the entry by role and path.
   The `record` field identifies the request, target or artifact declaring it.
2. Use `read --blob DIGEST` to retrieve archived code or data. This checks
   the bytes against the digest only. Use `read ARTIFACT` to check origin
   and execution success as well. Executables are recorded by digest only.
3. Use `impact --digest DIGEST` to find all references to those bytes, even
   under other names or in other studies. Add `--at VERDICT` to restrict the
   search to a historical inventory. A reference can be a planned invocation
   or a cache request. Check the execution ID to see what actually ran.

`missing` lists absent record IDs. `missing_blobs` lists absent stored files
on the paths inspected, including premises of affected claims. A file marked
`present` still needs its hash checked. `use` checks the evidence required
by the predicate. A missing script might prevent replay while leaving an
exact observation of the original output supported.

## Compare repeated trials

See [process comparisons](comparisons.md) for `target`, `approve`, `trial`,
`reuse`, `exclude`, `inventory` and `compare`. Trials execute trusted plans.
The `fresh` scope has stricter requirements than `recorded`.

## Verify a formal target

[Seal a set of arguments](formal.md) with `lean-target`, inspect its
`lean-inputs` and explicitly run `verify-lean` in isolation. Only the last
command launches Lean. A rejected proof is recorded and exits 1. Pass
the target ID to `use` to see the proof and its current applicability.

## Reading an answer

- `supported` means at least one sufficient argument or the direct predicate
  passed under its stated premises. Check the surviving IDs and assumptions.
- `open` means the current arguments fall short. Seek a tighter bound or
  an independent reference. The claim might still be true.
- `unknown` means evidence is unavailable, corrupt, unverified or challenged.
  Inspect the relevant record IDs. Restore the original bytes or supply a
  separate justification. Never replace existing evidence in place.
- `refuted` means a direct test such as exact equality or a fully observed timing threshold is false.

An unreadable metadata file could be an unlinked audit. It blocks a positive
verdict. A corrupt data blob affects only arguments that read that blob.
A missing file without an independent inventory may be undetectable. Follow
`trace` and `impact` edges from the supplied root to the next record. See
[limitations](architecture.md) before relying on a result outside its scope.

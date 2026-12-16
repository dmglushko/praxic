# Compare process times

Run the [solver demo](../examples/solver/demo.py) from a trusted checkout.
The baseline sleeps to simulate setup cost. Actual timings vary by host.

```bash
project=$(mktemp -d)/solver
python3 -B examples/solver/demo.py "$project"
for name in clean cached recorded broken content
do
  claim=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$project/ids.json" "$name")
  python3 -B -m praxic_evidence --root "$project" brief "$claim"
done
```

`clean` runs ten repetitions per method. `cached` and `recorded` assess
the same two old timings under different scopes. `broken` omits the hard
case. `content` separately checks that the candidate reported 70 paths.
A correct saved answer can still have a stale timing.

## Pin a plan

For a separate study, put this `plan.json` beside a copy of
[solver.py](../examples/solver/solver.py). Adjust the interpreter path as needed.

```json
{
  "cases": {
    "easy": {
      "baseline": {"argv": ["/usr/bin/python3", "-B", "-S", "solver.py", "easy", "baseline"], "code": ["solver.py"]},
      "candidate": {"argv": ["/usr/bin/python3", "-B", "-S", "solver.py", "easy", "candidate"], "code": ["solver.py"]}
    }
  },
  "factor": 2,
  "repetitions": 1,
  "timeout": 60,
  "conditions": {"host": "local"}
}
```

Commands run in the plan directory. Declare files in each command's
`code` and `inputs` arrays. A trial checks the pinned executable and declared
files before launch. Conditions describe the run and are self-reported.
Both `run` and `trial` execute trusted programs without a sandbox.

## Collect receipts

Prefix each command with `praxic --root DIR --study solver --json`.
Use full returned IDs for the uppercase placeholders. Praxic does no
automatic scheduling. The driver submits each case and method once per
repetition, numbered from 1.

```text
init
target plan.json
approve TARGET --reason "Review complete"
trial TARGET --approval APPROVAL --case easy --method baseline --rep 1 --token b1
trial TARGET --approval APPROVAL --case easy --method candidate --rep 1 --token c1
inventory TARGET receipts.json --source "Driver log"
compare TARGET --approval APPROVAL --inventory INVENTORY --scope fresh
use CLAIM
```

Keep a separate driver log of every `attempt` ID, including failures and
retries, and every `reuse` record's `id`. Supply it as `receipts.json` with
the shape `{"target":"TARGET","attempts":["ATTEMPT1","ATTEMPT2"],"reuses":[]}`.
An identical token and request return the original IDs. Log each ID once.
A failed trial exits 1 and still returns its receipt.

- To retry, repeat the same slot and approval with a new token and
  `--retry-of FAILED_EXECUTION`. After success, record
  `exclude FAILED_EXECUTION --replacement SUCCESSFUL_EXECUTION --reason TEXT`.
  Only a failed execution with a direct successful retry can be excluded.
- To use an old timing, substitute
  `reuse TARGET --approval APPROVAL --case easy --method candidate --rep 1 --artifact STDOUT --reason TEXT`
  for a trial. The captured stdout must come from the same case, method
  and pinned invocation. Reuse preserves the producer's elapsed time.
- For a revision, use `target revised.json --supersedes TARGET`. Previous
  attempts remain visible and do not automatically fill new slots.

## Read the assessment

Each slot needs exactly one successful timing from a distinct execution.
Missing slots, duplicate timings or unresolved attempts give `unknown`.
Praxic sums integer nanoseconds across all cases and repetitions for each
method, including process startup and output capture overhead. The test is

$$
\sum t_{\mathrm{baseline}} \ge \mathrm{factor}\,\sum t_{\mathrm{candidate}}.
$$

With all scope checks satisfied, equality passes (`supported`) and a
smaller baseline total fails (`refuted`). Check `status` even when
`threshold_met` is true.

- **Recorded** (`--scope recorded`) assesses visible evidence. It allows
  reuse and documented timeout exclusions. Approval and inventory are
  optional. A supplied inventory mismatch makes either scope `unknown`.
- **Fresh** (default) additionally requires matching receipt sets, local
  approval before all requests, no reuse and no excluded timeout.
  An excluded timeout leaves this scope `unknown` even after a successful retry.

Coverage and ordering are separate. A match checks the supplied log
against visible attempts and reuses. Praxic cannot authenticate the log
or detect omissions shared by both sources. Approval snapshots the local
store. If it already contains a request, reuse, or the original request
or execution behind a reused timing, ordering is `post_hoc`. Otherwise
reuse leaves ordering `unknown`. Only direct trials all linked to the
prior approval establish `prespecified_local`. Without approval the result
is `unapproved`.

Claim IDs stay stable as new evidence changes live assessments. Use
`save CLAIM` and `use CLAIM --at VERDICT` to revisit a saved snapshot.

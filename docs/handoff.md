# Review a conclusion and test a change

Start with the **statement ID** and a separately trusted **inventory digest**.
The statement identifies the proposition. The inventory fixes which records,
including withdrawals and competing proofs, the reviewer should see.

When the copy comes from someone else, use
`praxic --root copy verify ID --snapshot PIN` first. Use
`praxic --root copy rebuild work --snapshot PIN` to create a new local
project for indexed reads. The walkthrough below creates its own trusted
copy. See the [agent guide](agents.md#review-a-handoff) for details.

## A complete local example

From a trusted checkout on Linux, set `PRAXIC_LEAN_TOOLCHAIN` to the
[Lean 4.37.0 release directory](lean-projects.md#lean-release-and-sandbox). This example runs
three small commands, checks a conditional deduction, then exports the project
and tests a withdrawal on the copy.

```bash
work=$(mktemp -d)
python3 -B examples/science/workflow.py "$work/original" \
    --toolchain "$PRAXIC_LEAN_TOOLCHAIN" > "$work/report.json"
report_field() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' \
        "$work/report.json" "$1"
}
statement=$(report_field statement)
premise=$(report_field assumption)
pin=$(report_field snapshot)
python3 -B -m praxic_evidence --root "$work/original" science export \
    "$statement" "$work/copy" --snapshot "$pin"

inspect_copy() { python3 -B -m praxic_evidence --root "$work/copy" science "$@"; }
inspect_copy brief "$statement" --snapshot "$pin"
inspect_copy symbols "$statement" --snapshot "$pin"
inspect_copy replay "$statement" --snapshot "$pin" \
    --toolchain "$PRAXIC_LEAN_TOOLCHAIN" --require-supported
inspect_copy what-if "$premise" --snapshot "$pin"
inspect_copy withdraw "$premise" --reason 'Review the numerical interpretation' --snapshot "$pin"
inspect_copy brief "$statement"
```

The first brief identifies the calculation, the checked argument and the
unchecked interpretation of the computed integer. The preview predicts the
loss of support without changing any record. The final brief shows a
**Conclusion** whose current status is **unsupported**. The deduction remains
in history. The original project still has the original inventory.

## Which question are you asking?

Use `praxic --root PROJECT --json science ...` for machine-readable output.
Omit `--json` for a readable `brief`. Commands below accept full record IDs.

| Question | Command after `science` |
| --- | --- |
| What did the author conclude, and on which assumptions? | `brief ID` |
| What formal expression did Lean check? | `lean-source PROOF_ID` for the module, `symbols ID` for a numbered legend |
| Which proposals still have no accepted proof? | `catalog --role Hypothesis` |
| Where did this number come from? | `catalog --role Result --metric NAME` then `trace ID --files` |
| Which claims use a file version? | `impact SHA256 --digest` |
| Would support survive losing two premises or one program? | `what-if ID1 ID2` or `what-if --digest SHA256` |
| Can I read the actual paper or data file? | `file FILE_RESULT_ID --output NEW_PATH` |
| Can I check every recorded proof, including unrelated statements? | `replay --all --snapshot PIN --toolchain PATH` |
| Which attempts ran this plan? | `history PLAN_ID` |
| How can I change the policy without running the plan? | `configure PLAN_ID --policy PROFILE.json` |

Use `--in-study`, `--status`, `--case-id`, `--experiment` and `--text` to narrow
the catalog. Case-insensitive `--text` searches descriptions. A `readout` is
a recorded integer. A `quantity` denotes the intended value. A premise
linking the two is an explicit scientific commitment. Notes can link to
related analyses and objections without becoming proof premises.

`brief`, `status` and `what-if` use recorded receipts. The preview removes the
selected evidence together, follows its dependencies and recomputes which
proofs still work. It distinguishes conclusions lost from those that retain
another proof. To check a claimed proof, run `replay` with a trusted Lean
toolchain. A rejected proof term is kept as a diagnostic attempt and has no
proof to replay. Use `--require-supported` with one statement to
require a live argument. The project-wide audit includes unrelated statements
that a single statement trace can omit.

## Share or continue a project

Export an idle project to a new directory. Export includes **all records
and blobs**, including unconnected work, source files, command arguments,
citations and rejected submissions. Review what the project contains before
sharing it. Launch directories and caches are omitted. Send the trusted
inventory digest separately. A digest supplied only by the copy cannot
establish that no withdrawal was removed.

For a real example, run the [five-mesh study](../examples/engines/README.md) with
`PRAXIC_WITNESS=1`. It supports one conclusion with two independent arguments.
Remove either assumption with `what-if` and the other argument survives.
Remove both together and the downstream conclusion loses support.

To continue research, work on a copy. Inspect the saved code and inputs
before execution. `configure PLAN_ID --cpus 2 3` writes a local
plan using the requested default mask. Choose CPUs available on your host
and check any per-stage masks in the policy. `run NEW_PLAN_ID --run-id NEW_NAME`
then executes the plan. Names in the archived history remain reserved.
See [saved experiments](experiments.md), [policy profiles](policies.md) and an
[extension with new measurements](../examples/science/extend.py).

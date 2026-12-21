# From a hypothesis to a checked conclusion

For new Python code use the [project client](core.md) and its
[complete example](../examples/science/core.py). The `Science` class
below exposes the underlying record operations. Both APIs now require
`accept` or `support` with nonempty evidence for new assumptions.
An identical record can already have an acceptance.

A statement has one immutable ID. `Science.status(id)` calls it a **Hypothesis**
until Lean accepts a proof of its formal proposition. It is then a
**Conclusion** conditional on the premises of that proof. The human description
is a label. Read the proposition and the premise list to see what Lean checked.

An **Assumption** is always unchecked. An **Experiment** preserves a
[runnable plan](experiments.md) or a report with its provenance.
A **Result** names a file or selects an exact
integer measurement. A **Note** annotates any of these objects and cannot
serve as a premise.

Exact decimal measurements support 1,024 coefficient digits, an absolute
decimal exponent up to 2,048 and a positive integer scale up to $10^{1024}$.
Praxic refuses values outside that range before expanding the ratio.
The short Lean proof interface accepts up to 128 direct premises, a
16,384-character proposition with at most 128 nested parentheses and a
generated UTF-8 module of at most 1 MiB including the wrapper. See
[the limit review](decisions.md#d45-separate-evidence-validity-from-execution-resources)
for the reasons and the separate sandbox limits.

For an [ordinary Lean project](lean-projects.md), export these same objects
as Lean modules or import a project directly. Each new axiom starts as
an unresolved Assumption. A Justification records the decision to accept
it on trust or on the strength of evidence, such as a Result or Reference.
The examples below use `prove`, which writes a one-theorem Lean project for
a single proof term and imports it the same way.

Use the [local walkthrough](handoff.md) to review a finding, check Lean
again and preview the effect of a withdrawal before recording it.

## See a conclusion change with the evidence

The [Poisson study](../examples/engines/README.md) started with a hypothesis about five
P2 fields. Every manager agreed on the solver readings. A second
analysis then found that three reported error ceilings were too small.
The [correction](../examples/science/correct_slab.py) withdraws the assumption that rounded
quadrature readings bound integrated error. It links new measurements to
the original artifacts and restores the same statement with a different
proof. The [external evidence example](../examples/science/external_bounds.py) supplies
another argument for that statement. Either can be withdrawn independently.

An intermediate conclusion is a statement that another proof can use.
The proof itself records **why** that statement follows. Keeping the two
separate lets the original downstream proof survive the loss of one
argument. The dependent application becomes unsupported if the last live
argument disappears. See [the review commands](../examples/engines/README.md#inspect-the-saved-result)
to trace individual files and check the recorded history.

## Start with a computed result

[The midpoint example](../examples/science/workflow.py) submits two independent
sums and a reduction to the local scheduler. From a
trusted checkout on Linux, supply the [Lean release root](lean-projects.md#lean-release-and-sandbox).

```sh
export PRAXIC_LEAN_TOOLCHAIN=/path/to/lean-4.37.0-linux
work=$(mktemp -d)
python3 -B examples/science/workflow.py "$work/project" \
  --toolchain "$PRAXIC_LEAN_TOOLCHAIN" > "$work/report.json"
cat "$work/report.json"
```

With 50 subintervals the midpoint estimate for the integral of $x^2$ on
$[0,1]$ is $q/500000$. The program reports $q=166650$. The assumption
identifies the intended numerator with the program reading. Given this
premise Lean checks $|3q-500000|<150$, the scaled version of an absolute
error below $0.0001$ against $1/3$. The scaled discrepancy is 50. Inspect
the links from statement through measurement table to the workers with
`science trace`.

To [extend an earlier conclusion](../examples/science/extend.py), link some existing files to
a saved plan, run a new analysis, and [compare the attempts](comparison-table.md).
The example uses a policy decision and new observations in a second Lean proof.

## Try five synthetic Poisson cases

Use Linux, Python 3.11+ and the [pinned Lean sandbox](lean-projects.md#lean-release-and-sandbox).
No third-party Python packages or workflow engine are required.

```sh
export PRAXIC_LEAN_TOOLCHAIN=/path/to/lean-4.37.0-linux
work=$(mktemp -d)
python3 -B examples/science/demo.py "$work/project" examples/science/manifest.json \
  --toolchain "$PRAXIC_LEAN_TOOLCHAIN" > "$work/report.json"
python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["stages"])' "$work/report.json"
key=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["downstream"])' "$work/report.json")
python3 -B -m praxic_evidence --root "$work/project" science trace "$key"
```

The example checks four proof submissions.

1. Assume the five recorded ceilings equal the intended error ceilings, case
   by case. Lean checks that each intended ceiling is strictly below 1,000,000
   parts per billion (0.1%).
2. Use that conclusion and five additional degree readings to prove the
   threshold holds and all recorded polynomial degrees are two.
3. At a strict limit of 931,024 ppb, Lean rejects the proof. The largest
   example reading equals the limit. The negative control stays a hypothesis.
4. In a what-if review, withdraw the equality assumption and replace it with
   an upper bound. Both conclusions lose support. Check a second proof of
   the first statement using the weaker assumption. Both regain support,
   with the same statement IDs and the original downstream proof.

The demonstration assumes the interpretation of reported measurements. Lean
does not check the solver, reference, provenance, coverage of the intended
population or the correspondence between decimal strings and physical values.
For the measured study, use the corrected inventory. The initial workflow
demonstrates the consequences of accepting an assumption that later failed.

## Connect a workflow

Pass your own path to the script or call the helper from Python.

```python
import os
from praxic_evidence.poisson import poisson_trial

report = poisson_trial(
    "study", "manifest.json", toolchain=os.environ["PRAXIC_LEAN_TOOLCHAIN"],
    limit_ppb=1_000_000,
)
print(report["stages"], report["statement"], report["downstream"])
```

Use [the manifest](../examples/science/manifest.json) as a template. Supply
one strict UTF-8 JSON object with a nonempty `provenance` object and a
`metrics` array. Use unique, nonempty string `case_id` values. Include
worker records, run IDs and file digests in provenance as appropriate.
Keep fractional quantities as strings. Duplicate keys, JSON floats and
nonfinite numbers are rejected throughout the document.

The helper selects all five rows and requires integer `degree` equal to 2,
a nonnegative decimal string `l2_rel` and an integer `l2_rel_ceil_ppb`.
Compute the latter with `praxic_evidence.poisson.ceil_ppb(l2_rel)`. It
uses exact rational arithmetic to round up the reported decimal times
$10^9$ and repeats the check at import. A precomputed pass flag is ignored.
A strict test on the ceiling is conservative at the rounding boundary.
The helper expects a passing main threshold and raises on an unexpected
proof outcome. The project keeps rejected submissions for inspection.

## Use the general API

The general API accepts any positive number of rows and any exact integer
metric. This example selects one row of the synthetic manifest. For a captured
workflow artifact use `g.from_artifact(artifact_id, text=..., scope=...)`
in place of `g.experiment(...)`.

```python
import os
from praxic_evidence.science import Science, quantity, readout

g = Science("study", study="accuracy")
scope = {"campaign": "mesh study", "unit": "ppb"}
exp = g.experiment("examples/science/manifest.json", text="P2 cases", scope=scope)
r = g.result(exp, "mesh-01", "l2_rel_ceil_ppb")
a = g.assume("This reading bounds the intended ceiling",
             f"{quantity(r)} ≤ {readout(r)}", scope=scope)
g.accept(a, reasoning="Use the reported ceiling as a bound for this example")
h = g.hypothesis("Case one clears the threshold",
                 f"{quantity(r)} < 1000000", scope=scope)
term = "Int.lt_of_le_of_lt h0 (by rw [h1]; decide)"
print(g.status(h)["role"], g.proof_source(h, term, using=[a, r])["source"])
proof = g.prove(h, term, using=[a, r], toolchain=os.environ["PRAXIC_LEAN_TOOLCHAIN"])
print(proof["status"], g.status(h)["role"], g.trace(h))
```

For a paper or dataset, pass all three citation fields to `assume`.
For example, `source="reference.pdf", locator="Table 2, row 4",
explanation="The reported bound covers this mesh"`. The artifact and its
SHA-256 are retained. The source and interpretation are unchecked.

- `g.prove(h, proof, using=[...], toolchain=...)` checks one Lean term.
  The ordered premises become `h0`, `h1`, etc. Use a single Lean term,
  including a `by` tactic block if useful. An integer result contributes
  `readout(result_id) = stored_integer`. A supported conclusion contributes
  its exact proposition, and its own proof paths remain visible in the graph.
  The result names the Lean proof, its project and the justification. A term
  Lean rejects returns `status: rejected` with the diagnostic attempt and
  Lean's messages. A build that runs out of time returns `status:
  inconclusive`, which says nothing about the term. `g.proof_source(...)` shows the module without running Lean.
- `g.note(text, about=[h, r])` records context. `g.retract(a, reason=...)`
  withdraws a version. With `replacement=new_id` it marks that version
  superseded. No checked implication silently changes its premises.
  An updated manifest must be imported explicitly. The stored bytes remain
  authoritative when a file at its old external path changes.
- `g.status(h)` separates `deduction` from current `status`. Each proof
  needs every one of its premises. One live proof suffices. Cyclic paths
  alone give no support. `g.trace(h)` follows dependencies and `g.impact(a)`
  follows consumers. The CLI exposes the same `science status`, `trace`
  and `impact` queries. Inspection launches no commands.
  `science prove STATEMENT --using ID --proof FILE --toolchain PATH` checks
  a new term and records the outcome. Use `science replay` for a read-only audit.

## Keep a file as a result

Use `file_result` for a field, report or dataset in any format. Select
one external file, one existing artifact ID or one named manager output.
For a [native pool](pools.md), pass the published `manager_run` ID as
`run` and select a successful task by `node` and filename by `output`.
The checked result retains the actual producer even if a different task
requested the same computation.

For example, in a writable copy of the screened-slab project with `g`
as its Science object, select an original Poisson run and the scope of
the statements that will use it.

```python
field = g.file_result(
    text="P2 solution on the first mesh", scope=scope,
    run=run_id, node="p2_build_solution", output="out.h5",
)
print(g[field]["sha256"], len(g.read_file(field)))
g.note("Inspect dataset /u before interpreting these coefficients.", about=[field])
data = g.file_result(text="Published measurements", scope=scope, source="data.csv")
```

For an existing artifact, use `artifact=artifact_id` in place of the run,
node and output. The run form rechecks the full manager selection and also
links the specific request, including a warm request, to the original bytes.
`read_file` can read an old version after withdrawal for historical review.

The file alone has no automatic Lean meaning. Pass `source_result=data`,
`locator` and `explanation` to `g.assume` to state your interpretation.
Retracting that Result blocks the cited premise even if a replacement
file is available. For numerical deductions, use a workflow to compute
an explicit integer metric, with a stated unit and rounding rule, and
select it using `g.result`. Keep the original file for reanalysis.

## Read a decimal from an existing result

Select a value in a JSON file using a JSON Pointer. A numeric token or
a decimal string works. For the Poisson assessment, the following records
the ceiling of the reported relative error in parts per billion.

```python
report = g.file_result(
    text="P2 assessment", scope=scope, run=run_id, node="p2_assess", output="metrics.json",
)
error = g.measure(
    report, pointer="/l2_rel", metric="Reported relative error", unit="ppb",
    scale=10**9, rounding="ceil",
)
print(g[error]["value"])  # 165623 on the 352-node slab
```

The extractor scales the exact decimal fraction before rounding.
`rounding="exact"` is the default and refuses a noninteger. Choose
`"floor"` or `"ceil"` explicitly for directed rounding. Specify `case=`
to label the case, or keep the source Result ID. The original bytes, pointer,
scale, unit and rounding rule are retained. The value is recomputed whenever
support is checked. A number in a paper may need a transcription step and an
explicit assumption about its interpretation.

Lean can use the integer reading. A ceiling on a reported decimal does
not account for error in the original numerical calculation. See the
[five-mesh correction](../examples/science/correct_slab.py) for a case where this mattered.

## Replace a cited premise

[The paper example](../examples/science/paper.py) takes an integer
specialization of [Ivanisvili and Mooney, equation (1), page 1](https://arxiv.org/pdf/1902.02329v1#page=1).
It uses $p=1$, a one-point space of unit mass, and integer-valued constants.
Supply the original version 1 PDF. The script checks its SHA-256, records
the paper as a file Result and links it to an unchecked assumption with
a locator and explanation.

```sh
work=$(mktemp -d)
python3 -B examples/science/paper.py "$work/project" /path/to/1902.02329v1.pdf \
  --toolchain "$PRAXIC_LEAN_TOOLCHAIN"
```

The first proof uses that assumption. A downstream statement applies it to
two components of magnitude at most 10 and 50. A second proof uses
`Int.natAbs_add_le` with no premises. Withdrawing the citation disables
only the first proof. The bound of 60 still has support, and the original
source remains visible in the history. The citation withdrawal is a test of
the record system and makes no claim about the paper's validity.

## Verify a handoff

Keep the statement ID and inventory digest in a separate trusted record when
you share a project. A statement ID fixes the proposition. The inventory
digest also fixes which proofs, results and withdrawals were present. Without a
known digest, an omitted withdrawal could make an old path appear current.
Copy the records and blobs in `.praxic` together. The original source checkout,
working files and workflow managers are unnecessary for replay.

For the synthetic example above, the demonstrator saved the digest at the
end of the exercise. In an independent review use the digest you received
separately. Never compute the expected value from the copy being reviewed.

```sh
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["trace"]["snapshot"])' "$work/report.json")
python3 -B examples/science/handoff.py "$work/project" "$key" "$work/copy" --snapshot "$pin"
python3 -B -m praxic_evidence --root "$work/copy" --json \
  science replay "$key" --snapshot "$pin" --require-supported \
  --toolchain "$PRAXIC_LEAN_TOOLCHAIN"
```

[The handoff script](../examples/science/handoff.py) copies the complete
record inventory and blobs, including alternative and failed proofs. Run
it on an idle study. The export can include unrelated work and private
files in that store. It excludes execution directories and raw scheduler
logs. Keep the separately supplied statement ID and snapshot. The snapshot
covers scientific records, excluding saved verdicts. Individual records
identify their blobs by digest.

`Science.replay(key, toolchain=path, snapshot=pin)` first checks the
record bytes and derives fresh indexes in a temporary database. It rebuilds
each captured Lean project offline, compares its declaration graph with the saved one, and
recomputes current support using only confirmed proofs. It rereads
results from the stored evidence. It never schedules a numerical run. A
statement selects all its proofs and their dependencies. A proof ID selects
just that proof at the root and still checks upstream alternatives. The
negative control is a separate statement. A rejected term is kept only as a
diagnostic attempt, so it has no proof to replay.

Read `ok` and `live.supported` together. A historical proof can
still check while a withdrawn assumption blocks its use. A disagreement, an
unavailable source or a timeout cannot supply a newly confirmed proof.
`--require-supported` makes either a failed audit or missing current support
give a nonzero exit. Use `--max-proofs` and `--timeout` to limit the number
of proofs and the seconds per project build. Proofs from the same project
share one build within an invocation. See
[project replay](lean-projects.md#what-replay-checks) for the trust boundary.

## Formal language and trust

The following syntax restrictions apply to statements written for
`Science.prove`. Ordinary Lean projects use Lean's own parser.

The same API checks pure mathematics. For example, use the proposition
`∀ (m n : Nat), m + n = n + m`, `using=[]` and the proof
`by intro m n; exact Nat.add_comm m n`. The proposition vocabulary covers
`Int`, `Nat`, `Prop`, single-letter variables with optional digits,
quantification, arithmetic, comparisons, divisibility, conjunction,
disjunction, negation, implication and equivalence. There are also
`min`, `max`, `Nat.succ`, `Nat.gcd`, `Nat.lcm`, `Int.ofNat`, `Int.toNat` and
`Int.natAbs`. Use `fact(name)` for a named atomic proposition, `readout(id)`
for a stored result and `quantity(id)` for a separate, interpreted integer.
Scopes must match exactly. A scope is a nonempty string or JSON object.

Praxic tokenizes propositions before reading the proof. Result IDs become
distinct natural-number indices. The generated module is named after a digest
of the statement, the ordered premise IDs and the term. Its one theorem has
the exported statement as its type, so Lean itself checks that the term
proves this statement from these premises. Terms cannot use placeholders,
axioms, imports or additional commands. Omit comments, quotes and apostrophes.
An axiom a tactic introduces, such as the one `native_decide` adds, becomes
an unchecked premise of the proof, as in any imported project.

Routine status and trace queries use saved reports, marked
`recorded_receipts`. They check the stored sources, reports, references and
evidence bytes. A well-formed record alone cannot prove that Lean ran.
Independent replay requires a trusted local toolchain. Even a fresh proof
cannot establish that the submitted equation faithfully represents a paper,
that the measurement is accurate, or that a supplied history is complete
without a trusted inventory. Experiment and citation files can contain
private data.

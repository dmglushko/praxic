# From ordinary Lean to experimental evidence

Start with a Lean file or with a Praxic observation. Both routes give you
the same scientific records. A theorem can check in Lean while a measurement
or an assumption it uses is disputed. Read the deduction and the current
support together.

For the project client, target-only repair, grouped readings, per-reading
proof dependencies and import diagnostics, see [Lean exchange](exchange.md).

Use Python 3.11+ on Linux and the [Lean 4.37.0 release and sandbox](#lean-release-and-sandbox).
Use trusted code and dependencies for drafts, imports and replay. Lean can
run code while compiling a module. No change to Lean, server or custom
syntax is needed.

## Lean release and sandbox

Use a trusted, unpacked official Lean 4.37.0 Linux x86_64 release. Pass the
root directory with `bin`, `lib` and `include`, including the bundled `leanc`
compiler. Run as a non-root user with working unprivileged user namespaces,
`/usr/bin/bwrap` supporting `--ro-bind-data` and `--perms`, `/usr/bin/prlimit`,
Git, `which`, `env`, `/usr/bin/cat` and `/bin/sh`. Praxic checks the release version string.
Trust the toolchain's provenance separately from its version string.

Praxic builds its [inspector](../praxic_evidence/Inspect.lean) in a separate
offline sandbox with no project inputs. A Python process keeps the compiled
program in memory for the last release path and inspector source it used.
Each new CLI process pays this setup cost again. The project sandbox mounts
the program and sources read-only, sets `LEAN_SYSROOT=/lean` and has no
network access. Import and replay reuse no project build products.
[Draft sessions](exchange.md#adapt-a-proof-after-each-diagnostic) can keep
compiled base modules in memory for feedback only.

Each sandboxed process, including the inspector build, has a 16 GiB Linux
virtual address space limit (`RLIMIT_AS`). A lower inherited soft limit
wins. Lean maps substantial library and thread space even for small proofs.
Reaching this limit can prevent the compiler from starting threads or
completing a check. It applies to each process independently. Use a host
cgroup to cap resident memory across an entire job. The separate 64 MiB
per-file limit and 512 MiB temporary filesystem bound scratch writes.

## Prove one statement with a term

For a single statement over recorded results and premises, you need not
write the project yourself:

```sh
praxic_demo science prove "$statement" --using "$assumption" --using "$reading" \
    --proof term.lean --toolchain /path/to/lean-4.37.0-linux
```

Praxic exports the statement as `goal` and each premise in order as `p0`,
`p1` and so on. It then writes one module whose theorem applies your term to
the premises, which the term sees as `h0`, `h1` and so on, and imports that
module as an ordinary project. The result is the same Lean project, proof and
justification records as any other import, so dependency inspection, replay
and handoffs treat both routes alike. `science proof-source` prints the module
without running Lean. A term Lean rejects returns `status: rejected`, and a
build that runs out of time returns `status: inconclusive`. Either way Praxic
keeps a diagnostic attempt that supplies no support, and the command exits
with 1. Before recording an export, `prove` checks the release and prepares
the inspector. A missing compiler or incomplete release leaves no proof
attempt or export.
The Python client reports a rejection with exit 3 and the other outcomes with
exit 4, with the attempt ID in the error cause.

## Run a complete example

From the checkout, set the path to the release root containing `bin` and `lib`.

```bash
export PRAXIC_LEAN_TOOLCHAIN=/path/to/lean-4.37.0-linux
work=$(mktemp -d)
python3 -B examples/science/lean_project.py "$work/study" \
  --toolchain "$PRAXIC_LEAN_TOOLCHAIN" > "$work/ids.json"
study_id() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$work/ids.json" "$1"
}
study_science() {
  python3 -B -m praxic_evidence --root "$work/study" science "$@"
}
study_science brief "$(study_id statement)"
study_science lean-source "$(study_id proof)"
study_science what-if "$(study_id reference)"
study_science replay "$(study_id downstream)" --snapshot "$(study_id snapshot)" \
  --toolchain "$PRAXIC_LEAN_TOOLCHAIN" --require-supported
```

The [driver](../examples/science/lean_project.py) runs two sums and a reduction.
The recorded numerator is $166650$. The question is whether the midpoint
estimate for the integral of $x^2$ over $[0,1]$ differs from $1/3$ by less
than $0.0001$. For a numerator $q$ and denominator $500000$, that means
$|3q-500000| < 150$.

Open [Model.lean](../examples/science/lean/Model.lean). The theorem
`Midpoint.observed` proves the bound for the recorded integer.
`Midpoint.bound` uses an extra premise to identify that reading with the
intended numerator. [Decision.lean](../examples/science/lean/Decision.lean)
uses the bound in another theorem.

Praxic initially records the premise as unresolved. The driver cites a
frozen copy of the experiment code and records why the author accepts the
interpretation for this run. Both conclusions gain support. Previewing
withdrawal of the citation removes support from both. The arithmetic about
the recorded integer still holds.

## Start with your own Lean code

A project can use plain Lean without any generated imports. With the CLI
[installed](../README.md#try-it), try a single file in a new directory.

```bash
trial=$(mktemp -d)
cat > "$trial/Sensor.lean" <<'LEAN'
namespace Sensor
opaque reading : Int
axiom calibrated : reading ≤ 25
theorem small : reading < 26 := Int.lt_of_le_of_lt calibrated (by decide)
end Sensor
LEAN
praxic --root "$trial" --json science import-lean "$trial/Sensor.lean" \
  --scope "sensor A, batch 7" --toolchain "$PRAXIC_LEAN_TOOLCHAIN" > "$trial/import.json"
premise=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["result"]["assumptions"]["Sensor.calibrated"])' "$trial/import.json")
claim=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["result"]["statements"]["Sensor.small"])' "$trial/import.json")
praxic --root "$trial" science brief "$claim"
praxic --root "$trial" science accept "$premise" --reason "Take the calibration on trust for this trial"
praxic --root "$trial" science brief "$claim"
```

The theorem moves from `unsupported` to `supported`. The deduction was
`verified` in both cases. Accepting a premise records a judgement. It does
not prove the premise. To cite evidence instead, use
`science support ID --evidence ID --reason TEXT`. Repeat `--evidence` for
items needed together. Separate justifications provide alternative paths.

## Start with Praxic

Given a [Result](science.md#read-a-decimal-from-an-existing-result) named
`reading` in an open `Science` instance `g`, create a target and export a module.

```python
from praxic_evidence.science import quantity

scope = g[reading]["scope"]
goal = g.hypothesis("Below 26", f"{quantity(reading)} < 26", scope=scope)
g.export_lean("Research", {"east": reading, "goal": goal})
```

Write `Research/Model.lean` for a reading of 25.

```lean
import Praxic
open Praxic

axiom calibration : east_quantity ≤ east
theorem observed : east < 26 := by rw [east_eq]; decide
theorem bound : goal := Int.lt_of_le_of_lt calibration observed
```

Then import the directory. Supply the trusted release root as `toolchain`.

```python
ids = g.import_lean("Research", toolchain=toolchain,
                    reasoning={"bound": "Use the calibration to bound the actual quantity."})
assert ids["statements"]["bound"] == goal
a = ids["assumptions"]["calibration"]
ref = g.reference("Calibration report", source="report.pdf", locator="Table 2", scope=scope)
link = g.support(a, evidence=[ref], reasoning="The certificate covers this batch.")
g.note("Check the date of the next calibration.", about=[a])
objection = g.object(link, reason="Does the certificate cover this run date?")
g.resolve(objection, reason="The run is inside the validity period in Table 2.")
print(g.what_if(ref))
```

The scope must agree across the objects. A standalone import defaults to
the study name. With an export Praxic infers its scope. Scope labels cannot
establish that a single batch justifies a universal claim. Read the actual
proposition before accepting it.

| Exported object | What the Lean author gets |
| --- | --- |
| Integer Result `east` | `east` is an opaque readout indexed by the exact Result ID. `east_eq` gives its recorded value. `east_quantity` names a separate interpreted quantity. |
| Assumption | An axiom tied to the existing premise, or its original Lean declaration. |
| Hypothesis | A proposition. A theorem whose type is that alias attaches to the same statement after a kernel type comparison. |
| Supported conclusion | The original checked theorem and its modules, or the earlier conditional proof applied to its premises. |

Use a fresh directory and a different module name such as
`g.export_lean("Next", {"prior": goal}, module="Earlier")` when the original
module is already named `Praxic`. Import `Earlier` and use `Earlier.prior`.
Exports preserve public names and refuse to overwrite differing files.
Experiments enter through Results. References and notes remain in Praxic.

## Match existing objects

- For independent code, pass `targets={"Sensor.small": goal}` to
  `import_lean`, or `--target Sensor.small=ID` on the CLI. This also works for
  an axiom and a matching Praxic Assumption. A type mismatch stops import.
- If an exported proposition was already present when the proof was checked,
  use `g.justify(goal, theorem=proof_id, reasoning="...")` to add the link
  afterwards. A unique theorem name also works. A previously unseen target
  needs an import with `targets` so Lean can compare the types.
- Use `language="lean"` with `g.hypothesis` or `g.assume` for a Lean proposition
  beyond the [fixed proof language](science.md#formal-language-and-trust).
  It elaborates separately with Lean's default imports and the Praxic
  symbols returned by `readout`, `quantity` and `fact`. Put project-specific
  definitions in ordinary Lean files.
- Two readings of 25 retain different IDs. A bare 25 acquires no provenance.
  For a hand-written `def copied : Int := 25`, use
  `g.link_result(ids["declarations"]["copied"], reading)` or
  `science link-result DECLARATION RESULT`. This records checked agreement
  for an integer literal of type `Int` or `Nat`. Withdrawing the observation
  leaves an independent arithmetic proof about the copied number intact.

## Inspect dependencies

Each declaration has its own record in `.praxic/records.db`. An import
publishes the project, declarations and proof links atomically. A project
theorem, including an intermediate lemma, has a statement, proof and
Justification with separate IDs. Matching an existing statement reuses
its ID. Editing source creates a new project version. Reimporting identical
inputs preserves existing IDs and withdrawals.

| Command after `praxic --root DIR science` | What to look for |
| --- | --- |
| `brief ID` | The proposition, key definitions, proof paths, conditions and assumptions. Use global `--json` for full IDs. |
| `catalog --math --role Definition` | Individual declarations, including library declarations. Use `--text` to narrow by name. |
| `lean-source PROOF_ID` | The captured module, source range, elaborated type and proof term. Library records identify the module and pinned release or compiled file. |
| `trace ID --files` | Follow the argument back through the proof, premises, readings, artifacts and workers. |
| `impact ID` | Follow uses of a declaration or scientific object forward. |
| `what-if ID` | See which conclusions lose support and which retain another argument. |

Type and body references come from elaborated constants. Editor references
in `source_uses` can include names erased during elaboration. These references
and checked agreements are available for inspection without adding logical
premises. Conditions on a theorem remain conditions. A proof reaching
`sorryAx` stays incomplete, including through private lemmas. Exporting
such a hypothesis exposes its type so a later file can prove it. Praxic
reports `propext`, `Quot.sound` and `Classical.choice` as foundations.
Extra axioms, including those generated by `native_decide`, need review.

## What replay checks

Ordinary reads use saved records and recheck evidence bytes. Explicit import
and replay compile captured sources offline. For each local module, Praxic
replays its declarations, including private ones, in Lean's kernel over
that module's imports. A module shadowed by the release fails the check.
Library modules that happen to share a local name prefix are outside the
replay list. Once all checks pass, a separate process inspects Lean's private
environment. Replay compares the fresh declaration graph against the saved
one and re-evaluates support.
Use a separately trusted [inventory digest](science.md#verify-a-handoff)
and `--require-supported` for a handoff. Proofs made with `science prove`
replay the same way.

This prototype accepts one standalone file or a directory rooted at the
module search path. It rebuilds all local Lean modules and ignores stale
local build outputs. It captures the Lake manifest and existing compiled
libraries in `.lake/packages/*/.lake/build/lib/lean`. Those dependencies and
the release are trusted inputs. Praxic neither downloads packages nor runs
custom Lake build steps. The 90-second import or replay budget per project
includes any inspector setup needed during that check. When several targets
are known together, [export and import them in
one project](exchange.md#try-several-proofs-or-group-known-targets) to share a build and replay.

The tests cover small projects and a separately built library. Full Mathlib,
custom native plugins and large builds have not been tested.

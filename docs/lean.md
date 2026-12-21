# Lean proofs

Praxic uses Lean to check that a conclusion follows from readings and
assumptions. Lean checks the deduction only. It cannot tell whether a
measurement is accurate, whether an assumption is reasonable or whether the
proposition says what you mean. Start with the [guide](agents.md), which covers
statements, readings and assumptions.

There are two routes, and both produce the same records:

- **One term.** `p.prove` checks a single Lean term for a statement in the
  [restricted language](#restricted-language).
- **Your own files.** Export Praxic objects as a Lean module, write ordinary
  Lean, then import the project. Use this for anything larger.

## Lean release and sandbox

Use a trusted, unpacked official Lean 4.37.0 Linux x86_64 release and pass its
root directory, the one with `bin`, `lib` and `include`. Run as a non-root user
with unprivileged user namespaces. The sandbox needs `/usr/bin/bwrap` with
`--ro-bind-data` and `--perms`, `/usr/bin/prlimit`, `/usr/bin/cat`,
`/usr/bin/stat`, `/bin/sh`, Git, `which` and `env`. Praxic checks the version
string. Trusting the release itself is up to you.

**Compiling Lean can run code**, so use only trusted sources and dependencies.
Builds run offline with sources mounted read-only. Each process has 16 GiB of
address space, each file 64 MiB, and scratch space is 512 MiB. An import or
replay has 90 seconds per project. Use a host cgroup to cap total memory.

## Prove one statement

Suppose `r` is a Reading with value 7.

```python
goal = p.state("Below eight", f"{px.readout(r)} < 8", scope=r.scope,
               language="restricted")
proof = p.prove(goal, "by rw [h0]; decide", using=[r], toolchain=lean)
```

The premises in `using` become `h0`, `h1` and so on. A reading contributes
`readout = value`. An assumption or a proven statement contributes its
proposition. `p.proof_source(...)` shows the generated module without running
Lean. On the command line use
`science prove STATEMENT --using ID --proof FILE --toolchain PATH`.

An accepted proof returns a `Proof`. Otherwise you get a report with `status`
set to `rejected` or `inconclusive` (out of time) and Lean's messages in
`diagnostics`. That attempt is kept as history and supports nothing.

## Write your own files

```python
goal = p.state("Below eight", f"{px.readout(r)} < 8", scope=r.scope)
p.lean.export("Proof", names={"count": r}, targets={"goal": goal})
```

This writes `Proof/Praxic.lean`. Add your own file next to it, for example
`Proof/Check.lean`:

```lean
import Praxic
open Praxic

theorem small : goal := by
  rw [goal_spec, count_eq]
  decide
```

Then import the directory.

```python
result = p.lean.import_project("Proof", toolchain=lean)
print(result.statements["small"].id == goal.id, result.proofs["small"].id)
```

A theorem whose type is an exported target attaches to that statement. Every
theorem, including intermediate lemmas, gets its own statement, proof and
justification. Every new axiom becomes an `unresolved` assumption that you must
[accept or support](agents.md#draw-a-conclusion). Importing the same files again
returns the same IDs, and edited files become a new project version.

| Exported object | In Lean |
| --- | --- |
| Reading `count` | `count` is an opaque integer, `count_eq` gives its value and `count_quantity` is the intended value |
| Assumption `a` | An axiom, with `a_spec` restating it in your aliases |
| Hypothesis | A proposition to prove |
| Supported conclusion | Its checked theorem, ready to use |
| `targets={"goal": s}` | Only the proposition, plus `goal_neg` for its negation |

`goal_spec` unfolds a target to your aliases. Use it before `rw`, because
rewriting matches the exact constant. Praxic leaves out a `_spec` lemma when a
name would clash.

Use `targets` when a conclusion lost its support and needs a new proof. A
retracted statement cannot be a target. All exported objects must have the same
scope. Use a new directory and another `module=` name if `Praxic` is taken.
Export never overwrites a file that differs, and a refused export records
nothing. `carried` in the result lists files copied from earlier projects, so
review them before you share the directory.

### Start from existing Lean

A standalone file or project imports without any export. Its scope defaults to
the study name.

```lean
namespace Sensor
opaque reading : Int
axiom calibrated : reading ≤ 25
theorem small : reading < 26 := Int.lt_of_le_of_lt calibrated (by decide)
end Sensor
```

- To match a declaration with an existing Praxic statement or assumption, pass
  `targets={"Sensor.small": goal}`. Lean's kernel compares the types, and a
  mismatch stops the import.
- To attach an imported proof to a proposition that was already exported when it
  was checked, use `p.justify(goal, proof=proof, reasoning=...)`.
- A bare number has no provenance. After importing `def copied : Int := 25`,
  `p.lean.agree(result.declarations["copied"], reading)` records that it equals
  a reading. The proof still does not depend on that reading.

### Groups of readings

```python
p.lean.export("Study", names={"a": r1, "b": r2, "c": r3},
              groups={"xs": ["a", "b", "c"]})
```

This adds `xs : List Int` and `xs_eq`. Rewrite with `xs_eq` and do not unfold
`xs`. A list of alias triples gives a `List (Int × Int × Int)`. For a keyed
[selection](selections.md), `p.lean.aliases(selection)` returns legal names and
groups in stored order. A group does not show that its readings cover the
population you care about, so state coverage as a separate premise.

### Prove a claim false

Prove a theorem of type `goal_neg`, for example
`mt goal_spec.mp (by rw [count_eq]; decide)`. Check it with
`p.verify(proof, snapshot=pin, refutes=goal, require_fresh=True, toolchain=lean)`.
A failed tactic or a timeout never refutes anything.

## Try drafts

Drafts give compiler feedback without recording evidence. Use a session when the
next attempt depends on the last error. Starting it pays off from about the
third attempt.

```python
with p.lean.draft_session("Proof", toolchain=lean) as session:
    draft = session.check("import Praxic\nopen Praxic\ntheorem t : goal := by decide\n")
    print(draft.compiled, draft.output)
```

This draft fails, because `decide` cannot see through the exported names. The output
says so, and the next attempt can rewrite with `goal_spec` and `count_eq` first.

If all candidates are known, use `p.lean.check_drafts(directory, candidates,
toolchain=lean)`. Pass complete modules, and keep the name `Draft.lean` free. A
draft with `sorry` compiles. Each check, or batch, has 90 seconds. A session
belongs to one Python process and rebuilds its base when files change.

Drafts and imports can differ, for example if a module reads files. Only a normal
import creates evidence. Several theorems in one import share one build.

## When an import fails

The error has a stable `code`, and `diagnostics` holds the file, line, message
and remaining goal.

| Code | Meaning |
| --- | --- |
| `lean_import` | Lean or its kernel rejected a module. `diagnostics["outcome"]` says how. |
| `lean_timeout` | The time limit was reached |
| `lean_target_mismatch` | The theorem has a different type from the target |
| `lean_binding_mismatch`, `scope_mismatch` | A generated file was edited, or scopes disagree |
| `lean_unavailable`, `lean_version` | The toolchain is missing or the wrong release |

`record_failure=True` keeps a failed attempt as history linked to its targets.

## What a proof depends on

`p.review(proof, include="all")` shows the proof's premises, readings, and
source. A reading is used by `value` when the proof reaches its recorded value,
and by `mention` when it only names it. Withdrawing the reading removes support
in both cases.

A proof that reaches `sorry` stays incomplete. `propext`, `Quot.sound` and
`Classical.choice` are reported as foundations. Any other axiom, including one
added by `native_decide`, becomes an assumption to review.
`praxic science lean-source PROOF_ID` prints the captured module, type and term.

## Check proofs again

`review` uses saved results. To run Lean again:

```sh
praxic --root copy verify ID --snapshot PIN --toolchain PATH --require fresh
praxic --root copy science replay --all --snapshot PIN --toolchain PATH
```

Praxic rebuilds the captured sources offline, replays every local declaration in
Lean's kernel, compares the result with the saved one and works out support
again. A mismatch or timeout gives no confirmation. `replay --all` covers every
proof in the project. Library modules and the toolchain are trusted.

## Restricted language

`language="restricted"` limits a proposition to `Int`, `Nat`, `Prop`,
single-letter variables with optional digits, quantifiers, arithmetic,
comparisons, divisibility and logical connectives, plus `min`, `max`,
`Nat.succ`, `Nat.gcd`, `Nat.lcm`, `Int.ofNat`, `Int.toNat` and `Int.natAbs`.
`px.fact(name)` names an atomic proposition. Terms cannot contain imports,
axioms, placeholders, comments, quotes or extra commands.

A proposition has at most 16,384 characters and 128 nested parentheses, a proof
at most 128 direct premises, and the generated module at most 1 MiB. The default
`language="lean"` accepts any Lean proposition over the default imports, and is
proved through your own files.

## Limits

- Dependencies must already be built in `.lake/packages/*/.lake/build/lib/lean`.
  Praxic neither downloads packages nor runs custom Lake steps.
- Mathlib, native plugins, large builds and groups of more than 252 readings are
  untested.

Runnable examples: [a complete study](../examples/science/core.py),
[a multi-file Lean project](../examples/science/lean_project.py) and
[a cited premise with an alternative proof](../examples/science/paper.py).

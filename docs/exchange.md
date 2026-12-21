# Exchanging Lean with Praxic

Export Praxic objects as ordinary Lean, write proofs in your own files and
import the project again. This guide covers proposition-only targets, ordered groups of readings, lemmas spelled with
your aliases, safe generated files, structured import failures, optional
failure history and per-reading usage. See [Lean projects](lean-projects.md)
for the basic route and [replay](lean-projects.md#what-replay-checks) for the
trust boundary.

Export never runs Lean. Draft checks and imports compile trusted sources
offline with Lean 4.37.0. Lean compilation can execute code.

## Start with the project client

```python
from praxic_evidence import client as px
p = px.open("project")
p.lean.export("Proof", names={"x": reading}, targets={"goal": claim})
# Write your theorem in a new Lean file, then compile it explicitly.
result = p.lean.import_project("Proof", toolchain=lean, targets={"answer": claim})
print(result.details["answer"], result.proofs["answer"].id)
```

A target alias such as `goal` also exports `goal_neg`, the proposition
`¬ goal`. A theorem with that type gets its own statement and proof.
The Lean kernel compares the type with the negative target. Inspect
`result.negations` for matches and use
`p.verify(proof, snapshot=pin, refutes=claim, require_fresh=True, toolchain=lean)`
to require current support for this exact refutation. The claim itself does
not acquire support or a withdrawal. The [core tests](../tests/test_core.py)
check that an application to the positive target fails.

## Try several proofs or group known targets

If you know several targets up front, export them together and write the
theorems in dependency order. A single import gives each theorem its own
proof and justification. They share a project and a fresh replay build.
Use separate imports if you need to publish each intermediate step.

To try several proofs, check a batch of complete modules before writing
the one you want. Use a new directory with the project client above.

```python
from pathlib import Path

directory = Path("Pair")
first = p.state("First", "True", scope="logic", language="restricted")
second = p.state("Second", "True ∧ True", scope="logic", language="restricted")
p.lean.export(directory, targets={"one": first, "two": second})

prefix = """import Praxic
open Praxic
theorem a : one := True.intro
theorem b : two := """
candidates = [prefix + term for term in ("a", "⟨a, a⟩")]
feedback = p.lean.check_drafts(directory, candidates, toolchain=lean)
for draft in feedback:
    print(draft.compiled, draft.output)

# After reviewing the diagnostics, submit the second source for a fresh build.
with (directory / "Draft.lean").open("x") as f:
    f.write(candidates[1])
result = p.lean.import_project(directory, toolchain=lean)
assert result.statements["a"].id == first.id
assert result.statements["b"].id == second.id
```

Skip `check_drafts` if you already know which source to import. It adds
work for a first-try success. The JSON operation `lean.check_drafts` takes
the same arguments. A successful request means the batch ran. Inspect each
`compiled` flag and its `output` (up to 4096 characters plus a truncation
marker). A module with `sorry` can compile.

## Adapt a proof after each diagnostic

Use a draft session when the next proof depends on Lean's response. Keep
the Python process alive while editing. For example, start with the exported
`Pair` directory and `prefix` above, before writing `Draft.lean`.

```python
with p.lean.draft_session(directory, toolchain=lean) as session:
    source = prefix + "a"
    diagnostic = session.check(source)
    if not diagnostic.compiled:
        print(diagnostic.output)
        # The goal is a conjunction. Supply a proof of each side.
        source = prefix + "⟨a, a⟩"
        print(session.check(source).output)

# Submit independently after reviewing the source.
with (directory / "Draft.lean").open("x") as f:
    f.write(source)
result = p.lean.import_project(directory, toolchain=lean)
```

- Supply a complete module on each call. The base must contain at least
  one Lean module and leave the top-level name `Draft.lean` free. Keep the
  trusted toolchain unchanged during the session.
- The first check builds the base. Later checks compare file names and
  SHA-256 digests of captured inputs, including project configuration and
  compiled Lake dependencies. A change rebuilds the entire base.
  `session.reset()` forces a rebuild on the next call. Exiting the context
  or calling `close()` drops the build and ends the session.
- Each candidate gets a separate offline sandbox with read-only base
  products and its own `Draft.lean` file. No process runs between checks.
  The Python object belongs to one caller. Separate CLI requests cannot
  share it. The batch API runs one disposable session per request.
- A single check or a whole batch has a 90-second budget, including any
  base build. Drafts require Linux memory-backed file descriptors and
  `/usr/bin/stat` in addition to the [Lean prerequisites](lean-projects.md#lean-release-and-sandbox).
  The base products together with their length headers must fit below
  64 MiB. The same limit applies per captured output stream. A build or
  operational failure stops the request and discards the base. A normal
  compiler rejection returns feedback and leaves the base available.
- Use only trusted sources. Drafts never publish evidence or alter your
  files. A draft can succeed or fail differently from an import, for example
  if a base module checks for the presence of the candidate. You can always
  import directly. Import and replay start fresh.

The operations below use the lower-level `Science` instance `g` and record IDs.
See the [complete example](../examples/science/core.py) for a runnable project.

## Export

```python
spec = g.export_lean(directory, names, module="Praxic", targets=None, groups=None)
```

| Argument | Meaning |
| --- | --- |
| `names` | Lean alias to object ID, as before. Results, Assumptions, hypotheses and supported conclusions. |
| `targets` | Lean alias to statement ID. Exports the proposition alone, whatever the statement's support. |
| `groups` | Group name to an ordered list of Result aliases from `names`, or a list of triples of them. |

The result contains the export `id`, the `module`, all `files`, the
`bindings` from Lean names to Praxic objects, and `carried`, which maps each
file copied from an earlier imported project to that project's ID. Review
`carried` before sharing the directory. It can contain unrelated or private
declarations from the earlier project.

### A target without its old proof

A hypothesis in `names` already exports its proposition. A conclusion in
`names` exports its checked proof, so Praxic refuses one that has lost
support. Use `targets` to repair it.

```python
spec = g.export_lean("Repair", {"east": reading}, targets={"goal": statement},
                     module="Next")
```

The module contains `def target_<id> : Prop := ...` and `abbrev goal`. It never
contains an alias to an earlier proof and never asserts the proposition. The
export record lists no proofs for the target. A theorem whose type is `goal`,
or one matched with `targets` on import, attaches to the same statement ID
after Lean's kernel compares the types.

For a statement discovered in an imported project, the proposition is the
type of the original declaration. Praxic copies that project's modules so
Lean can elaborate it. The old theorem is therefore visible to Lean. Citing it
gives no support, because the old theorem stands for the target itself and
support is a least fixed point. If the carried project already has a module
named like yours, Praxic asks for another `module`.

Praxic refuses a retracted or superseded statement as a target, since it can
never regain support. Target its replacement instead. The scope check is
unchanged. Every exported object, target and group member must share one scope.

### Groups of readings

```python
g.export_lean("Study", {"a": r1, "b": r2, "c": r3},
              groups={"xs": ["a", "b", "c"], "trials": [["a", "b", "c"], ["c", "a", "b"]]})
```

For a list group Praxic writes

```lean
def xs : List Int := [a, b, c]
theorem xs_eq : xs = ([25, -3, 7] : List Int) := by
  show ([a, b, c] : List Int) = _
  simp only [a_eq, b_eq, c_eq]
```

A triple group has type `List (Int × Int × Int)`. Each group equality is a
theorem derived from the existing scalar equalities. No list axiom is added.
Write `rw [xs_eq]` in your proofs. Unfolding `xs` by name (`rw [xs]`,
`unfold xs`) makes Lean create an equation lemma in your module, which
Praxic then records as one of your statements.

Members keep their order, and a member can repeat. The binding for `xs` and
`xs_eq` lists the member Result IDs in that order, with role `group` or
`group_equality` and shape `list` or `triples`. The export record keeps the
group's aliases. A group describes how a proof arranged its readings. It does
not establish that the readings cover any expected population. Select,
validate and order them before export, and state any coverage requirement
as a separate premise.

### Lemmas spelled with your aliases

Lean's `rw` matches the constant it sees. An exported Assumption is stated
over the generated symbols, so rewriting a goal written with your aliases
can fail even though the terms are definitionally equal. For each exported
Assumption and target or hypothesis with a Praxic proposition, the module
adds a lemma that restates it with the aliases.

```lean
theorem scoring_spec : (base_quantity = base ∧ trial_quantity = trial) := scoring
theorem goal_spec : goal ↔ (trial_quantity < base_quantity) := Iff.rfl

theorem lower : goal := by
  rw [goal_spec, scoring_spec.1, scoring_spec.2, base_eq, trial_eq]
  decide
```

`scoring_spec` stands for the same Assumption as `scoring`. `goal_spec` is
an unfolding helper and creates no new object. A reading without an alias
appears as `(_root_.PraxicData.readout N)`. Praxic omits the lemma when one of
the proposition's identifiers matches a name declared in the module, since
Lean would then resolve it to that name. A statement or Assumption discovered
in a Lean project gets no restatement. Use its original declaration.

### Safe generated files

- Praxic checks every destination before writing anything. It refuses a
  file whose bytes differ from the generated ones, a symbolic link and a path
  outside the directory. It never replaces an edited file.
- Each new file is written in full under a temporary name and then linked
  into place, so an interrupted export leaves no partial module. Repeating an
  identical export writes nothing and returns the same record.
- A refused export records nothing. Praxic renders the module, checks every
  destination and writes the files before it publishes the `lean_export`
  record, so a refusal leaves the store and its snapshot pin unchanged. This
  covers edited files, a carried module with the same name, invalid aliases
  and invalid destinations. The module's `-- Praxic export` line names the ID
  the store then assigns, computed from the same canonical fields.
- If a file appears after the checks, or publishing the record fails,
  Praxic removes the files and directories it created in that call and
  keeps everything else. It keeps a created file that someone has since
  edited or replaced. A crash between writing and publishing can leave
  generated files whose export record does not exist. Import then fails, and
  repeating the same export completes it.
- Aliases cannot be Lean keywords, `PraxicData` or generated names, and no
  two derived names (`a`, `a_eq`, `a_quantity`, `a_spec`, `xs`, `xs_eq`) can
  collide.
- Prefer a new directory. On import Praxic regenerates each recognized module
  from its recorded export and stops with `lean_binding_mismatch` if any file
  differs. The error's `diagnostics` name the export and the changed files.

Exports now carry `"version": 2` in their record. Records without a version
render exactly as before, so earlier projects keep importing and replaying.

## Import failures

```python
g.import_lean(path, toolchain=lean, scope=None, targets=None, reasoning=None,
              record_failure=False)
```

A successful import returns the same fields as before. A failure raises
`Error` with a stable `code`, a human message and, where available, a
JSON-ready `diagnostics` dictionary.

| `code` | `diagnostics["outcome"]` |
| --- | --- |
| `lean_import` | From the first error: `decide_reported_false`, `unsolved_goals`, `tactic_failed`, `syntax_error`, `elaboration_error` or `import_error`. `kernel_rejected` or `inspection_failed` when the kernel check or the inspector stops. |
| `lean_timeout` | `timeout`, with any messages produced before the limit. |
| `lean_target_mismatch` | `target_mismatch`, with the declaration, requested target, category, elaborated type, location and the objects it did match. |
| `lean_binding_mismatch`, `scope_mismatch` | The generated file, export or binding that disagrees. |
| `lean_unavailable`, `lean_version` | `toolchain`. |

Each Lean message has `file`, `line`, `column`, `severity`, `kind` and the
`message` text. Lean's error name, the remaining `goal` and the
`near_declaration` are added when present. `near_declaration` is the nearest
declaration header above the message in the source text, not an elaborated
name. Warnings such as `declaration uses sorry` appear with their own kind.
`stage` says whether Lean failed while compiling a module (`lean`, with the
`file`), reading imports, in the kernel check or in the inspector.

`verdict_on_target` is always `none`. A failed tactic, an unsolved goal or a
timeout says nothing about the truth of the proposition. Even
`decide_reported_false` concerns the goal that remained after the author's
rewrites, which can differ from the target. A formal refutation is a
separately imported theorem whose type is the negation of the target, and it
carries its own premises.

### Optional failure history

With `record_failure=True`, a failed attempt that reached Lean or target
matching (`lean_import`, `lean_timeout`, `lean_target_mismatch`) is kept as a
`lean_attempt` record. The error then carries `attempt` and
`diagnostics["attempt"]`. The record stores the compiled sources as blobs,
the scope, toolchain, requested targets, error code, message and diagnostics,
with `status: "diagnostic"`. Its parents are the requested targets, so
`impact` on a target lists its failed attempts.

An attempt is history only. It is not a scientific object, cannot be cited
as evidence and never changes the target's status, proofs or support.
Toolchain failures are operational and leave no record. Repeating an
identical failed import produces the same record ID.

## How a proof uses each reading

```python
from praxic_evidence import lean_graph
from praxic_evidence.graph import View

usage = lean_graph.usage(View(g.store), proof_id)
```

For an imported Lean proof, Praxic first rechecks the project record against
its stored sources and declaration records, then walks the elaborated type
and proof term. It walks through definitions, private helpers, generated
aliases and groups, and stops at each Praxic object. The answer is plain JSON.

| Field | Meaning |
| --- | --- |
| `readings` | Result ID to `usage`, `roles`, `in_type`, `in_body`, a shortest `paths` entry per role and any `groups` on the way. |
| `usage` | `value` when the derivation reaches the reading's generated equality axiom. `mention` when it names the readout or quantity without reaching that equality. |
| `roles` | `readout`, `quantity` and `equality`, as reached. |
| `statements`, `assumptions` | Earlier theorems and premises the derivation cites, with where and how they were reached. Their own proofs are separate derivations. |
| `groups` | Group bindings on any path, with their ordered member IDs. |
| `agreements` | Checked agreements between a copied literal on the walk and a Result. Context only. |

A theorem such as `base = base := rfl` mentions the reading and depends on it,
so withdrawing the reading removes its support. It does not use the value.
`(25 : Int) < 26` uses no reading. A reached equality is a fact about this
recorded derivation. Another proof of the same proposition may not need it.

A proof from `science prove` is an ordinary project, so its readings get the
same elaborated roles. Every premise passed with `--using` appears in the
proof body, because the generated theorem applies the term to all of them.

## Tested behavior

[The tests](../tests/test_exchange.py) cover target-only export with no
proofs, refusal of withdrawn and out-of-scope targets, repair of an imported
conclusion after its premise was withdrawn, a restated old proof that never
restores support, list and triple groups with negative and repeated members,
alias lemmas in a rewrite that matches the field-bridge failure, collisions
and keywords, edited and symbolic-link destinations, refused exports that
leave the store and snapshot pin unchanged and clean up after a late
conflict, byte-identical rendering
of an unversioned export, structured messages from a real failed `decide`,
a target mismatch, opt-in failure history, and `value` and `mention` roles
through groups, helper definitions and earlier theorems. Lean tests need
`PRAXIC_LEAN_TOOLCHAIN`.

### Remaining limits

- Suggesting existing statements with the same proposition on import.
- Restatement lemmas for exported conclusions. Their types come from the
  checked proof and may need unfolding the elaborator cannot perform.
- While another route supports a target, a proof that cites the target itself
  is listed among its supports. It never supports the target alone.
- Large groups beyond 252 readings, Mathlib and custom Lake builds.

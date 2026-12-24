# What Praxic should let a researcher do

These requirements describe what a researcher can do and rely on. They leave
the implementation open. See [the vision](vision.md) for the motivation.

## 1. Describe work before doing it, and build on it as you go

- A researcher can describe a step of their work (what it needs, what it does,
  what it produces) before running anything.
- They can build new steps on the results of earlier ones, including results
  that don't exist yet.
- A result remains part of the research record even if its file is deleted.
- Two logically independent measurements remain two separate pieces of
  evidence, even if their values are identical.

## 2. Trace what depends on what

- For any result or conclusion, a researcher can see everything it rests on:
  data, programs, parameters, and assumptions.
- For anything that changes or turns out to be wrong, they can see every result
  and conclusion it affects.

## 3. Make assumptions visible and open to revision

- A researcher can state the assumptions behind their work and see which
  results and conclusions rely on them.
- They can withdraw an assumption at any time and see everything that loses
  support.

## 4. Avoid repeating work

- A researcher never has to wait for a computation that has already been done
  under the same conditions.
- When something changes, only the work affected by the change needs to be
  redone.

## 5. Run the same work anywhere

- A researcher can run the same step on their own machine or on a Slurm cluster
  without describing it again.
- Wherever it runs, its results become part of the same research record.

## 6. Connect evidence to formal proofs

- A researcher can use recorded results in Lean proofs.
- They can see which results, lemmas, and axioms a proof actually used, without
  listing them by hand.

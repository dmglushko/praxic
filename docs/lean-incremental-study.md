# What can Praxic reuse between Lean checks?

These experiments use Praxic `05fb490` and [Lean 4.37.0](lean-projects.md#lean-release-and-sandbox).
They study a possible extension to [batch drafting](exchange.md#try-several-proofs-or-group-known-targets).
The current importer and replay both start from captured source. Replay
compares the full declaration report with the saved one.

## Three checks for a reuse proposal

### Hiding an input can silently change the theorem

The [existing test](../tests/test_lean_drafts.py) changes a file read via
`include_str` and checks that fresh import fails. There is also a case where
both builds succeed. Use this source for `Claim.lean`.

```lean
import Lean
elab "markerValue" : term => do
  let present <- System.FilePath.pathExists "Marker.lean"
  return Lean.mkNatLit (if present then 1 else 0)

theorem chosen : markerValue = markerValue := rfl
```

With only this file, `lean_project.inspect` reported `chosen : 0 = 0`.
Adding a comment-only `Marker.lean` produced `chosen : 1 = 1`. Both passed
kernel checks. This simulates the difference between showing only imported
files and showing the entire project. Falling back on compilation errors
would miss the change. Recording only files successfully opened would also
miss the original test for an absent file.

### The same project can yield two different reports

```lean
import Lean
elab "timeValue" : term => do
  return Lean.mkNatLit (<- IO.monoMsNow)

def tick : Nat := timeValue
theorem chosen : tick = tick := rfl
```

Two fresh inspections of these exact bytes with the same toolchain reported
different values for `tick`. Both proved `tick = tick`. This is a deliberately
nondeterministic project. It shows why hashing all files or tracking all file
accesses alone cannot guarantee reproducibility. Fresh replay can detect a
changed report even when the theorem prints identically.

### A rejected draft can affect the next candidate

In a directory containing a comment-only `Base.lean`, pass these two strings
to `p.lean.check_drafts` in order.

```lean
import Base
#eval IO.FS.writeFile "scratch.txt" "yes"
theorem broken : False := True.intro
```

```lean
import Base
#eval IO.FS.readFile "scratch.txt"
theorem dependent : True := True.intro
```

The first failed after writing the file. The second compiled in that batch
but failed both in a separate call and on fresh import because the file was
absent. No scratch file reached the source directory. The current batch uses
a new Lean process per candidate within one writable sandbox. Across editing
turns, share only a read-only build of the base and give each attempt its
own scratch space. Keep direct submission available even after a draft fails.

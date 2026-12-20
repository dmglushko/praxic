# What can Praxic reuse between Lean checks?

These experiments use Praxic `05fb490` and [Lean 4.37.0](lean-projects.md#lean-release-and-sandbox).
They measure a prototype extension to [batch drafting](exchange.md#try-several-proofs-or-group-known-targets).
The current importer and replay both start from captured source. Replay
compares the full declaration report with the saved one.

## Which approach is worth building?

For repeated edits to a single proof, try a disposable draft session in a
Python process that stays alive across attempts. Keep fresh import and replay
independent. The [Python API](exchange.md#adapt-a-proof-after-each-diagnostic)
implements this approach. The measurements below refer to the prototype.

| Approach | What happened | Recommendation |
| --- | --- | --- |
| A. Hash the whole project and environment | Only the identical repeat hit across six states of an eight-module chain. A clock read changed the report with identical static inputs. | Compare captured base bytes to decide when to rebuild a draft session. Never infer a current verdict from a file hash. |
| B. Discover inputs during compilation | File tracing found the hidden read and a failed lookup. On the small test, tracing raised median compile time from 0.16 to 1.62 seconds and still missed the clock. | Useful for diagnosis. This timing applies only to the tested tracer and fixture. |
| C. Give each module only its declared inputs | Editing the last module took 1.25 seconds against 2.15 for a fresh inspection. Even with an empty cache, the restricted build passed a theorem the ordinary build rejected. | Reject as a transparent verifier optimization. An error-triggered retry never runs on a silent success. |
| D. Keep a disposable base for draft feedback | Repeated checks built the base once, with a separate offline sandbox per candidate. Later turns took a median 0.16 seconds against 0.72 for individual batch calls. | Pilot for multi-turn editing. Continue to import finished sources directly. |

For D, the shared state was a set of compiled files held in memory. Each
turn recaptured source, configuration and package bytes. Changes rebuilt
the base, including a same-size edit with a restored timestamp and a change
to a compiled library. Each new Lean process saw the base read-only.
An independent trial blocked a write to the shared module, isolated a
failed draft's scratch file and used the compiler's output to construct
the next successful proof. Fresh inspection confirmed the result.

## Cost through fresh publication

For a proof of `∀ n : Nat, n < n + 1`, each search ended with a valid term.
Direct submission tried each term through the ordinary importer. The session
checked one candidate at a time and imported the winner from scratch.
Each row gives median wall time over three rounds, excluding replay.

| Attempts including the winner | Direct import | Draft session | Faster in all three pairs |
| ---: | ---: | ---: | --- |
| 1 | 1.41 s | 2.09 s | Direct |
| 2 | 1.98 s | 2.19 s | Direct |
| 3 | 2.67 s | 2.31 s | Session |
| 7 | 5.80 s | 3.10 s | Session |

Two additional baselines used the existing batch helper. Seven separate
one-candidate calls took 6.65 seconds through import. The session was 2.14×
faster, or 1.78× including fresh replay. One batch with all candidates known
in advance took 3.34 seconds. The faster of batch and session varied by round.
The session's advantage is that each new candidate can depend on the last
diagnostic.

The one- and seven-attempt trials ran together. A follow-up used the same
driver with the last two or three terms. All 30 timed publications produced
the same project ID and passed fresh replay. The trials used Python 3.14.4,
two Lean threads and a prepared inspector. They exclude export and time spent
choosing edits. These are small scripted trials with three base modules.
The crossover can move with package size, proof complexity and machine load.
There was no Mathlib trial or measurement of total agent time.

## What to try next

Start with a client that can keep one Python object alive across edits.
Independent CLI invocations cannot share it. Test a real editing workload
before adding any persistent service. Keep the release fixed for the session,
bound collected artifacts and output, apply one deadline per attempt, and
discard the base on failure to initialize or a broken session. Give each
candidate its own actual source file in the sandbox. A prototype that read
the candidate from standard input rejected a program that looked for its
own file, even though fresh import and replay succeeded.

Keep direct submission available regardless of draft results. Never save
draft products as evidence. The [Poisson example](../praxic_evidence/poisson.py)
deliberately records a failed control and changes its premises. Its separate
publications serve a different purpose from searching for a single proof.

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
absent. No scratch file reached the source directory. The batch at `05fb490` used
a new Lean process per candidate within one writable sandbox. The session
implementation gives each candidate its own sandbox, including in batches.
The [draft tests](../tests/test_lean_drafts.py) now check this isolation.

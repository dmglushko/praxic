# Why the graph exists

Holds everything declared in a study and everything that happened, and answers
what depends on what and whether a result is still current. The rest of Praxic
uses it to plan runs, show traces, check proofs and import studies.

## Scope and boundaries

- **What it owns**: declared data, operations, rules, recorded runs and the
  dependency and freshness answers derived from them.
- **What it does not own**: running commands, managing batches or storing large
  file contents.
- **What it is not meant to do**: decide whether a scientific claim is true, or
  discover inputs that nobody declared.

## When goals conflict

- Honesty about freshness and support comes before convenience: if a result's
  basis is missing, changed or uncertain, the graph reports it rather than
  calling it current.
- Atomic, consistent updates come before partial progress: an invalid change
  fails cleanly and leaves the graph untouched.

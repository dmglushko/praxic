# What the graph promises

Why this module exists is in [its goal](goal.md).

Serves [project promises](../../docs/promises.md): `complete-record`,
`trace-both-ways`, `current-means-current`, `open-assumptions`,
`build-on-unfinished-work`, `safe-together`, `nothing-disappears`,
`parts-stand-alone`, `import-again`, `results-choose-next-steps`,
`discover-outputs` and `tagged-data`.

## Current

**complete-trace**: A trace finds everything a result rests on. It stops only at
data that nothing produces, and at a claim that speaks for an input.

**complete-effect**: For any data, all results that may change or lose support
are found, and no others.

**honest-state**: A result is current only if it was made from what is declared
now, and everything it needs is current too. Example: a measurement leaves a
folder, and the average made from that folder is out of date.

**bounded-claims**: A claim excuses an input only for the outputs, the program
and the command it was made for, and never for its own evidence. Example:
"threads do not matter" was said for one solver. It says nothing about the next.

**whole-changes**: A change happens completely or not at all, and other
processes see it.

When things go wrong:
- A wrong name, a cycle or a second producer raises `Error`, and nothing changes.
- A file that is gone gives the state `missing`, and what needs it is not current.

## Left open

- How records are stored, and whether an old study can be opened.
- Whether a claim is true, and inputs that nobody declared.
- What remains if an error is caught inside a larger `edit` block.

# How an experiment becomes evidence

Suppose a mesh generator feeds an assembler, and two solvers consume the
same assembled system. The application knows how to read the mesh and
evaluate the solution. Praxic can share the work and record the results
without knowing what a finite element is.

| Step | What crosses the boundary | What to inspect |
| --- | --- | --- |
| Define work | A command or Python stage declares its inputs, settings, code dependencies and outputs. A reusable module describes its interface in a manifest. | [Modules](modules.md), [port contracts](port-contracts.md) |
| Choose work | Python can branch after reading an output. A saved workflow connects modules through named ports. | [Planning](execution.md), [choices](choices.md), [workflows](workflows.md) |
| Execute | A request key identifies reusable work. File content identifies the result passed downstream. | [Cache](../packages/cache), [inspection](inspection.md) |
| Save | A report records branches, stage calls and returned values. Files referenced by the report can have a separate lifetime. | [Saved runs](inspection.md), [moving a study](study-exchange.md) |
| Evaluate | Review pairs observations under declared conditions. Verification checks thresholds. Replay executes trusted work again. | [Review](review.md), [verification](verification.md), [replay](replay.md) |

## Follow one change

Change only the second solver's tolerance. The mesh and matrix requests
stay the same. The second solver gets a new request. If its result file
is byte-identical, a downstream stage keyed only on that file and its
own unchanged dependencies can hit. A stage that also reads the changed
tolerance must declare it separately.

Now change the reference data used to score the solutions. The solutions
may still be reusable. The scores and conclusions need another look.
[Impact checks](impact.md) use a prior workflow snapshot to identify
affected steps. A saved report alone cannot reconstruct every undeclared
dependency or guarantee that its files are still available.

## Other ways in

- A CSV can enter directly at Review. It supplies observations, with no
  automatic history of how they were produced.
- [Resident](resident.md) keeps intermediate objects in a running process.
  Plan explicitly which results need to survive that process.
- [Studio](workflow-studio.md), the [CLI](commands.md) and
  [agent tools](agents.md) expose different parts of this flow. A domain
  application can keep its own editor, module formats and validation suite
  while importing the runner. Sharing a runtime does not make manifests
  or user interfaces interchangeable.

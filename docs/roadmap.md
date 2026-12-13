# Roadmap

Praxic should help someone answer three questions about a change to a
computational method. Did it solve the same problem, did it meet the
accuracy requirement, and what did it cost?

## Available now

- The installable runner supports command-line and Python stages,
  content-addressed artifacts, choices after reading results, parallel
  execution and an experimental worker pool.
- The [examples](../examples/README.md) exercise a deterministic optimization
  problem, a replicated simulation and a numerical integration study.
  They share the same runner and report format.
- [Review](review.md) compares cost at a common quality target or quality
  under a cost budget. It accepts saved runs, CSV files and Python records.
- Plans, cache explanations, paired comparisons and threshold checks have
  JSON output. Saved runs can retain the underlying artifacts. Legacy
  reports may lack branch limits or the inputs needed to explain a change.
- [Cache and Review](installation.md) install separately. A cached program
  can become a stage in an experiment, and reviews can run without a runner.
- [Review protocols](review-protocol.md) check declared cases, references,
  units and constraints. [Measurement audits](measurements.md) distinguish
  fresh observations from reused results and flag inconsistent outputs.
- [Inspection](inspection.md) traces possible file dependencies. The
  [optional MCP server](agents.md) reads saved evidence within one directory.

## Next steps

1. **Quantify uncertainty.** Separate independent replications from repeats
   within a single call. Test how noise, early stopping and cache hits affect
   a comparison. Make uncertainty and the limits of each claim explicit.
2. **Track the source of a table.** Link observations back to their evidence
   and record which transformations produced them. A plain CSV column can
   contain a cached timing or a stale reference without identifying either.
3. **Reproduce a claim independently.** Bundle a declared baseline,
   verification protocol, code and required inputs. Replay in a clean,
   isolated environment with explicit resource limits. Report missing
   evidence and differences between the recorded and reproduced outcomes.
   Checking a saved JSON file alone cannot prove that a computation ran.
4. **Try the interface with people and agents.** Measure how often an
   experiment misses a check, makes an incorrect claim or repeats expensive
   work. Use identical tasks and compare ordinary scripts with the Praxic
   commands. Include misleading cached timings, incompatible inputs and
   changed baselines. Track compute use and human intervention. Include
   the read-only MCP tools in the evaluation.
5. **Build review tools around demonstrated needs.** Start with tables
   and plots derived from saved evidence, refresh only affected analyses
   and show which inputs changed. Try these with independent researchers
   before introducing a shared service, visual editor or a plugin catalog.

Keep scientific models, cluster configuration and discipline-specific
analysis in client projects. A new domain should be able to use the core
without changing how it schedules work or stores results.

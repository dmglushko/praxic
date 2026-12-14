# Reuse a group of stages

A composite is a project template for part or all of a workflow. An
**operation** names the task, an **implementation** names one way to do
it and a **stage** is one configured use of a module. Inserting a
composite adds each of its stages to the graph.

## Save a composite

Open a copy of the [signal example](../examples/modules) in the
[workflow editor](workflow-studio.md).

1. Select **smooth**, choose **Select stages**, then select **score**.
   Choose **Save composite** while both stages are selected.
2. Enter `Signal analysis` as the operation and `Smoothed error` as the
   implementation. Use the same operation for other implementations of
   this task.
3. Keep `inputs.signal` checked and give it the public name `raw`.
   Uncheck `inputs.clean` to always use that reference. Expose
   `smooth.window` as `width` and leave `smooth.method` unchecked.
4. Expose `smooth.smoothed` as `estimate` and `score.rmse` as `error`.
   Uncheck the other output and metric. Choose **Save template**.

Studio writes a new file under `composites/<operation>/<implementation>.json`.
It captures the applied draft. It does not save the workflow or run any
code. Existing templates cannot be overwritten.

## Use it in the graph

Choose **+ Composite**, select **Signal analysis / Smoothed error** and
set the stage prefix to `trial`. Bind `raw` to `smooth.smoothed` to
apply a second pass. Set `width` to **Fixed value** and enter `7`.
Name the new error column `trial_error`. Leave the estimate column
blank if you only need the metric.

**Insert stages** adds `trial_smooth` and `trial_score` to the draft.
The second stage reads `trial_smooth.smoothed` and `inputs.clean`.
The original stages and result columns stay in place. Check the graph
and choose **Plan**. You can undo the insertion as one edit or choose
**Save graph**. A workflow needs at least one reported result to save.

## What stays connected

- A public input represents one source. Changing it updates every use
  inside the selection, preserving repeated files and their order. The
  choices must satisfy all receiving [port contracts](port-contracts.md).
  A fixed source must still exist by the same reference.
- An exposed setting can retain its value, take a fixed value or bind
  to an existing sweep. A retained sweep shares the original axis when
  names and ordered choices match. A missing axis is added after existing
  axes and can multiply the branch count. Different choices under the
  same name require an explicit override or a revised template.
- Choose at least one public output or metric. Public names and complete
  stage names follow the [workflow naming rules](workflows.md). Public
  fields control the insertion form. All internal stages remain editable.
- You can capture inserted stages together with more stages. Each
  template contains a finite graph with project-relative module paths,
  settings and port mappings. It has no dependency on earlier templates.
  It contains neither module code nor input file contents.
- Keep the referenced modules in the project. Studio checks the captured
  manifest hashes before insertion. After a declaration changes, review
  the graph and save a new implementation. Source files remain live
  dependencies of the ordinary stages. Review trusted code before running.
- The saved graph uses ordinary v1 nodes. Each stage retains its resource
  requests, dependencies, cache checks and run trace. No composite stage
  runs on top of them. A public metric identifies a measurement. Set
  acceptance criteria separately when comparing implementations.

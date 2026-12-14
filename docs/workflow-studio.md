# Edit and run a workflow in Studio

Open a trusted project in [web Studio](web-studio.md). This example copies
two modules and their input data from the repository.

```sh
cp -R examples/modules signal-study
praxic studio signal-study
```

The previous `praxic-studio --workflow signal-study` command opens the
same page. For a new graph use `praxic-studio --blank DIR` with an existing
directory. Choose **Start blank workflow**. For a complete working example
choose a profile, preset and new folder in [Settings](settings.md).

![Workflow editor showing the signal and reference inputs](images/workflow.png)

## Start from a working method

Choose **Import method** to map a [command or Python function](import-methods.md)
or build an [Eigen adapter](library-adapter.md). One **operation** names
the logical task. A module or a [composite](composites.md) implements
it. Each use with chosen connections and settings is a **stage**.
Try the [two-solver rehearsal](../examples/imports) in a new directory.

**Add to graph** creates a stage and uses the example files as workflow
inputs. The same path and type reuse an existing input. Check the
connections. **Finish** keeps the saved module for later. For your first
stage, Studio suggests reporting its outputs. Select each stage and check
the desired files and metrics under **Report results**.

## Make an edit

Select **smooth**. Change the window sweep to `[1, 3, 5, 9]` and choose
**Save settings**. The graph now has eight branches across two methods.
A shared sweep affects every setting that references it.

- **+ Input** declares a file path relative to the project, a type and
  an optional [scientific contract](port-contracts.md). Select an input
  and choose **Edit input** to revise it.
- **+ Module** lists local implementations and also accepts a folder
  or manifest. Name the stage. Select its sources and change settings
  in the inspector. Use comma-separated sources for an ordered multiple
  input. **Apply** updates the draft. **Save settings** saves the entire
  workflow. **Advanced edit** retains the JSON controls.
- **Vary** lets you set one value, share a sweep or enter a new list
  with one value per line. Sharing an axis varies stages together.
  A separate axis adds another dimension. **Duplicate** copies a stage
  or path including its internal connections and sweep bindings.
- **Select stages** lets you toggle individual stages. Shift-click also
  extends a selection. Use **Save composite** to choose public fields
  and **+ Composite** to insert a [saved template](composites.md).
- Under **Run options and advanced editing**, **Results & labels** maps metric and artifact names to module outputs,
  for example `{"rmse":"score.rmse"}`. Add scalar labels for the report.
- **Edit JSON** exposes the complete file, including structural edits.
  **Plan** checks an applied draft without running code. **Save graph**
  validates and publishes it. A change in another editor blocks a stale
  save. Undo and redo keep up to 50 graph edits in the current page.

Drag the canvas to pan, Ctrl-scroll to zoom and press 0 to reset zoom.
Ctrl+S saves. Use Ctrl+Z and Ctrl+Shift+Z outside a text field for graph
history. Reloading discards browser history.

## Compare or replace a path

Build both alternatives in the graph. Use the same input references.
Include any data conversions as ordinary stages inside the path whose
cost you want to measure. Select the stages in the first path, choose
**Compare paths**, check all stages in the second and choose one result
per path. Each selected stage must contribute to that result. Both
results need the same file type and scientific contract. Shared upstream
work stays outside the selection.

Choose a checker module that takes the result as an input and reports
a number. Bind its other ports to the same references for both paths.
Inspect units, ordering, private settings and the checker's definition.
Set a separate direction and threshold. **Add comparison** adds two
checker stages and their reported scores to the draft. The editor checks
the declared connections. Only you can establish that the independently
chosen checker measures the intended quantity.

![Two solvers sharing an input and independently checked against the original system](images/paired-solvers.png)

Save and run. **Review** shows each path's decision for the selected
branch. Expand the details for stage settings, wall times and cache use.
Shared and unrelated work is shown separately. **Acceptance rule** changes
the threshold or direction for the next run. Existing reports retain
their own rule. One pair is supported per workflow. Removing its rule
leaves the checker stages and metrics as ordinary workflow nodes.

**Replace** redirects consumers and reported files from the selection
to another path already on the graph. Review the replacement's own
settings. There is no automatic conversion or tolerance matching.
Other public outputs, reported metrics on the removed stages and
orphaned sweeps must be resolved first. Replacing a complete compared
path preserves its checker and acceptance rule. Undo is available.

## Execute and review

Under **Run options and advanced editing**, choose cores and a maximum
number of new stage requests, or leave them
blank for runtime defaults. Zero new stages permits cache hits only.
**Run locally** asks for confirmation, then executes the saved workflow
with your account permissions. Check the code before confirming. Settings
or declared file changes invalidate the reviewed plan. **Stop run** terminates the local
process group. Detached processes may survive.

Studio records the declared files before and after the run. Review
shows saved branches, including original values on cache hits. Reused
timings do not constitute fresh measurements.

![Saved branches and selected observation](images/results.png)

Select a metric and branch in **Review**. **Cite result** shows the
[citation](citations.md). **Add note** links the report to a
[study](study-studio.md). **Export plot** writes a table, figure and
provenance to a new directory. **Create HTML** uses a
[review protocol](review-protocol.md) to produce an offline report.

## Check changes

Choose **Check changes** to compare declared files against a saved
[workflow snapshot](impact.md). **Rerun point** checks the snapshot,
branch index and choices before confirming a partial run in a new
directory. A partial report cannot establish full sweep coverage.

## Share a project

Open [Workspace](workspace.md) to share or restore a project or manage
pinned archives in the [starter library](starter-library.md). Review
the inventory and explicitly choose whether to include inputs. Machine
settings stay local. **Prepare agent job** previews declared files before
creating a separate [bounded job](agent-jobs.md). Neither operation
launches the workflow.

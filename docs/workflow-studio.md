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

## Make an edit

Select **smooth**. Change the window sweep to `[1, 3, 5, 9]` and choose
**Save settings**. The graph now has eight branches across two methods.
A shared sweep affects every setting that references it.

- **+ Input** declares a file path relative to the project, a type and
  an optional [scientific contract](port-contracts.md). Select an input
  and choose **Edit selection** to revise it.
- **+ Module** accepts a local module directory or manifest. Choose
  **Edit selection** to connect compatible sources and set parameters.
  Use an ordered JSON array for a multiple-file port. Bind a sweep with
  `{"sweep": "window"}` and declare its choices in the sweeps field.
  Use [Modules](module-studio.md) to edit the implementation.
- **Results & labels** maps metric and artifact names to module outputs,
  for example `{"rmse":"score.rmse"}`. Add scalar labels for the report.
- **Edit JSON** exposes the complete file, including structural edits.
  **Plan** checks an applied draft without running code. **Save graph**
  validates and publishes it. A change in another editor blocks a stale
  save. Undo and redo keep up to 50 graph edits in the current page.

Drag the canvas to pan, Ctrl-scroll to zoom and press 0 to reset zoom.
Ctrl+S saves. Use Ctrl+Z and Ctrl+Shift+Z outside a text field for graph
history. Reloading discards browser history.

## Execute and review

Choose cores and a maximum number of new stage requests, or leave them
blank for runtime defaults. Zero new stages permits cache hits only.
**Run locally** asks for confirmation, then executes the saved workflow
with your account permissions. Check the code before confirming. Settings
changes invalidate the reviewed plan. **Stop run** terminates the local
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

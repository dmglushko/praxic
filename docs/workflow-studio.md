# Edit and run a workflow in Studio

To change an implementation or its ports, open the [module editor](module-studio.md).
Use **Workflow** and **Prepare agent job** for a [private approval copy](approvals.md).

Studio works offline on a Linux or WSL desktop. Install the
[Studio extra](installation.md) and open a project.

```sh
praxic new study --preset signal-processing
praxic-studio --workflow study
```

Press **F11** to enter or leave full screen. Studio sizes the main window
to the available desktop. On WSLg it tries XWayland first to avoid stale
menu images. Set `QT_QPA_PLATFORM=wayland` to select native Wayland.

You can also open `praxic configure`, choose a profile and scientific preset
and use **New project**. This creates a [starter](starters.md) with the
chosen preset and profile in a new directory. It leaves the original
project and any other unsaved settings alone.

The following example uses [two connected modules](../examples/modules)
from a source checkout. Copy the directory to experiment with it.

```sh
cp -R examples/modules signal-study
praxic-studio --workflow signal-study
```

![Two input files feeding a smoothing module and an error calculation](images/workflow.png)

To start from a colleague's full project, use **Workflows** and
**Starter library** in the settings window. See the [library guide](starter-library.md)
for pin verification. To run projects together, [create a local queue](queue-studio.md).

## Declare scientific properties

Select an external file in the graph and edit its declaration. Supply the
unit, data type, shape and coordinate frame that you know. For example,
`?, 3` means an unknown number of three-component vectors. Use `[]` for a
scalar. The inspector filters connections by these [port contracts](port-contracts.md).
A new declaration must work with existing consumers. Praxic checks the
declarations only. A workflow author still needs to validate file contents.

## Make an edit

1. Select **smooth** on the graph or in **Inspect**. Its signal comes from
   `inputs.signal`. Each port lists type-compatible sources that keep the
   graph acyclic. Use **Disconnected** to remove a binding.
2. Edit **window**. Keep **Parameter sweep** and enter 3, 5 and 9 on separate
   lines. Keep **method** at mean and median. These two independent axes
   produce six branches. To vary two settings together, choose **Use an
   existing sweep** on the second setting.
3. Select **score**. Notice that the reference input comes directly from
   the clean data. Its other input receives the smoothed signal. The check
   marks show what goes into the report. Use **+** to add an alias for an
   artifact or metric, or **×** to stop recording one.
4. Choose **Workflow** in the inspector to edit the labels included with
   each branch. If you change method names, case labels or units, update
   the separate review protocol as well.
5. Choose **Plan** to validate the current draft. The preview reads local
   declarations and shows the equivalent command without running modules
   or probing the cache. Save with **Ctrl+S**. Only valid drafts can be saved.

For a new graph use **Workflows → Start blank workflow** or
`praxic-studio --blank DIR`. Choose an existing directory without a
`workflow.json`. Add modules by selecting a [manifest](modules.md) and
add inputs by choosing files and declaring their types. Both must reside
under that workflow directory. Studio does not determine a dataset's type
by inspecting its contents.

Drag the background to pan. Scroll to zoom. With the graph focused,
press **0** to fit the graph. Use **Ctrl+Z** and **Ctrl+Shift+Z** to undo
and redo. **F5** reloads from disk. Changes made in a second editor block
an overwrite. Draft history lasts only while that window stays open.
Python callers can use the same [checked edit operations](authoring.md).

## Execute and review

**Run** shows the branch count, repetitions, modules, output path, CPU
allocation, request budget and command. Review any code before clicking
**Run locally**. It runs with the permissions of your account. The editor
uses the workflow directory as the working directory. File and environment
overrides follow [configuration precedence](settings.md).

- **Maximum new stage requests** counts starts. A zero limit permits
  cache hits. Repetitions and warmups can launch several processes for
  one request. A refusal can leave valid earlier computations in the cache.
- A change to effective defaults after the dialog opens requires checking
  the new settings before launch. The child checks the same fingerprint.
- The window remains responsive during execution. **Stop run** asks the
  runner to terminate local work. Scripts that start independently detached
  processes must manage those processes themselves.
- Studio compares declared files before and after the run. A change marks
  the saved branches as failed for evidence purposes. The outputs remain
  available for diagnosis. Avoid concurrent edits since checks do not lock
  the input files.

Open **Results** after a run or use **Workflow → Open saved run** later.
Select a cell for its full precision or content ID. Cached values keep
their original measurements. A cache hit is not a new timing sample.

![Six recorded branches with a selected error measurement](images/results.png)

Choose a [review protocol](review-protocol.md) and **Create HTML** to
write a new [offline report](visual-review.md). Existing files are never
replaced. The HTML contains observations and identifiers, so inspect it
before sharing. The desktop only opens a browser when you explicitly
choose **Open review**.

## Check changes

After saving new edits, choose **Check changes**. For example, append a
comment to the copy of `smooth/series.py` and check against the first run.

![A changed module, its downstream consumer and potentially affected outputs](images/impact.png)

The helper participates in the smoothing request. Scoring can still reuse
a cached answer if its input bytes match a previous result. The
[impact report](impact.md) describes possible changes before execution.
The new run shows what was actually executed or reused.

## Share a project

Choose **Share** in a saved workflow. The inventory includes workflow JSON,
module manifests and code. External input names and hashes are visible.
Raw input content, local project settings and the review protocol each
require an explicit choice. Machine settings stay on that machine.

On another desktop open **Workflows → Restore project** from the settings
window, inspect the inventory and supply matching local copies of any
omitted inputs. Studio checks the previewed inventory again before writing
and opens the restored project without executing it. Confirm the sender
and inspect the code separately. The [command-line handoff](project-handoff.md)
works without Qt.

## Inspect a point without rerunning the whole sweep

Open **Results** and select a cell. In the example smoothing project, choose
the RMSE on branch 3. **Cite result** shows the exact [citation](citations.md)
you can save, including its value, choice labels, report digest and coverage.
Review it for private labels. A recipient can run `praxic-review cite check`
against a copy of the exact report. The citation contains no input files.

For a stable workflow run with sweeps, **Rerun point** checks the original
choices, branch index and [snapshot](impact.md). Studio shows a fresh
confirmation with the current settings, including the repeat count and
the equivalent [selection command](workflow-selection.md). Specify zero
new stage requests to check whether the point is available in cache.
Change cache mode to **Bypass cache** in project settings and allow the
required stage requests for a fresh calculation.

Studio saves the point in a new directory at its original branch index.
Its report is partial and cannot establish full coverage. If a module
or input changed, use **Check changes** to see what happened. A new run
of the current workflow can then establish a new baseline. A snapshot
checks declared dependencies and cannot freeze a working directory.

# Develop a module in Studio

Create a module with a runnable example, edit its interface and code,
test it against reference cases and pack it for another researcher. Studio
is a [local web application](web-studio.md). The same operations work
through the [module commands](modules.md) and [Python API](module-authoring.md).

```sh
praxic-studio --new-module my-filter
praxic-studio --module my-filter
```

The first command creates a small runnable example in a new folder and
opens it. The second reopens it later. In any open project, the **Modules**
tab can also open a module folder or create a new one. Enter paths relative
to the project. Studio refuses paths outside the project folder and paths
through symbolic links.

Choose **Import method** in the module chooser to bring in a
[working command or callable](import-methods.md) or an
[Eigen solver](library-adapter.md). Use **Experiment** to add an
import directly to a workflow. Imported code is copied into a new
module. Reimport a changed implementation under a new name.

## Try an existing method

For a working example with tests, copy the contribution from a source
checkout. Open the contribution folder, not the module folder, so Studio
can reach the test suite and its data.

```sh
cp -R examples/contributions/decay decay-lab
praxic studio decay-lab --view modules
```

Enter `modules/decay` and choose **Open module**.

1. Select **method** in the interface table. The inspector shows its
   allowed values and flag. The program receives `--method euler` or
   `--method heun`.
2. Choose **Edit**. Add `"description": "Integration scheme."` to the
   declaration JSON and choose **Apply**. Studio validates the whole
   manifest without saving it.
3. **Edit details** changes the name, version, category, description,
   runtime, entry point, helper files and resources. Use **Add field** to
   declare an input, output, parameter or metric, including
   [scientific properties](port-contracts.md).
4. **Validate** checks the declarations and declared files without running
   the module. Use **Manifest JSON** for any other edit, including
   dependencies, Python pins and custom `x-` fields. Changes to names and
   flags require matching code changes.
5. Choose **Save** or press **Ctrl+S**. Undo and redo work across saves.
   If someone else changed `module.json` after you opened it, Studio
   refuses to overwrite it. Copy your edits, choose **Reload** and apply
   them again. Reload open workflows that use the changed module.

## Edit an implementation

After saving the manifest, open **Source** and choose the entry point or
a declared helper. **Check syntax** compiles Python on the Studio server
without executing it. Python files must pass this check before they are
saved. For example, add a comment above `derivative` in `solve.py`, check
it and choose **Save file**. **Tab** inserts four spaces. Use the find
field or the browser's own search.

Source saves are separate from manifest undo. The [source file rules](module-source.md)
cover UTF-8, line endings, the 2 MiB limit, file permissions and revision
checks. Use an external editor for unsupported formats or languages that
need specialized tools.

## Check a result and share the method

Open **Test suite**, enter `checks/suite.json` and choose **Review suite**.
Studio checks the suite, its fixtures and that it targets the open,
saved module. No code runs. Read the inputs and expectations for each
case in **Case JSON**, and review all scripts and fixtures yourself.

Only choose **Run checks** for code you trust. A test program has your
account permissions. Studio runs the suite with the project runtime and
refuses to start if the suite or module changed since you reviewed it.
The time limit includes process startup. When it expires, Studio stops
the whole process group and reports incomplete results. Each case uses
a private, fresh temporary cache. Select a row to compare measured and
expected results. The example checks the Euler output bytes and measures
the error and number of evaluations for Heun. **Save report** writes a
new JSON file inside the project with inputs, digests and evidence. It
never overwrites an existing file. See the [conformance guide](conformance.md)
for tolerances and limitations.

Use **Pack** to review the saved module's files and create an archive
inside the project. The archive contains the manifest, entry point and
declared helpers. Studio refuses to pack if the files changed after the
review. Test fixtures, suites and external dependencies travel separately.
For a group of methods, distribute a [locked catalog](catalog-exchange.md).
To include a workflow, review and explicitly chosen data, use a
[project archive](project-handoff.md).

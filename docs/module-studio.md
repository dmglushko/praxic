# Develop a module in Studio

Create a project with an executable example, edit the interface, test
trusted code and send the declared files to another researcher. Install
[Studio](installation.md) on Linux or WSL first. The same operations work
through the [module commands](modules.md) and [Python API](module-authoring.md).

```sh
praxic-studio --new-module my-filter
praxic-studio --module my-filter
```

The first command creates and opens a small runnable example. The second
reopens it later. From the settings window, use **Workflows** to choose
**New module** or **Open module**. The editor accepts an existing valid
module directory or its `module.json`.

## Try an existing method

For a working example with tests, copy the contribution from a source
checkout. Keep its directory layout so the suite can find the data.

```sh
cp -R examples/contributions/decay decay-lab
praxic-studio --module decay-lab/modules/decay
```

![Module declarations for the decay example with the method parameter selected](images/module.png)

1. Select **method**. The inspector shows its allowed values and flag.
   The program receives `--method euler` or `--method heun`.
2. Select **steps** and choose **Edit**. Describe the parameter as
   “Number of time steps over one second.” Apply to the draft.
3. Choose **Edit details** to change the version, category, runtime or
   entry point. **Runtime** manages helper files, dependencies, Python
   distribution pins and resources. Use **Add field** to declare a port,
   setting or metric, including [scientific properties](port-contracts.md).
4. **Validate** checks declarations without running the module. Use
   **Manifest JSON** for direct edits, including custom `x-` fields.
   Changes to names and flags require corresponding code changes.
5. Save with **Ctrl+S**. Undo and redo work across saves. If someone
   else changed the manifest, keep your edits and reconcile the versions
   before reloading. Reload open workflows that use the changed module.

## Edit an implementation

After saving the manifest, open **Source** and choose the entry point
or a declared helper. **Ctrl+F** finds text. **Check syntax** compiles
Python in memory without executing it. Python files must pass this
check before saving. For example, add a comment above `derivative` in
`solve.py`, check it and save.

![Python editor showing the arguments and derivative function in the decay example](images/source.png)

Source saves are separate from manifest undo. The [source file rules](module-source.md)
cover UTF-8, line endings, the 2 MiB limit, file permissions and revision
checks. Use an external editor for unsupported formats or languages that
need specialized tools.

## Check a result and share the method

Open **Test suite** and choose `decay-lab/checks/suite.json`. Read the
input list and expectations in **Case JSON**. Review all scripts and
fixtures yourself. The time limit applies to this Studio check, including
process startup. Each case uses a private, fresh temporary cache.

Only choose **Run checks** for code you trust. A test program has your
account permissions. Studio compares the reviewed files with the files
seen at launch and refuses to execute a changed suite. Select a row to
compare measured and expected results. The example checks the Euler
output bytes and measures the error and number of evaluations for Heun.
**Save report** writes a new JSON file with inputs, digests and evidence.
See the [conformance guide](conformance.md) for tolerances and limitations.

Use **Pack** to review and export the saved module. The archive contains
the manifest, entry point and declared helpers. Test fixtures, suites
and external dependencies travel separately. For a group of methods,
distribute a [locked catalog](catalog-exchange.md). To include a workflow,
review and explicitly chosen data, use a [project archive](project-handoff.md).

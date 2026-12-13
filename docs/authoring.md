# Edit a v1 workflow in Python

`WorkflowDraft` edits the [workflow document](workflows.md) in memory. It reads
manifests and checks files without importing or executing researcher code.
Only `save()` writes files. Running the workflow is a separate, explicit step.

For a new workspace, copy the `smooth`, `score` and `data` directories from
[examples/modules](../examples/modules) into an existing empty directory
called `workspace`. Leave out the example workflow file.

```python
from praxic.authoring import WorkflowDraft

draft = WorkflowDraft("workspace")
draft.add_input("raw", "data/signal.csv", "table/csv/series")
draft.add_input("clean", draft.root / "data/clean.csv", "table/csv/series")
draft.add_node("smooth", "smooth")
draft.add_node("score", "score")
draft.connect("smooth", "signal", "inputs.raw")
assert "smooth.smoothed" in draft.sources("score", "estimate")
draft.connect("score", "estimate", "smooth.smoothed")
draft.connect("score", "reference", "inputs.clean")
draft.set_setting("smooth", "method", "mean")
draft.set_sweep("smooth", "window", "size", [1, 5, 9])
draft.select("artifacts", "estimate", "smooth.smoothed")
draft.select("metrics", "error", "score.rmse")
assert draft.validate().branches == 3
path = draft.save()

edited = WorkflowDraft.open(path)
edited.set_setting("smooth", "method", "median")
edited.save()
```

## Editing contract

- `WorkflowDraft(root)` targets a new `workflow.json`. `WorkflowDraft.open(path)`
  reads a valid file or a directory's workflow. Inspect `root` and `path` as
  absolute paths, `data` as the JSON dictionary and `modules` as a dictionary
  of loaded modules keyed by node name. Use the methods for edits so the
  module index stays in sync. Existing labels and omitted sections survive.
- `add_node(name, path)` accepts a folder or manifest. `add_input(name, path, kind)`
  takes a file and its declared type. Paths can be relative to the workspace or
  absolute inside it. `remove_node(name)` and `remove_input(name)` reject
  references from other nodes or selected results. They leave files alone.
- `sources(node, port)` lists compatible, cycle-free references.
  `connect(node, port, source)` replaces a single source or appends to a
  multiple input. `bind(node, port, binding)` replaces the whole binding
  with a reference or, for multiple inputs, an ordered nonempty list.
  `disconnect(node, port, source=None)` removes one occurrence or clears the port.
- `set_setting(node, key, value)` checks the manifest setting.
  `set_sweep(node, key, axis, values=None)` accepts a list of choices.
  Omit choices to share an existing axis. To change only one participant in a
  shared sweep, give it a new axis name. `clear_setting(node, key)` removes
  either kind of override. An axis disappears when its last user goes away.
- `set_label(name, value)` sets a shared scalar output. Use `None` to remove it.
- `select(section, alias, ref)` sets or replaces a result in `"artifacts"` or
  `"metrics"`. Pass `None` for the reference to deselect the alias.
- Drafts can lack required bindings, settings or results. `validate()` returns
  a separate checked `Workflow` using the runtime parser. Catch `WorkflowError`
  for invalid edits, incomplete graphs or save conflicts.

## Saving

`save()` revalidates and returns the destination path. Creation fails if the
destination exists. Updates require the exact bytes opened or last saved.
Unchanged documents retain their formatting. Edits write indented JSON in
the original key order and replace the file atomically. Reopen after a conflict.

Draft writers coordinate with a Linux directory lock. Other programs can ignore
that advisory lock and race an update. Revision checks cover the workflow file
only. Reopen after changing module manifests to refresh the editor's port and
setting descriptions.

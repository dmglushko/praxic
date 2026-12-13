# Edit and confirm a local queue

Use `QueueDraft` to edit a [version 1 queue](queue.md) in memory. The example
assumes that `prepare.py` and `fit.py` already exist beside the new queue file.

```python
from praxic.queue_draft import QueueDraft

draft = QueueDraft("queue.json")
draft.set_job({"id": "prepare", "script": "prepare.py"})
draft.set_job({"id": "fit", "script": "fit.py", "depends_on": ["prepare"]})
draft.set_limits(cores=1, gpu_ids=[])
preview = draft.validate()
path = draft.save()
assert not draft.dirty
```

A new draft starts unsaved. Its `path` is absolute and `data` holds the editable
JSON document. Jobs may be incomplete while you edit. `set_job` replaces the
entire job with the same ID in its original position or appends a new job.
`remove_job("prepare")` fails while `fit` depends on it. `set_limits` replaces
the whole limits section. Call it with no arguments to remove that section.

`validate()` returns the same JSON-compatible preview as `plan_queue(path)`.
It checks dependencies, resources and tracked files without writing the queue
or importing or executing job code. Expanded defaults and absolute target
paths stay in the preview. Direct edits to `data` also affect `dirty`.

To [share local resources](queue-resources.md), pass the same
`resource_pool=directory` to `draft.validate` and `run_queue`. The choice
belongs to the local launch and is omitted from the portable queue file.

Use `QueueDraft.open(path)` to edit an existing file. Saving validates again,
then publishes the document atomically. New drafts cannot overwrite existing
files. Editors using this API serialize saves in the same directory and check
the exact bytes last opened or saved. If another editor changed the file,
reopen it and reconcile your edits. The lock is advisory, so other programs
can still race a save.

## Confirm the reviewed plan

After reviewing the preview, pass its `confirmation_sha256` to the runner.
Only run trusted scripts and workflows.

```python
from praxic.queue import run_queue

result = run_queue(path, "results/first", expected_plan=preview["confirmation_sha256"])
```

For the CLI, read `confirmation_sha256` from `praxic queue plan queue.json --json`
and pass that value to `praxic queue run queue.json --out results/first --expect-plan SHA256`.
The runner replans before creating the output directory. A mismatch in the
plan, effective defaults, resource limits or tracked files requires fresh
review. Resume still uses the original `fingerprint` and accepts older status
files. Confirmation cannot detect undeclared inputs or freeze files during a run.

By default, configuration comes from the caller's working directory. If an
editor starts the CLI in the queue file's parent directory, use
`QueueDraft(path, project_directory=True)` or
`QueueDraft.open(path, project_directory=True)` to preview with that directory's
configuration. This leaves the editor's working directory and environment
unchanged. Launch the child with the same environment and the same absolute
plan path used for the preview.

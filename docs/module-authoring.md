# Editing a module manifest

Start a new module with `praxic module init my-module` or
`praxic.modules.init_module("my-module")`. For an existing [module](modules.md),
open its directory or its `module.json` directly.

```python
from praxic.module_draft import ModuleDraft

draft = ModuleDraft.open("my-module")
draft.data["description"] = "Scale the values in a CSV column."
checked = draft.validate()
if draft.dirty:
    draft.save()
```

`draft.root` and `draft.path` are absolute paths to the module directory and
manifest. Open checks the existing manifest and refuses symbolic links.
Edit the mutable `data` dictionary directly to keep declarations in order,
including shorthand ports, omitted fields and custom `x-` keys. For example,
removing a setting's `default` makes it required. Setting it to `None` writes
an explicit JSON null.

Use `draft.replace(data)` to copy a whole JSON object from an editor. It
rejects non-string keys, non-finite numbers and other non-JSON values without
changing the draft. The object can be incomplete. `dirty` compares the current
JSON with the opened or last saved version, including key order and differences
between `true`, `1` and `1.0`.

`validate()` returns a detached `Module` using the same checks as `load_module`,
including declared files and Python syntax in the real directory. It writes
nothing and never imports or runs the researcher's program. Its manifest digest
matches the bytes a successful save would use.

`save()` validates again and returns the manifest path. It locks the directory
for cooperating writers and checks the original bytes even for an unchanged
draft. An unchanged save preserves the original formatting. An edit replaces
only `module.json` atomically, using two-space indentation and keeping its
read, write and execute permissions.

Catch `praxic.modules.ModuleError` and display its `problems` list. If the file
changed on disk, keep the user's edits, reopen the module and reconcile the
changes before saving. The lock cannot coordinate external tools that ignore it.

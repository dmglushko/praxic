# Editing a module source file

`ModuleSource.open(module_path, relative_name)` opens an existing valid module
folder or its `module.json`. Use the exact, case-sensitive POSIX name from
`entry` or `code`, including any subdirectories.

```python
from praxic.module_source import ModuleSource

source = ModuleSource.open("examples/modules/smooth", "series.py")
source.text += "\n# Additional notes\n"
if source.dirty:
    path = source.save()
```

`path` is an absolute `Path`. The mutable `text` string uses LF and omits the
UTF-8 BOM. Saving returns the path, restores the original BOM and LF or CRLF
style, and writes exactly the trailing newlines in the buffer. A file with
no line breaks defaults to LF. An unchanged save checks for conflicts and
leaves the file in place. Opening uses normal module validation. Saving checks
the text format only, so callers should check syntax before saving. Neither
operation imports or runs the program.

The manifest and selected source each have a 2 MiB limit in bytes. Sources
must be UTF-8 without mixed line endings, bare CR, extra leading BOM, binary
controls other than tab and LF, Unicode line and paragraph separators, or
the reserved markers U+FDD0 and U+FDD1. Assign LF text to the buffer. Invalid
edits and conflicts raise `ModuleError` on save and retain the buffer.

Use local Linux filesystems with ordinary Unix permissions. The source and
manifest must be regular files with one link. Directory paths may not cross
symlinks. Changed saves require an owner-writable source owned by the current
user without special mode bits. Atomic replacement preserves owner, group and
permission bits, including executable bits. Extended attributes and custom
ACLs are outside this model.

Saves lock the module directory with the same advisory lock as `ModuleDraft`.
They compare source and manifest bytes, identities and metadata, and recheck
the directory chain before replacing the source. Reopen after a conflict and
merge any edits. Other helpers are outside this revision check. The lock
serializes cooperating writers. An independent process can still race the
final check and rename, so use a trusted directory and avoid simultaneous
edits with tools that ignore the lock.

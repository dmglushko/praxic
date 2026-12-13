# Share a study in Studio

Studio works with local files. The sharing dialogs never import or run
attached code. Use a new destination in an existing folder for each operation.
You can type a path, use Tab to move between controls and press Alt+P to
preview again. Relative destinations are resolved beside the open notebook,
or beside the selected archive when restoring.

## Pack a study

By default **All notes** are selected. To share part of a study, select a
note in the notebook before choosing **Pack study**. You can include just
the note and its references, or add notes linking to it and their references.
For a hypothesis, the latter includes observations that contradict it.
Changing the note selection resets all file checkboxes.

If any notes are left out, Studio marks the archive as a **study excerpt**.
That warning survives restore, merge and further sharing. A current file
check cannot establish that all observations are present. Older notebooks
may lack scope information. See [study exchange](study-exchange.md) for
version compatibility and other selections.

Even with every checkbox clear,
the archive includes the title, notes, links, evidence paths, sizes, recorded
and observed hashes, and source status. Check these for sensitive information.

Select an evidence path and press Space to include its current bytes.
Missing files cannot be included. Review the contents of selected files
separately, especially reports that may contain private paths. Choose
**Preview** after changing the selection. Check the included and omitted
paths and the byte total, then choose **Save archive**.

Studio checks even omitted evidence again when saving. If evidence changes,
preview again. If the open notebook has changed on disk, reload it first.

## Restore an archive

Review the archive path, notes, file list and source status. Verification
checks integrity. Confirm the sender separately. Choose **Parent folder**
or enter the full path of a new directory outside application and Python
search paths. **Restore** writes included files and then `study.json`.
Leave room for a temporary copy of the archive during verification.

Source status describes the sender's files at packing time. Omitted files
will be missing locally. A changed file can still be stale after restore
because the note keeps its original snapshot.

## Merge two notebooks

Choose a second notebook, restoring it first if you received an archive.
Review the IDs unique to each notebook and the identical entries that will
appear once. Conflicts block saving. Resolve them with the author and preview
again. Changes to either notebook invalidate the preview.

**Save merged study** creates a new notebook and leaves both inputs untouched.
Evidence stays where it was. Studio checks relative paths beside the new
notebook after saving. Missing or changed evidence can leave notes stale
even when the [merge](study-merge.md) succeeds.

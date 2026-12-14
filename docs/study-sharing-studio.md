# Share a study in web Studio

Open the [Study tab](study-studio.md). Sharing works on local files and
never executes attached code. Enter paths relative to the project that
Studio opened. Choose new destinations inside that project under existing
folders. The browser does not upload files from your workstation to a
remote server.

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

Even with every checkbox clear, the archive includes the title, notes,
links, evidence paths, sizes, recorded and observed hashes and source
status. Check **Full preview** for sensitive information.

Check each evidence path to include its current bytes. Missing files cannot
be included. Review the selected files separately, especially reports that
may contain private paths. Choose **Preview** after changing the selection
or destination. Check the included and omitted paths and the byte total,
then choose **Save archive**.

Studio checks even omitted evidence again when saving. If evidence changes,
preview again. If the open notebook has changed on disk, reload it first.

## Restore an archive

Choose **Restore archive** and enter the archive and a new folder. Choose
**Preview** and review the notes, file list and source status. Verification
checks integrity. Confirm the sender separately. Keep untrusted files
outside application and Python search paths. **Restore** writes included
files and then `study.json`. Leave room for a temporary copy of the archive
during verification.

Source status describes the sender's files at packing time. Omitted files
will be missing locally. A changed file can still be stale after restore
because the note keeps its original snapshot.

## Merge two notebooks

Choose **Merge** and enter a second notebook, restoring it first if you
received an archive. Choose **Preview** and expand **Full preview** to
review the IDs unique to each notebook and the identical entries that will
appear once. Conflicts block saving. Resolve them with the author and
preview again. Changes to either notebook invalidate the preview.

**Save merged study** creates a new notebook and leaves both inputs untouched.
Evidence stays where it was. Studio checks relative paths beside the new
notebook after saving. Missing or changed evidence can leave notes stale
even when the [merge](study-merge.md) succeeds.

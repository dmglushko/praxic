# Trace observations in web Studio

Run the signal-processing example from a source checkout. Choose a new
directory. The example uses the full runner. [Web Studio](web-studio.md)
ships with it.

```sh
python examples/smoothing_study.py signal
praxic studio signal --view study
```

You can also open a specific notebook with
`praxic-studio --study signal/study.json`.

The example compares mean and median filters on the same samples. It
runs six branches, saves the outputs, draws a figure and checks a
[citation](citations.md). A second run selects the five-sample median
and requires both stages to come from cache. The two runs have separate
reports. The citation refers to branch 3 of the original report.

## Follow the evidence

1. Choose **Check evidence**. Select **median-5** and follow **Contradicts**
   to the original hypothesis. A contradiction stays visible even when
   all the files match their recorded digests.
2. Follow the links in either direction and use **Back to previous note**.
   Search by ID, text or evidence path, or filter by note kind. After a
   check, **Stale notes** shows notes affected by changed files.
3. Choose **Check citation**. Enter `median-5.json` and
   `runs/first/report.json`, then choose **Verify**. Checking the shorter
   `runs/point/report.json` instead will find a different source digest,
   even when the value agrees.
4. In a disposable copy, change `data/signal.csv` and check evidence again.
   The observation and its dependent claim are stale. A note that merely
   mentions the hypothesis in a support or contradiction link does not
   change the hypothesis's own file checks.

Opening a study reads the notebook alone. A check compares local file
bytes at that moment. It does not execute programs or determine whether
a claim is correct. A changed file remains changed until you restore the
original bytes. Append a new note to describe a new outcome.

## Write a note

In **Study**, enter a project-relative notebook path and choose **Open**.
If no notebook exists, give it a title and choose **Create study**. To
start a separate notebook, choose **New study** and a new filename.

Choose **Add note** and give the entry a durable ID, kind and statement.
Use the link lists to record support, contradiction or dependence on earlier
notes. Only dependence propagates staleness. For a saved run, select
`run` and enter the path to its `report.json`. All attachments must live
under the notebook's own folder. **Attach** records the relative path and
hash for review before you choose **Append note**. Run reports may contain
private machine details.

If the notebook changes while you write, **Reload and keep draft** retains
your text and file hashes. It clears links to changed or missing notes.
Review the refreshed targets, link them again as needed and choose a new ID
if yours is already taken. Remove and attach any changed file again after
reviewing its new contents.

To save an observation directly from a Praxic run, open **Review**,
select a branch and metric, then choose **Add note**. Studio proposes
the branch and value and checks the report against the version you
reviewed. Check the wording and attachment before appending. The saved
report contains the run's coverage and may include private paths.

## Work with a colleague

Use **Pack study** to preview a [study archive](study-sharing-studio.md).
The default includes metadata and no evidence files. The example's
`notes.pack` includes the citation alone. A recipient can restore the
notes, read them without executing any modules and see which evidence is
missing. Give the original report only to approved readers. Use
[Merge](study-merge.md) to reconcile independent additions.

For headless use, the [study commands](studies.md) work in both the
full package and standalone Review on Linux.

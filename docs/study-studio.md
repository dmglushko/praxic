# Trace observations in Studio

Start with the included signal-processing example from a source checkout.
Choose a new directory. You need the full runner to execute the example
and the [Studio extra](installation.md) to use the desktop window.

```sh
python examples/smoothing_study.py signal
praxic-studio --study signal/study.json
```

The example compares mean and median filters on the same samples. It
runs six branches, saves the outputs, draws a figure and checks a
[citation](citations.md). A second run selects the five-sample median
and requires both stages to come from cache. The two runs have separate
reports. The citation refers to branch 3 of the original report.

![A median-filter observation, its links and the files behind it](images/study.png)

## Follow the evidence

1. Choose **Check evidence**. Select **median-5** and follow **Contradicts**
   to the original hypothesis. A contradiction stays visible even when
   all the files match their recorded digests.
2. Double-click a related note or press Enter. Use Alt+Left to return.
   Search by ID, text or evidence path with Ctrl+F. Choose **Stale notes**
   to find notes affected by changed files.
3. Choose **Studies**, then **Check citation**. Select `median-5.json`
   and `runs/first/report.json`. Checking the shorter `runs/point/report.json`
   instead will find a different source digest, even when the value agrees.
4. In a disposable copy, change `data/signal.csv` and check evidence again.
   The observation and its dependent claim are stale. A note that merely
   mentions the hypothesis in a support or contradiction link does not
   change the hypothesis's own file checks.

Opening a study reads the notebook alone. A check compares local file
bytes at that moment. It does not execute programs or determine whether
a claim is correct. A changed file remains changed until you restore the
original bytes. Append a new note to describe a new outcome.

## Write a note

Start a study from the settings window under **Workflows**, or from
**Studies** in any notebook. Choose a new JSON file in your project root.
Use **Add note** or Ctrl+N for a question, hypothesis, observation or
claim. Choose an ID that will still make sense to a collaborator.

Use **Link** to record support, contradiction or dependence on earlier
notes. Only dependence propagates staleness. To attach a saved run, select
**Run report** and choose its `report.json`. All files must be below
the notebook's folder. Studio records their relative paths and hashes.

If the notebook changes while you write, **Reload and keep draft** retains
your text, links and file hashes. Review the refreshed targets, remove any
flagged links and choose a new ID if needed. Adding a link again confirms
the current version of its target. A changed file must be reviewed and
attached again before it can replace the original selection.

You can also open a saved workflow's **Results**, select a metric, and
choose **Add to study**. Review the proposed wording and attachment before
appending. The note records the selected output and branch, including
partial coverage. The attached report may contain private machine details.

## Work with a colleague

Use **Share** to preview a [study archive](study-sharing-studio.md). The
default includes metadata and no evidence files. The example's
`notes.pack` includes the citation alone. A recipient can restore the
notes, read them without executing any modules and see which evidence is
missing. Give the original report only to approved readers. Use
[Merge](study-merge.md) to reconcile independent additions.

For headless use, the [study commands](studies.md) work in both the
full package and standalone Review on Linux.

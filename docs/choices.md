# Choice replay and saved decisions

Every `compare()` call that a branch makes is replayed when another branch
takes a different option of it. Praxic checks on each replay that the choice
site still looks the way it did when the branch was scheduled, and saves the
decisions each branch took with its report.

## What a replay checks

A replayed `compare()` must have:

- the same name and the same number of options;
- the same label at the selected index;
- the same ordered list of labels, so an unselected option that was renamed,
  added in place of another, or moved is caught as well;
- the same value behind every label, when the value has a stable typed
  digest (see below).

A mismatch raises `RuntimeError("Non-deterministic compare() replay at step
N: ...")`. The message names the choice and says whether its labels changed,
the value behind the selected label changed, or the value behind one of the
other labels changed. It lists labels but never prints option values.

The same checks apply to sequential runs, parallel runs (`cores=N`), selected
runs (`select=`), lazy runs, choices found while a branch runs (a `compare()`
after a stage-output read), and pool workers.

### Values that are checked

A value digest covers plain data of exact built-in types: `None`, `bool`,
`int`, `float`, `str`, `bytes`, and `tuple`, `list` and `dict` values (with
string keys) built from them. Types are part of the digest, so `1`, `1.0`,
`True` and `"1"` differ, and so do `(1, 2)` and `[1, 2]`. Dictionary key order
does not matter. The digest is a BLAKE3 hash of a typed encoding and is the
same in every process.

Anything else is opaque: subclasses of those types, `Path`, artifacts, pending
lazy outputs, sets, dictionaries with non-string keys, and values nested more
than 32 levels deep or holding more than 100,000 items. Opaque values keep
working as before. They are not checked, and their saved digest is `null`.
Praxic never pickles, calls, converts or resolves an option value to build
a digest, so a pending lazy output is not waited for.

### Values seen during discovery

Parallel, selected and pool runs find their branches with a dry run first.
There, stage outputs are placeholders, so a value computed from one (for
example `str(mesh.path)`) differs when the branch really runs. For a
`compare()` that a dry run reaches after a stage call, discovery records the
labels but no value evidence, and only the labels are checked on replay.
Choices found while a branch really runs are recorded in full.

## Duplicate labels

Labels are the options' `str()`, or the mapping's keys as strings. Two options
with the same label are ambiguous for `select=`, saved reports and comparison,
so `compare()` refuses them:

```text
ValueError: compare('k') has options whose labels are ambiguous: '1' occurs
more than once among ['1', '1']. ...
```

Use a mapping with distinct string keys instead, for example
`compare("k", {"int": 1, "text": "1"})`.

## Saved decisions

`BranchResult.decisions` lists the branch's `compare()` decisions in the order
they were made. `ExperimentReport.save` writes it as the optional branch field
`decisions` in `report.json` (format version 2):

```json
"decisions": [
  {
    "name": "mesh",
    "index": 1,
    "label": "fine",
    "options": 2,
    "labels_digest": "<64 lowercase hex>",
    "value_digest": "<64 lowercase hex>"
  },
  {
    "name": "solver",
    "index": 0,
    "label": "cg",
    "options": 2,
    "labels_digest": "<64 lowercase hex>",
    "value_digest": null
  }
]
```

- `index` is the selected option's position and `options` the number of
  options.
- `labels_digest` covers the ordered list of all labels.
- `value_digest` covers only the selected value, or is `null` when that value
  is opaque. Unselected values are never saved.

`load_run` keeps the field, and saving a loaded run writes it unchanged.
Reports written before the field existed load with `decisions` set to `None`,
and saving them again does not add it. A present field must be well formed
and name the same choices with the same labels as the branch's `choices`,
otherwise `load_run` raises `ValueError`.

`evaluate` reports list the saved branch's decisions followed by the
evaluation's own (`source_branch` first, renamed choices under their new
names). When the saved run has no decisions, the evaluation's branches have
none either. Evaluating a saved evaluation keeps the earlier choices and uses
the next available `source_branch.2`, `source_branch.3`, etc. for the new
source index. The `choice` field of each [evaluation source](verification.md#checking-an-evaluation)
identifies that column.

## Pool logs

Pool workers log each branch path as one entry per choice:
`[name, index, label, options, labels_digest, options_digest, value_digest]`,
where `options_digest` covers every option's value digest in order and any
digest may be `null`. Logs written by earlier versions hold only the first four
fields. Those paths still replay, with only the name, count and selected label
checked.

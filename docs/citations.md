# Cite one saved result

Share one observation while keeping the report private. For example, after saving
the example smoothing workflow in `runs/smooth`, cite the error for branch 1.

```sh
praxic cite create runs/smooth --branch 1 --output rmse --out rmse.json
praxic cite check runs/smooth rmse.json --json
```

Use `--output errors` to cite the returned artifact instead. Creation requires a
new file. Adding `--json` prints the citation itself. Either command accepts a
run directory or its `report.json`. Someone with a copy of the exact report can
check the citation privately. The citation alone cannot establish the match.

```python
from praxic.citations import cite_result, check_citation

item = cite_result("runs/smooth", branch=1, output="rmse")
print(item["result"], item["coverage"])
print(check_citation("runs/smooth", item))
```

Use the saved branch index, even if a selection left gaps. For nested outputs,
pass `output=["summary", "scores", 0]` or repeat
`--output summary --output scores --output 0`. Each field is literal, including
dots. In a map or record, `"0"` is a string key. In a list or tuple, `0` is a
zero-based integer index. Escaped maps and record fields use their logical names.
Artifact metadata and stage traces cannot be traversed.

## What version 1 records

* `praxic_citation` is the integer 1. `report_sha256` hashes every original byte,
  including whitespace and line endings.
* `branch` is the saved index. `choices` contains that branch's labels.
  `output` is an array of string fields and integer indices.
* `result` has `kind: scalar`, a `type` of `int`, `float`, `bool` or `str`, and the
  saved `value`, or `kind: artifact` with `content_id` and `size_bytes`. Keep numeric
  types and signed zero intact. Tools that round large integers or rewrite
  floating-point values can invalidate the citation.
* `coverage` is `full`, `selected`, `limited` or `selected_limited`. Only a report
  with no declared selection or limit and complete branch numbering gets
  `full`. A limit still counts when it exceeds the number of branches saved.
  Coverage describes the supplied report. An omitted or falsified selection
  cannot always be detected.

Creation raises `ValueError` on invalid evidence, including failed branches,
dry runs, recorded workflow drift, missing outputs and unsupported values.
Checking accepts a citation dictionary or JSON file. Read both the status and
coverage. A **verified** result (exit 0) means the exact report and cited fields
agree, even for one observation in a selected run. **Mismatch** (exit 1) means
the reconstructed citation differs. **Incomplete** (exit 3) means the checker
could not resolve the evidence, for example after a branch was removed.
CLI usage or creation errors exit 2.

## Sharing limits

Review the citation before sharing. Choice names, labels, output fields and
string values are public in the file. They must be single tokens of 1 to 256
letters, digits, underscores or characters from `.$+@%-`. Tokens can still
identify people or projects. The digest can link citations to the same report.
No other branch, command, cache location or artifact path is copied.

The checker reads only the supplied JSON files. It never opens an artifact,
checks its availability or content, loads experiment code or consults the cache.
A digest provides no signature or proof of authorship. Anyone who can replace
both files can make a matching pair. Verification says nothing about fresh
execution, statistical significance or scientific validity.

To track a citation in a study, use the ordinary file reference
`--file other rmse.json` on `study add`, relative to the notebook. The study
tracks changes to that file. Use `cite check` separately to compare it with
the report.

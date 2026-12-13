# Export figures with provenance

`export_figure` draws two numeric columns of an [exported table](tables.md)
as an SVG scatter or line plot and records where every marker came from.
`check_figure` later rebuilds the figure from the run and the table and
tells you whether every file still agrees with it. Both functions use only
the Python standard library, evaluate no expressions and never change the
saved run or the table.

A figure is drawn only from a table that verifies against its report. The
exporter reads `report.json`, `table.csv` and the table's `provenance.json`
once each, applies the same checks as `check_table` to those bytes, and
draws from the same bytes it checked. Nothing is fitted, smoothed,
interpolated, filtered or summarized. One marker represents one table row.

## Draw directly from results

For top-level scalar outputs, provide the run and a single new destination.
Praxic creates `table/` and `figure/` together. This example starts from
the [smoothing study](study-studio.md).

```sh
python examples/smoothing_study.py signal
praxic figure export signal/runs/first error-plot --x window --y rmse \
  --series method --style line --x-unit samples --y-unit 'signal units'
praxic figure check signal/runs/first error-plot
```

In Python, call `plot_results(run, destination, x="window", y="rmse",
series="method")`. Supply `expected_report=` with the reviewed SHA-256 to
refuse changes. The extra plot options match `export_figure`. The table
contains the selected columns only. Both provenance files include choice
labels, so read them before sharing. A colleague can run
`praxic-review figure check` with the same arguments on another machine.

## Explore in Studio

Open the workflow, choose **Open saved run** and select a numeric cell
under **Results**. Choose **Figure**, set the axes and group columns and
press **Update plot**. Only complete results can be plotted.

![Selecting the five-sample median on the smoothing plot](images/figure.png)

Click a marker or use the arrow keys to see its exact values. If points
overlap, click again to cycle through them. Press Enter or **Go to result**
to select the original cell. From there you can [cite the result](citations.md)
or [rerun the point](workflow-selection.md). **Save table and figure**
publishes the plotted bytes in a fresh directory after checking the source
report. Units are supplied by the author.

## Use an existing verified table

### Quadrature convergence

The [quadrature example](../examples/quadrature.py) integrates two
functions with the midpoint and Simpson rules at 4, 8, 16 and 32 panels.
Every value below is synthetic and public. From the repository root:

```sh
python examples/quadrature.py --out runs/integrals
mkdir tables figures
printf '%s\n' '{"case": "case", "method": "method", "panels": "panels",
  "evaluations": "evaluations", "absolute_error": "absolute_error"}' > quadrature-columns.json
praxic table export runs/integrals tables/integrals --columns quadrature-columns.json

praxic figure export runs/integrals tables/integrals figures/convergence \
  --x evaluations --y absolute_error --series case --series method \
  --style line --x-scale log --y-scale log --title "Quadrature convergence" \
  --x-label "Integrand evaluations" --x-unit calls \
  --y-label "Absolute error" --y-unit dimensionless
praxic figure check runs/integrals tables/integrals figures/convergence
```

The same in Python:

```python
from praxic.figures import check_figure, export_figure

result = export_figure(
    "runs/integrals", "tables/integrals", "figures/convergence",
    x="evaluations", y="absolute_error", series=["case", "method"],
    style="line", x_scale="log", y_scale="log", title="Quadrature convergence",
    x_label="Integrand evaluations", x_unit="calls",
    y_label="Absolute error", y_unit="dimensionless",
)
print(result["status"], result["figure_sha256"])   # exported ...
print(check_figure("runs/integrals", "tables/integrals", "figures/convergence")["status"])   # verified
```

`figures/convergence/figure.svg` shows four series (`exp, midpoint`,
`exp, simpson`, `x4, midpoint`, `x4, simpson`), each with four markers
joined in order of increasing evaluations, on logarithmic axes. The figure
states what it draws; it does not state a convergence order or any other
conclusion. Read those from the values or with
[`review_protocol`](review-protocol.md).

To trace one marker, open the SVG in a browser and hover over it, or read
its element. `point-5` carries `data-row="5"` and `data-branch="5"` and a
tooltip such as `Row 5, branch 5 (case=exp, method=simpson, panels=8):
evaluations = 9, absolute_error = 2.3262408519464373e-06`. The matching
entry in `figures/convergence/provenance.json` is:

```json
{
  "point": 5, "element": "point-5", "row": 5, "branch": 5,
  "choices": {"case": "exp", "method": "simpson", "panels": "8"},
  "series": 1,
  "x": {"column": "evaluations", "kind": "output", "type": "int", "value": 9, "text": "9"},
  "y": {"column": "absolute_error", "kind": "output", "type": "float",
        "value": 2.3262408519464373e-06, "text": "2.3262408519464373e-06"},
  "series_cells": [{"column": "case", "text": "exp"}, {"column": "method", "text": "simpson"}],
  "position": {"x": 318.36, "y": 338.69}
}
```

`row` is the data row of `table.csv`, `branch` is the saved branch index in
`report.json`, and `value` is the exact JSON value the table exported from
that branch. The table's own `provenance.json` says which output each
column came from (here `absolute_error` is `{"output": ["absolute_error"]}`),
so `report.json` branch 5, output `absolute_error`, holds the same float.

## Declaration

| Argument | CLI | Meaning |
| --- | --- | --- |
| `x`, `y` | `--x`, `--y` | Table column names for the horizontal and vertical axes. Required and different. |
| `series` | `--series`, repeatable | Zero to four column names. Rows with the same cell text in these columns form one series in order of first appearance. Equal labels with conflicting data types are refused. |
| `style` | `--style` | `scatter` (default) draws markers. `line` also joins each series with straight segments in order of increasing x. |
| `x_scale`, `y_scale` | `--x-scale`, `--y-scale` | `linear` (default) or `log` (base 10). |
| `title` | `--title` | Defaults to `<y label> against <x label>`. |
| `x_label`, `y_label` | `--x-label`, `--y-label` | Axis names. Default to the column names. |
| `x_unit`, `y_unit` | `--x-unit`, `--y-unit` | Shown in brackets after the axis name. When absent the figure says so in a note. Units are not inferred. |

Text fields are nonempty strings of at most 200 characters without control
characters. An invalid declaration raises `ValueError` (CLI exit 2). The
normalized declaration, with every field in a fixed order and absent text as
`null`, is stored in `provenance.json`, and `declaration_sha256` is the
SHA-256 of its canonical JSON (sorted keys, no whitespace, UTF-8).

## What is admitted

- The table must verify against the report exactly as
  [`check_table`](tables.md) would: digests, the recorded table declaration,
  the CSV bytes and every provenance field. A contradicted table gives
  status `mismatch`, a table that cannot be rederived gives `incomplete`,
  and nothing is drawn or written in either case.
- `x` and `y` must be table columns whose cells are integers, floats or
  stage timings in every row. Strings (even `"7"`), booleans and artifact
  content IDs are refused. There are no defaults and no dropped rows.
- A log axis needs every value above zero. Zero and negative values are
  listed, not hidden.
- `style="line"` is refused when a series has two rows at the same x, since
  the segment order would be arbitrary. Add series columns that separate
  them or use `scatter`.
- At most 12 series and 10,000 points. Issue lists are capped at 25 entries
  plus a count of the rest.

Plotting retains the original numeric cell text. Axis calculations use
decimal arithmetic and increase precision when the endpoints are close.
If an interval requires over 128 digits of working precision or the
offset reference is too long to print, export returns `incomplete`. Subtract
a documented reference in the source analysis in that case. A column with a single
distinct value is centred on a symmetric labeled span. When tick labels
would need many digits to differ (for example values near 1,000,000 that
differ by 0.000001), they show offsets from a stated reference and a note
under the plot names it. Points with exactly equal coordinates are all drawn
and a note says how many share a position.

## Output

The destination is a new directory with exactly two files.

`figure.svg` is a UTF-8 SVG with `\n` line endings, 960 units wide, with a
dark background. It contains no scripts, styles, links, images, fonts or
other external references; the only URI is the SVG namespace name. The root
has `role="img"` and is labelled by a `<title>` (the figure title) and a
`<desc>` that states the plot type, the columns, the number of points and
series, the value ranges and the full table and report SHA-256 digests.
Each marker is a `<g id="point-N" data-row data-branch transform="translate(x y)">`
with a `<title>` tooltip giving the row, branch, choices and the exact cell
text. Series differ by color, marker shape and, for lines, dash pattern, so
they remain distinguishable without color. Every legend entry shows its
series label and number of points.

`provenance.json`:

```json
{
  "format": "praxic-figure-provenance",
  "version": 1,
  "transformation": {
    "name": "praxic.figures.export_figure", "version": 1,
    "declaration": {"x": "evaluations", "y": "absolute_error", "series": ["case", "method"],
                    "style": "line", "x_scale": "log", "y_scale": "log", "title": "Quadrature convergence",
                    "x_label": "Integrand evaluations", "y_label": "Absolute error",
                    "x_unit": "calls", "y_unit": "dimensionless"},
    "declaration_sha256": "<64 hex digits>"
  },
  "source": {"file": "report.json", "sha256": "<64 hex digits>", "format_version": 2, "branch_count": 16},
  "table": {
    "file": "table.csv", "sha256": "<64 hex digits>",
    "provenance_file": "provenance.json", "provenance_sha256": "<64 hex digits>",
    "transformation": {"name": "praxic.tables.export_table", "version": 1},
    "declaration_sha256": "<64 hex digits>", "rows": 16,
    "columns": ["case", "method", "panels", "evaluations", "absolute_error"]
  },
  "figure": {
    "file": "figure.svg", "sha256": "<64 hex digits>", "media_type": "image/svg+xml",
    "width": 960, "height": 608, "style": "line", "title": "Quadrature convergence",
    "plot_area": {"left": 72, "top": 92, "right": 696, "bottom": 508},
    "axes": {
      "x": {"column": "evaluations", "label": "Integrand evaluations", "unit": "calls", "scale": "log",
            "domain": ["0.556...", "1.564..."],
            "ticks": [{"value": "5", "label": "5", "position": 160.35}, "..."], "note": null},
      "y": {"...": "..."}
    },
    "series": [{"series": 0, "label": "exp, midpoint", "key": {"case": "exp", "method": "midpoint"},
                "points": [0, 1, 2, 3], "color": "#56b4e9", "marker": "circle", "dash": null}, "..."],
    "notes": ["Straight segments join each series in increasing x order. Nothing is fitted or smoothed."]
  },
  "points": ["one entry per marker, as in the walkthrough"],
  "coincident": []
}
```

- `source` repeats the table provenance's report record. `table` records the
  digests of both table files and the table transformation the figure relied
  on. No paths are stored, so the run, the table and the figure can be moved
  independently.
- `axes.*.domain` is the plotted range in plot coordinates: data units for a
  linear axis and base-10 logarithms for a log axis, as exact decimal
  strings. `ticks` give each tick's exact data value, its label and its
  position in SVG units. `note` explains offset labels.
- `points[i]` describes marker `point-i`. `x` and `y` copy the table
  provenance cell evidence (for timings this includes the stage step,
  status and measurement ID) and add the CSV `text`. `position` is the
  marker centre in SVG units, rounded to 0.01.
- `coincident` lists groups of point numbers with exactly equal values.

## Results

`export_figure(run, table_dir, destination, *, x, y, series=None,
style="scatter", x_scale="linear", y_scale="linear", title=None,
x_label=None, y_label=None, x_unit=None, y_unit=None)`:

- `run` is the saved run directory or its `report.json`; `table_dir` holds
  `table.csv` and `provenance.json` from `export_table`.
- `destination` must not exist, its parent must be an existing directory,
  and it must lie outside both the run and the table directories. Parent
  directories are not created. Publishing is all or nothing, as for tables.

```json
{"format": "praxic-figure-export", "version": 1, "status": "exported",
 "mismatches": [], "issues": [], "destination": "figures/convergence",
 "source_sha256": "...", "table_sha256": "...", "table_provenance_sha256": "...",
 "figure_sha256": "...", "provenance_sha256": "...", "declaration_sha256": "...",
 "declaration": {"x": "evaluations", "...": "..."}, "points": 16, "series": 4}
```

| Status | CLI exit | Meaning |
| --- | --- | --- |
| `exported` | 0 | Both files were published. |
| `mismatch` | 1 | The table contradicts the report. `mismatches` says how. Nothing was written. |
| `incomplete` | 3 | The table could not be rederived, or the declared columns cannot be drawn honestly. `issues` says why. Nothing was written. |

An invalid declaration or destination raises `ValueError`, an existing
destination `FileExistsError`, an unreadable report or table file `OSError`
and a non-path argument `TypeError` (CLI exit 2).

`check_figure(run, table_dir, destination, *, declaration=None)` reads the
report, both table files and both figure files once each, and writes
nothing. It compares:

- the SHA-256 of all four input files with the digests recorded in the
  figure provenance;
- the recorded declaration with its `declaration_sha256`, and with
  `declaration` when you pass the keyword arguments you expect;
- the table against the report, as `check_table` does;
- the rederived SVG bytes with `figure.svg` and every field of the
  rederived provenance with `provenance.json`.

```json
{"format": "praxic-figure-check", "version": 1, "status": "verified",
 "mismatches": [], "issues": [],
 "source_sha256": "...", "table_sha256": "...", "table_provenance_sha256": "...",
 "figure_sha256": "...", "provenance_sha256": "...",
 "claimed": {"source_sha256": "...", "table_sha256": "...", "table_provenance_sha256": "...",
             "figure_sha256": "...", "declaration_sha256": "..."},
 "declaration_sha256": "...", "points": 16}
```

| Status | CLI exit | Meaning |
| --- | --- | --- |
| `verified` | 0 | Every digest, the SVG bytes and every provenance field match what the run, the table and the recorded declaration produce. |
| `mismatch` | 1 | At least one comparison failed. Provenance differences are listed by JSON path, up to 20. |
| `incomplete` | 3 | Nothing contradicts the claims, but a file is missing, `provenance.json` is not strict JSON (duplicate keys, `NaN`, overflowing numbers), has another format, version or transformation or unknown fields, or the figure cannot be rederived. |

## Identity and its limits

- **Digests are not signatures.** As with tables, `check_figure` detects
  accidental and partial edits relative to the digests stored next to the
  files. Someone who replaces the report, the table and the figure together
  produces a set that verifies. Record `figure_sha256`, `provenance_sha256`
  or `source_sha256` somewhere the other party cannot change.
- **The report is trusted as written.** The figure inherits every limit
  listed for [tables](tables.md#identity-and-its-limits).
- **Verification compares file bytes and provenance.** The SVG names common fonts but embeds
  none, so different viewers may render text slightly differently. Layout
  uses a fixed estimate of text width. Very long labels are shortened with
  an ellipsis in the drawing and kept whole in tooltips and provenance. Colliding
  legend labels receive distinct series numbers.
- **Positions are deterministic.** Coordinates are computed with decimal
  arithmetic, including correctly rounded logarithms, so the same table and
  declaration give the same bytes on every platform and Python version that
  implements the `decimal` module as specified. The transformation version
  changes whenever the drawing changes.
- **Drawing is not analysis.** Line segments show the order of the observed
  points, not a model between them. The figure makes no claim about rates,
  trends or significance.

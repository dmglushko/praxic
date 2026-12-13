import argparse
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from hashlib import sha256
from pathlib import Path

import pytest

from praxic import figure_cli
from praxic.figures import FIGURE_FILE, PROVENANCE_FILE, check_figure, export_figure
from praxic.tables import export_table

ROOT = Path(__file__).resolve().parents[1]
SVG = "{http://www.w3.org/2000/svg}"
QUADRATURE = {k: k for k in ("case", "method", "panels", "evaluations", "absolute_error")}
CONVERGENCE = {
    "x": "evaluations", "y": "absolute_error", "series": ["case", "method"], "style": "line",
    "x_scale": "log", "y_scale": "log", "title": "Quadrature convergence", "x_label": "Integrand evaluations",
    "x_unit": "calls", "y_label": "Absolute error", "y_unit": "dimensionless",
}


def jsonable(result):
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def figure(run, table, dest, **kw):
    return jsonable(export_figure(run, table, dest, **kw))


def check(run, table, dest, **kw):
    return jsonable(check_figure(run, table, dest, **kw))


def strict(path):
    def unique(pairs):
        assert len(dict(pairs)) == len(pairs)
        return dict(pairs)
    return json.loads(path.read_bytes(), object_pairs_hook=unique,
                      parse_constant=lambda token: pytest.fail(f"non-finite JSON number {token}"))


def save(run, rows):
    """A complete saved run whose branch outputs are `rows` (one dict per branch)."""
    branches = [{
        "index": i, "choices": {"row": str(i)}, "choice_values": {"row": i}, "wall_time_s": 0.0,
        "error": None, "stages": [], "outputs": outputs,
    } for i, outputs in enumerate(rows)]
    report = {
        "saved_run": True, "format_version": 2, "dry_run": False, "total_wall_time_s": 0.0,
        "cache_hits": 0, "reused": 0, "cache_misses": 0, "cache_root": None, "warnings": [],
        "branch_count": len(branches), "branches": branches,
    }
    run.mkdir()
    (run / "report.json").write_text(json.dumps(report, indent=2))
    return run


def synthetic(tmp_path, rows, columns=None, name="run"):
    run = save(tmp_path / name, rows)
    table = tmp_path / f"{name}-table"
    columns = columns or {key: key for key in rows[0]}
    assert export_table(run, table, columns=columns)["status"] == "exported"
    return run, table


def elements(path):
    root = ET.fromstring(path.read_bytes())
    return root, {el.get("id"): el for el in root.iter() if el.get("id", "").startswith("point-")}


@pytest.fixture(scope="module")
def quadrature(tmp_path_factory):
    base = tmp_path_factory.mktemp("quad")
    run = base / "integrals"
    subprocess.run([sys.executable, ROOT / "examples" / "quadrature.py", "--out", run], check=True,
                   capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, cwd=base)
    table = base / "table"
    assert export_table(run, table, columns=QUADRATURE)["status"] == "exported"
    return run, table


# ---------------------------------------------------------------------------- the quadrature walkthrough


def test_quadrature_figure_traces_every_point(quadrature, tmp_path):
    run, table = quadrature
    dest = tmp_path / "fig"
    result = figure(run, table, dest, **CONVERGENCE)
    assert result["status"] == "exported" and result["issues"] == [] and result["mismatches"] == []
    assert sorted(os.listdir(dest)) == [FIGURE_FILE, PROVENANCE_FILE]
    assert sorted(os.listdir(tmp_path)) == ["fig"]
    svg, prov_raw = (dest / FIGURE_FILE).read_bytes(), (dest / PROVENANCE_FILE).read_bytes()
    assert result["figure_sha256"] == sha256(svg).hexdigest()
    assert result["provenance_sha256"] == sha256(prov_raw).hexdigest()
    assert result["source_sha256"] == sha256((run / "report.json").read_bytes()).hexdigest()
    assert result["table_sha256"] == sha256((table / "table.csv").read_bytes()).hexdigest()
    assert result["points"] == 16 and result["series"] == 4

    provenance = strict(dest / PROVENANCE_FILE)
    assert provenance["transformation"]["declaration"] == {**CONVERGENCE}
    assert provenance["figure"]["sha256"] == result["figure_sha256"]
    assert provenance["table"]["sha256"] == result["table_sha256"]
    assert provenance["table"]["provenance_sha256"] == sha256((table / "provenance.json").read_bytes()).hexdigest()
    assert provenance["source"]["sha256"] == result["source_sha256"]
    assert [s["label"] for s in provenance["figure"]["series"]] == [
        "exp, midpoint", "exp, simpson", "x4, midpoint", "x4, simpson"]
    assert len({(s["color"], s["marker"], s["dash"]) for s in provenance["figure"]["series"]}) == 4

    report = json.loads((run / "report.json").read_text())
    root, marks = elements(dest / FIGURE_FILE)
    assert len(marks) == 16
    for point in provenance["points"]:
        branch = next(b for b in report["branches"] if b["index"] == point["branch"])
        # The plotted values are the saved outputs, bit for bit, and the text is the table cell.
        assert point["x"]["value"] == branch["outputs"]["evaluations"]
        assert point["y"]["value"] == branch["outputs"]["absolute_error"]
        assert type(point["y"]["value"]) is float and point["y"]["text"] == repr(branch["outputs"]["absolute_error"])
        assert point["choices"] == branch["choices"]
        mark = marks[point["element"]]
        assert mark.get("data-branch") == str(point["branch"]) and mark.get("data-row") == str(point["row"])
        x, y = map(float, re.fullmatch(r"translate\((\S+) (\S+)\)", mark.get("transform")).groups())
        assert (x, y) == (point["position"]["x"], point["position"]["y"])
        assert f"branch {point['branch']}" in mark.find(f"{SVG}title").text

    # Larger errors sit higher: the y axis is not inverted or reordered.
    by_error = sorted(provenance["points"], key=lambda p: p["y"]["value"])
    assert [p["position"]["y"] for p in by_error] == sorted((p["position"]["y"] for p in by_error), reverse=True)
    assert check(run, table, dest)["status"] == "verified"
    assert check(run, table, dest, declaration=CONVERGENCE)["status"] == "verified"


def test_svg_is_self_contained_and_accessible(quadrature, tmp_path):
    run, table = quadrature
    figure(run, table, tmp_path / "fig", **CONVERGENCE)
    raw = (tmp_path / "fig" / FIGURE_FILE).read_bytes()
    text = raw.decode("utf-8")
    for forbidden in ("<script", "href", "url(", "@import", "<style", "foreignObject", "<image", "http://w"):
        if forbidden == "http://w":
            assert text.count("http://") == 1  # only the SVG namespace name
        else:
            assert forbidden not in text
    assert not re.search(r"\son[a-z]+=", text)
    assert "\u2014" not in text
    root = ET.fromstring(raw)
    assert root.get("role") == "img" and root.get("aria-labelledby") == "figure-title figure-desc"
    assert root.find(f"{SVG}title").text == "Quadrature convergence"
    desc = root.find(f"{SVG}desc").text
    assert "16 points in 4 series" in desc and "Table SHA-256" in desc
    labels = [el.text for el in root.iter(f"{SVG}text")]
    assert "Integrand evaluations (calls), log scale" in labels
    assert "Absolute error (dimensionless), log scale" in labels
    assert "exp, midpoint (4)" in labels and "case, method" in labels
    assert any(label and "Nothing is fitted or smoothed" in label for label in labels)


def test_export_is_deterministic_and_moves_freely(quadrature, tmp_path):
    run, table = quadrature
    a = figure(run, table, tmp_path / "a", **CONVERGENCE)
    b = figure(run, table, tmp_path / "b", **CONVERGENCE)
    assert a["figure_sha256"] == b["figure_sha256"] and a["provenance_sha256"] == b["provenance_sha256"]
    moved = tmp_path / "elsewhere"
    moved.mkdir()
    os.rename(tmp_path / "a", moved / "figure")
    copy = tmp_path / "copy"
    copy.mkdir()
    for name in ("table.csv", "provenance.json"):
        (copy / name).write_bytes((table / name).read_bytes())
    assert check(run / "report.json", copy, moved / "figure")["status"] == "verified"


def test_scatter_defaults_without_units(quadrature, tmp_path):
    run, table = quadrature
    result = figure(run, table, tmp_path / "fig", x="panels", y="evaluations")
    assert result["status"] == "exported" and result["series"] == 1
    provenance = strict(tmp_path / "fig" / PROVENANCE_FILE)
    notes = provenance["figure"]["notes"]
    assert "Units not declared for panels and evaluations." in notes
    # Every panel count is shared by four rows; two of each pair coincide exactly.
    assert provenance["coincident"] and all(len(group) >= 2 for group in provenance["coincident"])
    assert any("share exact coordinates" in note for note in notes)
    assert provenance["figure"]["axes"]["x"]["unit"] is None
    assert check(run, table, tmp_path / "fig")["status"] == "verified"


# ---------------------------------------------------------------------------- tampering and altered evidence


def test_tampered_figure_files_are_detected(quadrature, tmp_path):
    run, table = quadrature
    dest = tmp_path / "fig"
    figure(run, table, dest, **CONVERGENCE)
    svg_path, prov_path = dest / FIGURE_FILE, dest / PROVENANCE_FILE
    svg, prov = svg_path.read_bytes(), prov_path.read_bytes()

    svg_path.write_bytes(svg.replace(b'fill="#56b4e9"', b'fill="#e69f00"', 1))
    result = check(run, table, dest)
    assert result["status"] == "mismatch"
    assert "figure.svg SHA-256 differs from the figure provenance claim" in result["mismatches"]
    assert "figure.svg differs from the figure rederived from the table" in result["mismatches"]
    svg_path.write_bytes(svg)

    data = json.loads(prov)
    data["points"][3]["y"]["value"] *= 2
    prov_path.write_text(json.dumps(data, indent=2))
    result = check(run, table, dest)
    assert result["status"] == "mismatch"
    assert result["mismatches"] == ["provenance.points[3].y.value differs from the rederived value"]

    data = json.loads(prov)
    data["points"][0]["branch"] = 5
    prov_path.write_text(json.dumps(data))
    assert check(run, table, dest)["mismatches"] == ["provenance.points[0].branch differs from the rederived value"]

    data = json.loads(prov)
    data["transformation"]["declaration"]["y_unit"] = "metres"
    prov_path.write_text(json.dumps(data))
    result = check(run, table, dest)
    assert result["status"] == "mismatch"
    assert "recorded figure declaration differs from its recorded SHA-256" in result["mismatches"]
    assert "figure.svg differs from the figure rederived from the table" in result["mismatches"]

    prov_path.write_bytes(prov)
    result = check(run, table, dest, declaration={**CONVERGENCE, "style": "scatter"})
    assert result["mismatches"] == ["recorded figure declaration differs from the expected declaration"]
    assert check(run, table, dest)["status"] == "verified"


@pytest.mark.parametrize("raw, reason", [
    (b'{"format": "praxic-figure-provenance", "format": "x"}', "duplicate JSON key"),
    (b'{"format": NaN}', "invalid JSON number NaN"),
    (b'{"format": 1e999}', "invalid JSON number 1e999"),
    (b"\xff", "codec"),
    (b'{"format": "praxic-figure-provenance", "version": 2}', "unsupported version"),
    (b'{"format": "praxic-figure-provenance", "version": true}', "unsupported version"),
])
def test_figure_provenance_must_be_strict_json(quadrature, tmp_path, raw, reason):
    run, table = quadrature
    dest = tmp_path / "fig"
    figure(run, table, dest, **CONVERGENCE)
    (dest / PROVENANCE_FILE).write_bytes(raw)
    result = check(run, table, dest)
    assert result["status"] == "incomplete" and result["mismatches"] == []
    assert len(result["issues"]) == 1 and reason in result["issues"][0]


def test_unknown_and_unnormalized_provenance_fields(quadrature, tmp_path):
    run, table = quadrature
    dest = tmp_path / "fig"
    figure(run, table, dest, **CONVERGENCE)
    prov_path = dest / PROVENANCE_FILE
    data = json.loads(prov_path.read_bytes())
    for change, reason in (
        (lambda d: d.update(signed=True), "unknown field(s) signed"),
        (lambda d: d["transformation"].update(version=2), "unsupported transformation version"),
        (lambda d: d["transformation"]["declaration"].update(series="case"), "not in normalized form"),
        (lambda d: d["transformation"]["declaration"].pop("title"), "every figure field"),
    ):
        altered = json.loads(json.dumps(data))
        change(altered)
        prov_path.write_text(json.dumps(altered))
        result = check(run, table, dest)
        assert result["status"] == "incomplete" and reason in result["issues"][0], result


def test_altered_table_or_report_is_refused(quadrature, tmp_path):
    run, table = quadrature
    dest = tmp_path / "fig"
    figure(run, table, dest, **CONVERGENCE)

    tampered = tmp_path / "tampered"
    tampered.mkdir()
    csv_bytes = (table / "table.csv").read_bytes()
    (tampered / "table.csv").write_bytes(csv_bytes.replace(b"exp,midpoint,4,4,", b"exp,midpoint,4,40,", 1))
    (tampered / "provenance.json").write_bytes((table / "provenance.json").read_bytes())
    assert (tampered / "table.csv").read_bytes() != csv_bytes

    result = figure(run, tampered, tmp_path / "new", **CONVERGENCE)
    assert result["status"] == "mismatch" and not (tmp_path / "new").exists()
    assert "table.csv SHA-256 differs from the table provenance claim" in result["mismatches"]
    assert result["figure_sha256"] is None and result["destination"] is None

    result = check(run, tampered, dest)
    assert result["status"] == "mismatch"
    assert "table table.csv SHA-256 differs from the figure provenance claim" in result["mismatches"]

    report = tmp_path / "report-run"
    report.mkdir()
    data = json.loads((run / "report.json").read_text())
    data["branches"][0]["outputs"]["absolute_error"] /= 2
    (report / "report.json").write_text(json.dumps(data))
    result = check(report, table, dest)
    assert result["status"] == "mismatch"
    assert "report.json SHA-256 differs from the figure provenance claim" in result["mismatches"]
    assert "report.json SHA-256 differs from the table provenance claim" in result["mismatches"]
    assert result["points"] is None  # nothing was drawn from contradicted evidence

    data["branches"][0]["error"] = "failed"
    (report / "report.json").write_text(json.dumps(data))
    result = figure(report, table, tmp_path / "new", **CONVERGENCE)
    assert result["status"] == "mismatch" and any("failed" in issue for issue in result["issues"])
    assert not (tmp_path / "new").exists()


def test_missing_files_are_incomplete(quadrature, tmp_path):
    run, table = quadrature
    dest = tmp_path / "fig"
    figure(run, table, dest, **CONVERGENCE)
    (dest / FIGURE_FILE).unlink()
    result = check(run, table, dest)
    assert result["status"] == "incomplete" and result["figure_sha256"] is None
    assert result["issues"][0].startswith("cannot read figure.svg")
    result = check(run, tmp_path / "nowhere", tmp_path / "nothing")
    assert result["status"] == "incomplete" and len(result["issues"]) == 4
    with pytest.raises(FileNotFoundError):
        export_figure(run, tmp_path / "nowhere", tmp_path / "new", x="panels", y="evaluations")
    assert not (tmp_path / "new").exists()


# ---------------------------------------------------------------------------- declarations and destinations


@pytest.mark.parametrize("kw, message", [
    ({"x": "a", "y": "a"}, "different columns"),
    ({"x": "", "y": "b"}, "x must be"),
    ({"x": "a", "y": "b", "series": ["c", "c"]}, "repeats"),
    ({"x": "a", "y": "b", "series": 3}, "series must be"),
    ({"x": "a", "y": "b", "style": "smooth"}, "style must be"),
    ({"x": "a", "y": "b", "x_scale": "symlog"}, "x_scale must be"),
    ({"x": "a", "y": "b", "title": "two\nlines"}, "title must be"),
    ({"x": "a", "y": "b", "y_unit": "x" * 201}, "y_unit must be"),
    ({"x": "a", "y": "b", "series": ["c", "d", "e", "f", "g"]}, "at most 4"),
])
def test_invalid_declarations_raise(tmp_path, kw, message):
    with pytest.raises(ValueError, match=message):
        export_figure(tmp_path, tmp_path, tmp_path / "new", **kw)
    with pytest.raises(ValueError, match="unknown figure field"):
        check_figure(tmp_path, tmp_path, tmp_path / "new", declaration={"x": "a", "y": "b", "colour": "red"})


def test_destination_rules(quadrature, tmp_path):
    run, table = quadrature
    (tmp_path / "taken").mkdir()
    with pytest.raises(FileExistsError):
        export_figure(run, table, tmp_path / "taken", x="panels", y="evaluations")
    with pytest.raises(ValueError, match="outside"):
        export_figure(run, table, table / "fig", x="panels", y="evaluations")
    with pytest.raises(ValueError, match="outside"):
        export_figure(run, table, run / "fig", x="panels", y="evaluations")
    with pytest.raises(ValueError, match="existing directory"):
        export_figure(run, table, tmp_path / "a" / "b", x="panels", y="evaluations")
    with pytest.raises(TypeError):
        export_figure(run, table, 3, x="panels", y="evaluations")
    assert sorted(os.listdir(tmp_path)) == ["taken"]
    assert sorted(os.listdir(table)) == ["provenance.json", "table.csv"]


# ---------------------------------------------------------------------------- honest refusals


def test_non_numeric_and_ambiguous_inputs_are_incomplete(quadrature, tmp_path):
    run, table = quadrature
    cases = [
        ({"x": "panels", "y": "method"}, "is a str ('midpoint'), not a number"),
        ({"x": "panels", "y": "missing"}, "y column 'missing' is not in the table"),
        ({"x": "panels", "y": "evaluations", "style": "line"}, "would be ambiguous"),
        ({"x": "panels", "y": "evaluations", "style": "line", "series": "case"}, "would be ambiguous"),
        ({"x": "panels", "y": "evaluations", "series": ["absolute_error"]}, "a readable legend holds at most 12"),
    ]
    for kw, issue in cases:
        result = figure(run, table, tmp_path / "fig", **kw)
        assert result["status"] == "incomplete" and result["mismatches"] == []
        assert any(issue in text for text in result["issues"]), (kw, result["issues"])
        assert result["destination"] is None and not (tmp_path / "fig").exists()


def test_strings_that_look_numeric_and_booleans_are_not_converted(tmp_path):
    run, table = synthetic(tmp_path, [{"a": "7", "b": True, "c": 1}, {"a": "8", "b": False, "c": 2}])
    result = figure(run, table, tmp_path / "fig", x="a", y="c")
    assert result["status"] == "incomplete" and "is a str ('7'), not a number" in result["issues"][0]
    result = figure(run, table, tmp_path / "fig", x="c", y="b")
    assert "is a bool ('true'), not a number" in result["issues"][0]


def test_log_scale_refuses_zero_and_negative_values(tmp_path):
    run, table = synthetic(tmp_path, [{"x": 1, "y": 0.0}, {"x": 2, "y": -1e-9}, {"x": 3, "y": 1.0}])
    result = figure(run, table, tmp_path / "fig", x="x", y="y", y_scale="log")
    assert result["status"] == "incomplete"
    assert result["issues"] == [
        "row 0 (branch 0): column 'y' is 0.0; a log scale needs values above zero",
        "row 1 (branch 1): column 'y' is -1e-09; a log scale needs values above zero",
    ]
    assert figure(run, table, tmp_path / "fig", x="x", y="y")["status"] == "exported"


def test_artifact_columns_are_not_plotted(tmp_path):
    cid = "ab" * 32
    run = save(tmp_path / "run", [{"x": 1, "mesh": {"$artifact": {"content_id": cid, "path": "mesh.bin", "size_bytes": 3}}}])
    table = tmp_path / "table"
    result = export_table(run, table, columns={"x": "x", "mesh": {"artifact": "mesh"}})
    assert result["status"] == "exported", result
    result = figure(run, table, tmp_path / "fig", x="x", y="mesh")
    assert result["status"] == "incomplete" and "artifact content ID, not a number" in result["issues"][0]


def test_issue_lists_are_capped(tmp_path):
    run, table = synthetic(tmp_path, [{"x": i, "y": "text"} for i in range(40)])
    result = figure(run, table, tmp_path / "fig", x="x", y="y")
    assert len(result["issues"]) == 26 and result["issues"][-1] == "and 15 more issue(s) of the same kinds"


# ---------------------------------------------------------------------------- narrow, single and extreme data


def axes(dest):
    return strict(dest / PROVENANCE_FILE)["figure"]["axes"]


def exported(run, table, dest, **kw):
    result = figure(run, table, dest, **kw)
    assert result["status"] == "exported", result
    ET.fromstring((dest / FIGURE_FILE).read_bytes())  # well formed
    assert check(run, table, dest)["status"] == "verified"
    return strict(dest / PROVENANCE_FILE)


def test_single_value_figure(tmp_path):
    run, table = synthetic(tmp_path, [{"x": 3, "y": 0.25}])
    for scale in ("linear", "log"):
        provenance = exported(run, table, tmp_path / scale, x="x", y="y", x_scale=scale, y_scale=scale,
                              style="line")
        (point,) = provenance["points"]
        area = provenance["figure"]["plot_area"]
        assert point["x"] == {"column": "x", "kind": "output", "type": "int", "value": 3, "text": "3"}
        assert point["y"]["value"] == 0.25 and point["y"]["type"] == "float"
        # A lone value sits in the middle of a labeled span instead of collapsing the axis.
        assert point["position"] == {"x": (area["left"] + area["right"]) / 2, "y": (area["top"] + area["bottom"]) / 2}
        for axis in provenance["figure"]["axes"].values():
            assert len(axis["ticks"]) >= 2
            assert len({t["label"] for t in axis["ticks"]}) == len(axis["ticks"])
    assert [t["label"] for t in axes(tmp_path / "linear")["x"]["ticks"]] == ["2.8", "3.0", "3.2"]
    svg = (tmp_path / "linear" / FIGURE_FILE).read_text()
    assert "1 point from table.csv" in svg and "1 point in 1 series" in svg


def test_zero_and_negative_values_on_linear_axes(tmp_path):
    run, table = synthetic(tmp_path, [{"x": 0, "y": -0.0}, {"x": 0, "y": -2.5}])
    provenance = exported(run, table, tmp_path / "fig", x="x", y="y")
    labels = [t["label"] for t in provenance["figure"]["axes"]["y"]["ticks"]]
    assert labels == ["−2", "−1", "0"]
    assert [t["label"] for t in provenance["figure"]["axes"]["x"]["ticks"]][0].startswith("−")
    assert provenance["points"][0]["y"]["value"] == 0.0


def test_narrow_values_use_offset_labels(tmp_path):
    rows = [{"x": i, "y": 1_000_000 + i * 1e-6} for i in range(4)]
    run, table = synthetic(tmp_path, rows)
    provenance = exported(run, table, tmp_path / "fig", x="x", y="y")
    y = provenance["figure"]["axes"]["y"]
    labels = [t["label"] for t in y["ticks"]]
    assert len(set(labels)) == len(labels) >= 3 and all(label.startswith("+") for label in labels)
    assert y["note"].startswith("y tick labels are offsets from 1000000")
    assert y["note"] in provenance["figure"]["notes"]
    positions = [p["position"]["y"] for p in provenance["points"]]
    assert positions == sorted(positions, reverse=True) and len(set(positions)) == 4


@pytest.mark.parametrize("values", [
    [1e-300, 1e300], [-1.7976931348623157e308, 1.7976931348623157e308], [5e-324, 1e-323, 1.5e-323],
])
def test_extreme_floats_on_linear_axes(tmp_path, values):
    run, table = synthetic(tmp_path, [{"x": i, "y": v} for i, v in enumerate(values)])
    provenance = exported(run, table, tmp_path / "fig", x="x", y="y")
    ticks = provenance["figure"]["axes"]["y"]["ticks"]
    assert len(ticks) >= 2 and len({t["label"] for t in ticks}) == len(ticks)
    area = provenance["figure"]["plot_area"]
    for point in provenance["points"]:
        assert area["top"] <= point["position"]["y"] <= area["bottom"]
    assert [p["y"]["value"] for p in provenance["points"]] == values


def test_extreme_floats_and_huge_integers_on_log_axes(tmp_path):
    rows = [{"x": 10**40, "y": 1e-300}, {"x": 10**400, "y": 1e300}, {"x": 7, "y": 2.5e-17}]
    run, table = synthetic(tmp_path, rows)
    provenance = exported(run, table, tmp_path / "fig", x="x", y="y", x_scale="log", y_scale="log")
    for axis in provenance["figure"]["axes"].values():
        assert 2 <= len(axis["ticks"]) <= 8
        assert all(t["label"].startswith("10") for t in axis["ticks"])
    assert provenance["points"][1]["x"]["value"] == 10**400  # exact, never rounded through a float
    assert provenance["points"][1]["x"]["text"] == str(10**400)


def test_narrow_log_axis_still_has_ticks(tmp_path):
    run, table = synthetic(tmp_path, [{"x": 1.0001, "y": 1}, {"x": 1.0002, "y": 2}, {"x": 1.0004, "y": 3}])
    provenance = exported(run, table, tmp_path / "fig", x="x", y="y", x_scale="log")
    labels = [t["label"] for t in provenance["figure"]["axes"]["x"]["ticks"]]
    assert len(labels) >= 2 and len(set(labels)) == len(labels)


def test_unusual_text_is_escaped_not_lost(tmp_path):
    rows = [{"x": 1, "y": 2, "s": "<a & \"b\">\x01"}, {"x": 2, "y": 3, "s": "ok"}]
    run, table = synthetic(tmp_path, rows)
    provenance = exported(run, table, tmp_path / "fig", x="x", y="y", series="s", title="A < B & C")
    assert provenance["figure"]["series"][0]["key"] == {"s": "<a & \"b\">\x01"}
    raw = (tmp_path / "fig" / FIGURE_FILE).read_text()
    assert "&lt;a &amp; &quot;b&quot;&gt;\\x01" in raw and "\x01" not in raw
    assert ET.fromstring(raw.encode()).find(f"{SVG}title").text == "A < B & C"


# ---------------------------------------------------------------------------- CLI


def cli(*argv):
    parser = argparse.ArgumentParser()
    figure_cli.register(parser.add_subparsers(dest="command", required=True))
    return figure_cli.dispatch(parser.parse_args(list(map(str, argv))))


def test_cli_export_and_check(quadrature, tmp_path, capsys):
    run, table = quadrature
    dest = tmp_path / "fig"
    code = cli("figure", "export", run, table, dest, "--x", "evaluations", "--y", "absolute_error",
               "--series", "case", "--series", "method", "--style", "line", "--x-scale", "log", "--y-scale", "log",
               "--title", "Quadrature convergence", "--x-label", "Integrand evaluations", "--x-unit", "calls",
               "--y-label", "Absolute error", "--y-unit", "dimensionless", "--json")
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["status"] == "exported" and out["declaration"] == CONVERGENCE
    assert cli("figure", "check", run, table, dest, "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
    assert cli("figure", "check", run, table, dest) == 0
    assert capsys.readouterr().out.startswith("VERIFIED  ")

    (dest / FIGURE_FILE).write_bytes((dest / FIGURE_FILE).read_bytes() + b" ")
    assert cli("figure", "check", run, table, dest, "--json") == 1
    assert json.loads(capsys.readouterr().out)["status"] == "mismatch"
    assert cli("figure", "export", run, table, tmp_path / "bad", "--x", "panels", "--y", "method") == 3
    assert "not a number" in capsys.readouterr().out
    assert cli("figure", "check", run, table, tmp_path / "none", "--json") == 3


# ---------------------------------------------------------------------------- standalone review distribution


PROBE = r"""
import importlib.abc, json, sys
from pathlib import Path

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top not in sys.stdlib_module_names and top != "probe":
            raise ImportError(f"third-party import {name}")
        return None

sys.meta_path.insert(0, Block())
sys.path.insert(0, sys.argv[4])
from probe.tables import export_table
from probe.figures import check_figure, export_figure
from probe import figure_cli
run, table, fig = (Path(p) for p in sys.argv[1:4])
assert export_table(run, table, columns={"x": "x", "y": "y"})["status"] == "exported"
result = export_figure(run, table, fig, x="x", y="y", style="line")
assert result["status"] == "exported", result
assert check_figure(run, table, fig)["status"] == "verified"
print(json.dumps(sorted(m for m in sys.modules if m != "__main__" and m.partition(".")[0] not in sys.stdlib_module_names)))
"""


def test_runs_with_only_the_standard_library(tmp_path):
    package = tmp_path / "lib" / "probe"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    # The review distribution ships these modules (packages/review/setup.py) plus the figure modules.
    for name in ("figures", "figure_cli", "tables", "comparison", "measurements", "_evidence", "_format"):
        (package / f"{name}.py").write_bytes((ROOT / "src" / "praxic" / f"{name}.py").read_bytes())
    run = save(tmp_path / "run", [{"x": 1, "y": 2.0}, {"x": 2, "y": 3.5}])
    out = subprocess.run([sys.executable, "-I", "-S", "-c", PROBE, run, tmp_path / "table", tmp_path / "fig", tmp_path / "lib"],
                         capture_output=True, text=True, cwd=tmp_path / "lib",
                         env={})
    assert out.returncode == 0, out.stderr
    loaded = json.loads(out.stdout)
    assert all(name == "probe" or name.startswith("probe.") for name in loaded), loaded


def test_plot_pairs_fresh_table_with_figure_atomically(tmp_path):
    from praxic import plot_results, check_table, check_figure, review_cli

    run = save(tmp_path / "run", [{"x": 1, "y": 2, "method": "A", "other": 5},
                                 {"x": 2, "y": 3, "method": "A", "other": 7}])
    target = tmp_path / "plot"
    result = plot_results(run, target, x="x", y="y", series="method", style="line")
    assert result["status"] == "exported" and result["points"] == 2
    assert (target / "table/table.csv").read_bytes().startswith(b"x,y,method\r\n")
    assert check_table(run, target / "table")["status"] == "verified"
    assert check_figure(run, target / "table", target / "figure")["status"] == "verified"
    with pytest.raises(FileExistsError):
        plot_results(run, target, x="x", y="y")
    with pytest.raises(ValueError, match="report changed"):
        plot_results(run, tmp_path / "stale", expected_report="0" * 64, x="x", y="y")
    assert not (tmp_path / "stale").exists()
    second = tmp_path / "second"
    assert review_cli.main(["figure", "export", str(run), str(second), "--x", "x", "--y", "y",
                            "--style", "line", "--series", "method"]) == 0
    assert review_cli.main(["figure", "check", str(run), str(second)]) == 0
    for name in ("figure/figure.svg", "table/table.csv", "figure/provenance.json", "table/provenance.json"):
        assert (second / name).read_bytes() == (target / name).read_bytes()
    (second / "table/table.csv").write_bytes(b"edited")
    assert review_cli.main(["figure", "check", str(run), str(second)]) == 1


def test_plot_mixed_types_with_equal_series_labels_are_ambiguous(tmp_path):
    from praxic import plot_results

    run = save(tmp_path / "run", [{"x": 1, "y": 2, "m": "1"}, {"x": 2, "y": 3, "m": 1}])
    target = tmp_path / "plot"
    result = plot_results(run, target, x="x", y="y", series="m")
    assert result["status"] == "incomplete" and "different typed series" in result["issues"][0]
    assert not target.exists()


def test_combined_plot_no_partial_output_on_failure(tmp_path, monkeypatch):
    from praxic import plot_results, tables

    run = save(tmp_path / "run", [{"x": 0, "y": 2}])
    real_open = tables.os.open

    def fail(path, *args, **kwargs):
        if str(path).endswith("figure/figure.svg"):
            raise OSError("no space")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(tables.os, "open", fail)
    with pytest.raises(OSError, match="no space"):
        plot_results(run, tmp_path / "plot", x="x", y="y")
    assert list(tmp_path.iterdir()) == [run]


@pytest.mark.parametrize("scale", ["linear", "log"])
@pytest.mark.parametrize("n", [10**18, 10**40, 10**43 + 77])
def test_adjacent_large_integers_remain_distinct(tmp_path, scale, n):
    run, table = synthetic(tmp_path, [{"x": n, "y": 2}, {"x": n + 1, "y": 1}])
    result = exported(run, table, tmp_path / "figure", x="x", y="y", x_scale=scale)
    a, b = result["points"]
    assert a["position"]["x"] + 450 < b["position"]["x"]
    axis = result["figure"]["axes"]["x"]
    assert len({t["label"] for t in axis["ticks"]}) == len(axis["ticks"]) >= 2
    assert "offsets" in axis["note"]
    desc = ET.fromstring((tmp_path / "figure/figure.svg").read_bytes()).find(f"{SVG}desc").text
    assert f"{n} to {n + 1}" in desc


def test_unrenderable_resolution_explicitly_refused(tmp_path):
    run, table = synthetic(tmp_path, [{"x": v, "y": 1} for v in (10**400, 10**400 + 1)])
    for scale in ("linear", "log"):
        outcome = export_figure(run, table, tmp_path / "figure", x="x", y="y", x_scale=scale)
        assert outcome["status"] == "incomplete" and "rescale" in outcome["issues"][0]
        assert not (tmp_path / "figure").exists()


def test_zero_endpoint_does_not_inflate_precision(tmp_path):
    run, table = synthetic(tmp_path, [{"x": 0, "y": -5e-324}, {"x": 5e-324, "y": 0}])
    exported(run, table, tmp_path / "figure", x="x", y="y")


def test_ambiguous_series_legend_and_tooltips(tmp_path):
    rows = [{"a": "A, B", "b": "C", "x": 1, "y": 1}, {"a": "A", "b": "B, C", "x": 1, "y": 2}]
    rows.extend({"a": "left" * 13 + end, "b": "D", "x": 2, "y": 3} for end in "xy")
    run, table = synthetic(tmp_path, rows)
    exported(run, table, tmp_path / "fig", x="x", y="y", series=["a", "b"])
    legend = ET.fromstring((tmp_path / "fig/figure.svg").read_bytes()).find(".//*[@id='legend']")
    assert len({element.text for element in legend.iter(f"{SVG}title")}) == 4
    assert len({element.text for element in legend.iter(f"{SVG}text")}) == 5


def test_negative_zero_cannot_be_changed_in_provenance(tmp_path):
    run, table = synthetic(tmp_path, [{"x": -0.0, "y": 1}, {"x": 1.0, "y": 2}])
    destination = tmp_path / "fig"
    data = exported(run, table, destination, x="x", y="y")
    data["points"][0]["x"]["value"] = 0.0
    (destination / PROVENANCE_FILE).write_text(json.dumps(data))
    assert check_figure(run, table, destination)["status"] == "mismatch"

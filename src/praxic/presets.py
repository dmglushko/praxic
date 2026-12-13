"""Editable, data-only templates for strict Review protocols."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from ._evidence import is_number, load_json
from ._review_protocol import PROTOCOL_FORMAT, PROTOCOL_VERSION, _keys, _name, parse
from .review import _validate, review_protocol

_DIRECTIONS = {"progress": ("increasing",), "quality": ("higher", "lower"), "cost": ("lower",)}


def _template(title, match, method, progress, quality, cost, settings):
    def metric(column, unit, description, direction, scale="linear"):
        return dict(column=column, unit=unit, description=description, direction=direction, scale=scale)

    metrics = {"progress": metric(*progress, "increasing"), "quality": metric(*quality),
               "cost": metric(*cost, "lower")}
    return {
        "format": "praxic-preset", "version": 1, "title": title, "match": match,
        "method": {"column": "method", "description": method},
        "metrics": metrics, "settings": settings,
        "constraints": [{"name": "whole_progress", "column": progress[0], "op": "integer"}],
    }


def preset_catalog() -> dict[str, dict]:
    """Return fresh JSON definitions. Callers may edit any nested field."""
    return {
        "generic": _template(
            "Generic workflow", {"case": "Input shared by both methods."}, "Workflow variant.",
            ("step", "steps", "Completed workflow steps."),
            ("score", "points", "Score on the same evaluation task.", "higher"),
            ("elapsed", "s", "Cumulative elapsed time."),
            {"inputs": "Record input versions.", "timing": "Define when timing starts and stops."}),
        "numerical-simulation": _template(
            "Numerical simulation", {"problem": "Initial and boundary conditions at a fixed final time."},
            "Numerical solver or discretization.",
            ("refinement", "levels", "Mesh refinement level."),
            ("relative_error", "ratio", "Error norm divided by a nonzero reference norm.", "lower"),
            ("evaluations", "calls", "Cumulative right-hand side evaluations."),
            {"reference": "Identify the reference solution.", "norm": "Specify the norm and grid alignment."}),
        "optimization": _template(
            "Optimization", {"instance": "Objective and feasible set.", "start": "Initial point."},
            "Optimization algorithm.",
            ("iteration", "iterations", "Completed solver iterations."),
            ("objective", "objective units", "Objective at the reported point for minimization.", "lower"),
            ("evaluations", "calls", "Cumulative objective evaluations."),
            {"feasibility": "State how feasibility is checked.", "gradient": "Record derivative access and cost."}),
        "machine-learning": _template(
            "Machine learning", {"split": "Dataset version and split.", "seed": "Paired random seed."},
            "Training procedure or model.",
            ("epoch", "epochs", "Completed training passes."),
            ("accuracy", "fraction", "Correct predictions divided by validation set size.", "higher"),
            ("training_time", "s", "Cumulative training time."),
            {"preprocessing": "Specify transformations fitted on training data.", "hardware": "Record device type."}),
        "stochastic-simulation": _template(
            "Stochastic simulation", {"scenario": "Model and input distribution.", "seed": "Paired replicate."},
            "Sampling or estimation procedure.",
            ("draws", "samples", "Number of draws used by the estimator."),
            ("standard_error", "estimate units", "Estimated standard error of the mean.", "lower"),
            ("elapsed", "s", "Cumulative sampling and estimation time."),
            {"dependence": "Explain how correlated draws enter the error estimate.",
             "streams": "Document random stream allocation across replicates."}),
        "signal-processing": _template(
            "Signal processing", {"recording": "Reference waveform.", "noise": "Noise realization."},
            "Signal reconstruction algorithm.",
            ("pass", "passes", "Completed reconstruction passes."),
            ("snr", "dB", "Signal to reconstruction error power ratio in decibels.", "higher", "logarithmic"),
            ("elapsed", "s", "Cumulative processing time."),
            {"sampling_rate": "Record samples per second.", "alignment": "Specify time alignment and window."}),
        "time-series": _template(
            "Time series forecasting", {"series": "Daily series and version.",
                                        "split": "Rolling forecast cutoffs.",
                                        "horizons": "Fixed forecast leads in days."},
            "Forecasting rule applied to observations strictly before each cutoff.",
            ("lookback", "weeks", "Whole weeks of history available at each cutoff."),
            ("mae", "items", "Mean absolute error across all cutoff and horizon pairs.", "lower"),
            ("terms", "observations", "Historical values summed across forecasts, counting repeats."),
            {"availability": "Use only data available before each cutoff, including for preprocessing.",
             "validation": "Keep cutoffs and leads fixed across methods and lookbacks."}),
    }


def _protocol(doc, baseline, candidate, cases, target, budget):
    metrics = doc["metrics"]
    review = dict(match=list(doc["match"]), method=doc["method"]["column"],
                  baseline=baseline, candidate=candidate, better=metrics["quality"]["direction"],
                  **{r: metrics[r]["column"] for r in _DIRECTIONS})
    _validate(**review, target=target, budget=budget)
    if target is not None:
        review["target"] = target
    else:
        review["budget"] = budget
    protocol = {
        "format": PROTOCOL_FORMAT, "version": PROTOCOL_VERSION, "name": doc["title"],
        "review": review, "cases": [{"match": row} for row in cases],
        "units": {r: metrics[r]["unit"] for r in _DIRECTIONS},
        "unit_columns": {r: f"{r}_unit" for r in _DIRECTIONS},
        "constraints": doc.get("constraints", []),
    }
    parse(protocol)
    return protocol


def _example(doc):
    case = dict.fromkeys(doc["match"], "synthetic")
    metrics = doc["metrics"]
    values = {m["column"]: 1 for m in metrics.values()}
    overrides = doc.get("synthetic", {})
    if not isinstance(overrides, dict) or not all(is_number(v) for v in overrides.values()):
        raise ValueError("synthetic must map numeric column names to finite numbers")
    values.update(overrides)
    protocol = _protocol(doc, "synthetic-A", "synthetic-B", [case], None, values[metrics["cost"]["column"]])
    review = protocol["review"]
    units = {column: protocol["units"][role] for role, column in protocol["unit_columns"].items()}
    columns = {review[r] for r in _DIRECTIONS} | {c["column"] for c in protocol["constraints"]}
    if columns & {*case, review["method"], *units} or overrides.keys() - columns:
        raise ValueError("constraints and synthetic values must use numeric observation columns")
    rows = [{**case, review["method"]: method, **values, **units}
            for method in (review["baseline"], review["candidate"])]
    result = review_protocol(rows, protocol)
    if result["status"] != "comparable":
        raise ValueError("adjust synthetic values to satisfy constraints: " + ", ".join(result["issues"]))
    return protocol, rows


def load_preset(name_or_file: str | Path | dict) -> dict:
    """Load a built-in, local JSON file or edited definition and check its example."""
    if isinstance(name_or_file, dict):
        doc = deepcopy(name_or_file)
    elif isinstance(name_or_file, str) and name_or_file in (catalog := preset_catalog()):
        doc = catalog[name_or_file]
    else:
        path = Path(name_or_file)
        try:
            doc = load_json(path.read_bytes())
        except FileNotFoundError:
            raise ValueError(f"unknown preset or missing file {path!s}. Try 'preset list'.") from None
    _keys(doc, "preset", {"format", "version", "title", "match", "method", "metrics", "settings"},
          {"constraints", "synthetic"})
    if doc["format"] != "praxic-preset" or type(doc["version"]) is not int or doc["version"] != 1:
        raise ValueError("expected praxic-preset version 1")
    _name(doc["title"], "title")
    for field in ("match", "settings"):
        if not isinstance(doc[field], dict) or not doc[field]:
            raise ValueError(f"{field} must be a nonempty object")
        for key, description in doc[field].items():
            _name(key, field)
            _name(description, f"{field}.{key}")
    _keys(doc["method"], "method", {"column", "description"})
    _name(doc["method"]["description"], "method.description")
    metrics = _keys(doc["metrics"], "metrics", set(_DIRECTIONS))
    for role, directions in _DIRECTIONS.items():
        metric = _keys(metrics[role], role, {"column", "description", "unit", "direction", "scale"})
        for key, value in metric.items():
            _name(value, f"{role}.{key}")
        if metric["direction"] not in directions:
            raise ValueError(f"{role}.direction must be one of {directions}")
        if metric["scale"] not in ("linear", "logarithmic"):
            raise ValueError(f"{role}.scale must be linear or logarithmic")
    _example(doc)
    return doc


def preset_protocol(preset: str | Path | dict, *, baseline: str, candidate: str,
                    cases: list[dict], units: dict[str, str],
                    target: float | int | None = None, budget: float | int | None = None) -> dict:
    """Bind explicit match rows and confirm all three units before issuing a protocol."""
    doc = load_preset(preset)
    if not isinstance(cases, list) or not all(isinstance(row, dict) for row in cases):
        raise ValueError("cases must be a list of match objects")
    protocol = _protocol(doc, baseline, candidate, deepcopy(cases), target, budget)
    if units != protocol["units"]:
        raise ValueError(f"units must match the preset: {protocol['units']}")
    return protocol

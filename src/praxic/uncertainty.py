"""Summarize paired method differences across declared replicates. See docs/uncertainty.md."""

from __future__ import annotations

import json
import math
import os
import random
from collections.abc import Iterable, Mapping
from fractions import Fraction
from hashlib import sha256
from typing import Any

from .review import review_protocol

__all__ = ["paired_uncertainty"]

UNCERTAINTY_FORMAT = "praxic-paired-uncertainty"
UNCERTAINTY_VERSION = 1

MIN_RESAMPLES = 1_000
MAX_RESAMPLES = 1_000_000
MIN_TAIL_DRAWS = 10
MAX_TOTAL_DRAWS = 20_000_000
SMALL_SAMPLE = 10

_METHOD = "percentile bootstrap of the mean, resampling replicate pairs with replacement"
_ASSUMPTIONS = [
    "Replicates are the values of the declared replicate column. Praxic does not infer them from "
    "timing repeats or any other column.",
    "The bootstrap treats the declared replicates of a group as exchangeable, independent pairs. "
    "A replicate label alone cannot show that; independence depends on how the runs were produced.",
    "Each group is summarized separately. Values from different groups are never pooled.",
]

_Typed = tuple[str, Any]


def _typed(value: Any) -> _Typed:
    # review_protocol reports saved artifacts as {"content_id": ...} and other
    # identifiers as JSON scalars. Keep the type so 1, 1.0, True and "1" stay apart.
    if isinstance(value, dict):
        return "artifact", value["content_id"]
    return type(value).__name__, value


def _canonical(key: Iterable[_Typed]) -> str:
    return json.dumps([list(item) for item in key], sort_keys=True, allow_nan=False)


def _check_options(replicate: Any, confidence: Any, resamples: Any, seed: Any) -> None:
    if not isinstance(replicate, str) or not replicate.strip():
        raise ValueError("replicate must name a match column")
    if type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 < confidence < 1:
        raise ValueError("confidence must be a number strictly between 0 and 1")
    if type(resamples) is not int or not MIN_RESAMPLES <= resamples <= MAX_RESAMPLES:
        raise ValueError(f"resamples must be an integer from {MIN_RESAMPLES} to {MAX_RESAMPLES}")
    if resamples * (1 - confidence) / 2 < MIN_TAIL_DRAWS:
        raise ValueError(f"resamples too small for confidence {confidence}: each tail needs at least "
                         f"{MIN_TAIL_DRAWS} resampled means")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")


def _quantile(ordered: list[float], p: float) -> float:
    # Linear interpolation between order statistics (Hyndman and Fan type 7).
    h = (len(ordered) - 1) * p
    low = math.floor(h)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (h - low) * (ordered[high] - ordered[low])


def _float(value: Fraction) -> float | None:
    try:
        return float(value)
    except OverflowError:
        return None


def _sqrt(value: Fraction) -> float | None:
    # Take the root of a power-of-four scaled value so huge or tiny variances stay in range.
    if value == 0:
        return 0.0
    k = (value.numerator.bit_length() - value.denominator.bit_length()) // 2
    try:
        return math.ldexp(math.sqrt(float(value / Fraction(4) ** k)), k)
    except OverflowError:
        return None


def _summarize(deltas: list[int | float], order: list[int], *, confidence: float, resamples: int,
               rng: random.Random) -> tuple[dict[str, Any], list[str]]:
    """Mean, sample spread and bootstrap interval of one group's paired deltas.

    Mean and variance are computed exactly with fractions and rounded once,
    so large integers and values of very different size are not rounded away.
    """
    n = len(deltas)
    cautions: list[str] = []
    for d in deltas:
        try:
            float(d)
        except OverflowError:
            raise ValueError("a delta is too large to summarize as a float") from None
    exact = [Fraction(d) for d in deltas]
    mean = sum(exact, Fraction(0)) / n
    summary: dict[str, Any] = {"n": n, "mean": _float(mean), "std": None,
                               "standard_error": None, "interval": None}
    if n < 2:
        cautions.append("Only one replicate: spread, standard error and interval are undefined.")
        return summary, cautions

    deviations = [x - mean for x in exact]
    variance = sum((d * d for d in deviations), Fraction(0)) / (n - 1)
    summary["std"] = _sqrt(variance)
    summary["standard_error"] = _sqrt(variance / n)
    if summary["mean"] is None or summary["std"] is None:
        cautions.append("A statistic exceeds the float range and is reported as null.")
    constant = variance == 0
    if constant:
        cautions.append("All deltas are equal. Zero observed spread does not show zero uncertainty, "
                        "and the interval collapses to a single value.")
    if n < SMALL_SAMPLE:
        distinct = math.comb(2 * n - 1, n)
        cautions.append(f"Only {n} replicates. Percentile bootstrap intervals tend to be too narrow for "
                        f"small samples, and only {distinct} distinct resamples exist.")

    if constant:
        lower = upper = summary["mean"]
    else:
        # Resample deviations from the exact mean, scaled by a power of two into
        # [-1, 1], and add the mean back exactly.
        largest = max(abs(d) for d in deviations)
        k = largest.numerator.bit_length() - largest.denominator.bit_length() + 1
        unit = Fraction(2) ** k
        pool = [float(deviations[i] / unit) for i in order]
        means = sorted(math.fsum(rng.choices(pool, k=n)) / n for _ in range(resamples))
        tail = (1 - confidence) / 2
        lower = _float(mean + Fraction(_quantile(means, tail)) * unit)
        upper = _float(mean + Fraction(_quantile(means, 1 - tail)) * unit)
    if lower is not None and upper is not None:
        summary["interval"] = {"lower": lower, "upper": upper, "confidence": confidence}
    else:
        cautions.append("The bootstrap interval exceeds the float range and is reported as null.")
    return summary, cautions


def paired_uncertainty(
    source: str | os.PathLike[str] | Iterable[Mapping[str, Any]],
    protocol: str | os.PathLike[str] | Mapping[str, Any],
    *,
    replicate: str,
    confidence: float = 0.95,
    resamples: int = 10_000,
    seed: int = 0,
) -> dict[str, Any]:
    """Summarize candidate minus baseline deltas paired by a declared replicate column.

    review_protocol is the single authority for checks, point selection,
    cases and matching. Cases that share every match value except the
    replicate form one group, and each group is summarized separately.
    Invalid options, an invalid protocol or a too costly request raise
    ValueError. Incomplete evidence returns status "incomplete" and missed
    bounds return "unmet"; neither is filled in. See docs/uncertainty.md.
    """
    _check_options(replicate, confidence, resamples, seed)
    review = review_protocol(source, protocol)
    match = review["match"]
    if replicate not in match:
        raise ValueError(f"replicate {replicate!r} is not a declared match column {match}")
    group_by = [k for k in match if k != replicate]
    result: dict[str, Any] = {
        "format": UNCERTAINTY_FORMAT,
        "version": UNCERTAINTY_VERSION,
        "status": "incomplete",
        "issues": list(review["issues"]),
        "replicate": replicate,
        "group_by": group_by,
        "metric": review["metric"],
        "better": "lower" if review["target"] is not None else review["better"],
        "delta": "candidate minus baseline",
        "method": _METHOD,
        "confidence": confidence,
        "resamples": resamples,
        "seed": seed,
        "assumptions": list(_ASSUMPTIONS),
        "groups": [],
        "review": review,
    }
    if review["status"] == "incomplete":
        return result
    if review["status"] not in ("comparable", "unmet"):
        raise AssertionError(f"unexpected review status {review['status']!r}")

    groups: dict[tuple[_Typed, ...], dict[str, Any]] = {}
    for pair in review["pairs"]:
        case = pair["match"]
        key = tuple(_typed(case[k]) for k in group_by)
        group = groups.setdefault(key, {"match": {k: case[k] for k in group_by}, "pairs": [], "unmet": []})
        # Copy the selected points so the embedded review result stays independent.
        entry = {"replicate": case[replicate],
                 "baseline": dict(pair["baseline"]) if pair["baseline"] else None,
                 "candidate": dict(pair["candidate"]) if pair["candidate"] else None,
                 "delta": pair["delta"], "direction": pair["direction"]}
        if pair["delta"] is None:
            missed = [side for side in ("baseline", "candidate") if pair[side] is None]
            group["unmet"].append({"replicate": case[replicate], "missed": missed})
        group["pairs"].append(entry)

    complete = [g for g in groups.values() if not g["unmet"]]
    draws = resamples * sum(len(g["pairs"]) for g in complete if len(g["pairs"]) > 1)
    if draws > MAX_TOTAL_DRAWS:
        raise ValueError(f"{draws} bootstrap draws exceed the limit of {MAX_TOTAL_DRAWS}; lower resamples")

    for key, group in groups.items():
        pairs = group["pairs"]
        out = {
            "match": group["match"],
            "status": "unmet" if group["unmet"] else "complete",
            "replicates": [p["replicate"] for p in pairs],
            "pairs": pairs,
            "unmet": group["unmet"],
            "counts": {d: sum(p["direction"] == d for p in pairs) for d in ("improved", "regressed", "unchanged")},
            "summary": None,
            "cautions": [],
        }
        if group["unmet"]:
            out["cautions"].append("Some replicates have no observation within the bound. Their deltas are "
                                   "unknown, not zero, so this group is not summarized.")
        else:
            # Resample in a canonical replicate order with a generator derived from
            # the seed and the group identity, so case order and other groups do
            # not change this group's interval.
            order = sorted(range(len(pairs)), key=lambda i: _canonical([_typed(pairs[i]["replicate"])]))
            digest = sha256(_canonical([("seed", seed), *key]).encode()).digest()
            rng = random.Random(int.from_bytes(digest, "big"))
            try:
                out["summary"], out["cautions"] = _summarize(
                    [p["delta"] for p in pairs], order, confidence=confidence, resamples=resamples, rng=rng)
            except ValueError as exc:
                result["issues"].append(f"{group['match']}: {exc}")
                result["groups"] = []
                return result
        result["groups"].append(out)

    result["status"] = "unmet" if any(g["status"] == "unmet" for g in result["groups"]) else "complete"
    return result

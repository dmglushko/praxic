"""Validate and classify immutable worker receipts without making scheduling decisions."""

import re
import signal

from .. import capture, worker
from ..engines import payload
from ..records import nonempty, require
from . import ranks
from .budget import MS


def check(condition, message):
    require(condition, message, "corrupt")


def positive(value):
    return type(value) is int and value > 0


def check_captures(run, size, *, stream_limit):
    """Verify all bytes referenced by an execution, even after a failed command."""
    total = 0
    for stream in capture.STREAMS:
        key = run[stream + "_blob"]
        if key is not None:
            length = size(key)
            total += length
            check(
                length == min(run[stream + "_bytes"], stream_limit),
                "Invalid captured stream size",
            )
    for key in run["outputs"].values():
        total += size(key)
    return total


def check_execution(result, attempt, allocation, grace_ns):
    """Tie a receipt to this actual process, command, claim interval and output contract."""
    if "storage_limit" in attempt:
        result = dict(result)
        if "storage_exhausted" in result:
            check(
                result.pop("storage_exhausted") is True
                and result["execution"]["status"] == "worker_error",
                "Invalid storage budget failure",
            )
        size = result.pop("captured_bytes")
        check(type(size) is int and 0 <= size <= attempt["storage_limit"], "Invalid capture charge")
    if "launch" in attempt["request"]["conditions"]:
        # check_ranks verifies these with the task, policy and earlier steps.
        result = {k: v for k, v in result.items() if k not in ("ranks", "step_window")}
    run, proc = result["execution"], result["worker"]
    check(
        result.keys() == {"execution", "worker", "affinity", "peak_mib", "oom", "oom_kills", "end"}
        and proc.keys() == {"pid", "boot_id", "start_ticks", "claimed_ns", "python", "package"}
        and result["affinity"] == attempt["cpus"]
        and positive(proc["pid"])
        and proc["boot_id"] == allocation["boot_id"]
        and positive(result["end"])
        and result["end"] >= attempt["mono"]
        and type(proc["start_ticks"]) is int
        and proc["start_ticks"] >= 0
        and positive(proc["claimed_ns"])
        and nonempty(proc["python"])
        and allocation.get("python", proc["python"]) == proc["python"]
        and nonempty(proc["package"])
        and type(result["peak_mib"]) is int
        and result["peak_mib"] >= 0
        and type(result["oom"]) is bool
        and run["attempt"] == attempt["token"]
        and run["request"] == attempt["key"]
        and run["status"] in worker.STATUSES
        and isinstance(run["outputs"], dict)
        and all(
            isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in run["outputs"].values()
        ),
        "Mismatched process receipt",
    )
    counts = result["oom_kills"]
    check(
        counts is None
        or (
            isinstance(counts, list)
            and len(counts) == 2
            and all(type(n) is int for n in counts)
            and 0 <= counts[0] <= counts[1]
        ),
        "Invalid OOM counter",
    )
    check(result["oom"] is payload.killed_by_oom(run, counts), "Inconsistent OOM verdict")
    fields = {
        "request",
        "attempt",
        "status",
        "exit_code",
        "signal",
        "error",
        "elapsed_ns",
        "finished_ns",
        "outputs",
    }
    fields.update(
        s + suffix for s in capture.STREAMS for suffix in ("_blob", "_bytes", "_truncated")
    )
    if run["status"] in ("succeeded", "failed", "timeout", "output_error"):
        fields.add("started_monotonic_ns")
    check(run.keys() == fields, "Invalid execution fields")
    check(
        (run["elapsed_ns"] is None and run["finished_ns"] is None)
        or (positive(run["elapsed_ns"]) and positive(run["finished_ns"])),
        "Invalid timing",
    )
    for stream in capture.STREAMS:
        key, count = run[stream + "_blob"], run[stream + "_bytes"]
        truncated = run[stream + "_truncated"]
        if key is None:
            check(
                count is None and truncated is None and "started_monotonic_ns" not in run,
                "Missing captured stream",
            )
        else:
            check(
                isinstance(key, str)
                and re.fullmatch("[0-9a-f]{64}", key)
                and type(count) is int
                and count >= 0
                and truncated is (count > attempt["request"]["stream_limit"]),
                "Invalid stream metadata",
            )
    if "started_monotonic_ns" in run:
        start = run["started_monotonic_ns"]
        check(
            positive(start)
            and attempt["mono"] <= start
            and positive(run["elapsed_ns"])
            and start + run["elapsed_ns"] <= result["end"],
            "Invalid execution interval",
        )
        code = run["exit_code"]
        check(
            (type(code) is int and 0 <= code <= 255 and run["signal"] is None)
            or (code is None and positive(run["signal"]) and run["signal"] < signal.NSIG),
            "Invalid command exit",
        )
        check(
            (nonempty(run["error"]) and run["exit_code"] == 0)
            if run["status"] == "output_error"
            else run["error"] is None,
            "Invalid command diagnostic",
        )
    else:
        check(
            run["exit_code"] is None and run["signal"] is None and nonempty(run["error"]),
            "Invalid worker failure",
        )
    if run["status"] == "succeeded":
        start = run["started_monotonic_ns"]
        check(
            type(run["exit_code"]) is int
            and run["exit_code"] == 0
            and run["signal"] is None
            and run["error"] is None
            and positive(run["elapsed_ns"])
            and positive(run["finished_ns"])
            and run["elapsed_ns"] <= attempt["timeout_ms"] * 10**6 + grace_ns
            and start + run["elapsed_ns"] <= attempt["deadline"] + grace_ns
            and sorted(run["outputs"]) == attempt["request"]["outputs"]
            and all(run[s + "_truncated"] is False for s in capture.STREAMS),
            "Inconsistent successful execution",
        )
    else:
        check(
            not run["outputs"]
            and (
                run["status"] != "failed"
                or (
                    (positive(run["exit_code"]) and run["signal"] is None)
                    or (run["exit_code"] is None and positive(run["signal"]))
                )
            ),
            "Inconsistent failed command",
        )
    return run


def check_ranks(attempt, result, *, task, policy, programs, blobs, job, nodes):
    """Rank reports, their own observations and the step's CPUs, live and on replay."""
    launch = attempt["request"]["conditions"]["launch"]
    reports, window = result["ranks"], result["step_window"]
    run = result["execution"]
    names = ranks.observed_names(policy, task)
    check(isinstance(reports, list), "Missing rank reports")
    for row in reports:
        ranks.check_report(row)
        if "observed" in row:
            ranks.check_observed(row, names, task, programs, blobs)
    numbers = [r["rank"] for r in reports]
    check(
        numbers == sorted(set(numbers)) and all(n < launch["nodes"] for n in numbers),
        "Invalid rank reports",
    )
    started = run.get("started_monotonic_ns")
    check(
        (window is None and not reports and started is None)
        or (
            isinstance(window, list)
            and len(window) == 2
            and all(positive(t) for t in window)
            and attempt["mono"] <= window[0] <= window[1] <= result["end"]
            and (
                started is None
                or (window[0] <= started and window[1] == started + run["elapsed_ns"])
            )
        ),
        "Invalid step window",
    )
    if run["status"] == "succeeded":
        match = ranks.matched(attempt["request"])
        check(
            ranks.complete(reports, launch, job, names, match) is None,
            "Incomplete job step",
        )
        check(rank_conflict(nodes, attempt, result) is None, "Concurrent steps shared CPUs")


def rank_conflict(nodes, attempt, result):
    """Why a step shared CPUs with an earlier finished step of its worker, or None.

    The later of two overlapping steps is the one refused. Both windows
    come from the same batch host, so they compare without clock skew.
    """
    window, reports = result.get("step_window"), result.get("ranks")
    if not window or not reports:
        return None
    for row in nodes.values():
        for other in row["attempts"]:
            prior = other.get("result")
            if (
                other["worker"] == attempt["worker"]
                and other["token"] != attempt["token"]
                and isinstance(prior, dict)
                and prior.get("step_window")
            ):
                problem = ranks.overlap(reports, window, prior["ranks"], prior["step_window"])
                if problem:
                    return problem
    return None


def classify(attempt, result, budget):
    if "error" in result:
        return "error"
    if attempt["action"] == "expand":
        # The decision can finish after its reservation but before a delayed
        # supervisor sees the expiry. Its children must never become ready.
        if result["end"] > attempt["mono"] + attempt["timeout_ms"] * MS:
            return budget.timeout_reason(attempt)
        return "succeeded"
    run = result["execution"]
    if result.get("storage_exhausted"):
        return "storage_budget"
    if run["status"] == "timeout":
        return budget.timeout_reason(attempt, result)
    if result["oom"]:
        return "oom"
    if run["status"] == "failed" and run["signal"] == signal.SIGKILL:
        return "killed"
    if run["status"] == "interrupted" and result["end"] >= attempt["deadline"]:
        return "walltime"
    return run["status"]

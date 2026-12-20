"""Candidate-agnostic live evaluation suite and independent verifiers.

Each check runs real external payloads and verifies outcomes solely from returned
data and the out-of-band payload journal. Capabilities an adapter has not
implemented yet raise NotImplementedError and are recorded as 'unsupported'.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import tempfile
import threading
import time
from pathlib import Path

from . import graphs


class RunnerAdapter:
    """Minimal capability interface shared by all evaluated workflow managers."""

    name = "unnamed"

    def run_static(self, root, graph, jobs, seeds, delay, run):
        raise NotImplementedError

    def run_dynamic(self, root, probes, jobs, delay):
        """Return (leaf_outputs, collect_fn). collect_fn() must launch zero payloads."""
        raise NotImplementedError

    def run_adaptive(self, root, target_mod, max_steps, delay, seed):
        """Return (step_outputs, status_fn). status_fn() must launch zero payloads."""
        raise NotImplementedError

    def run_dedup(self, root, branches, jobs, delay):
        """Run concurrent branches sharing one producer; return branch_outputs."""
        raise NotImplementedError

    def run_resources(self, root, specs, allowed_cpus, delay):
        """Run heterogeneous tasks on allowed_cpus; return {name: bytes}."""
        raise NotImplementedError

    def run_failures(self, root, mode, delay):
        """Run two-branch failure graph in 'fail_fast' or 'continue' mode.

        Return (outputs, failed_names).
        """
        raise NotImplementedError

    def run_takeover(self, root, delay, kill_hook):
        """Run a repeatable task while kill_hook(pid_file) kills the first attempt.

        Return (output_bytes, attempts_reported, status_fn).
        """
        raise NotImplementedError


def dynamic_oracle(probes: int):
    graph = {"mesh": (), **{f"probe{i}": ("mesh",) for i in range(probes)}}
    values = graphs.expected(graph, dict.fromkeys(graph, "0"))
    leaves = {}
    for i in range(probes):
        count = 2 + values[f"probe{i}"][0] % 4
        for j in range(count):
            name = f"task{i}_{j}"
            graph[name] = (f"probe{i}",)
    values = graphs.expected(graph, dict.fromkeys(graph, "0"))
    for name in graph:
        if name.startswith("task"):
            leaves[name] = values[name]
    return graph, values, leaves


def verify_dynamic(probes, jobs, outputs, events, delay, *, after_collect_events=()):
    if after_collect_events:
        raise ValueError("collection launched work")
    graph, _, leaves = dynamic_oracle(probes)
    if set(outputs) != set(leaves) or any(outputs[k] != v for k, v in leaves.items()):
        raise ValueError("wrong or missing dynamic output")
    metrics = graphs.verify_launches(graph, jobs, set(graph), events, delay)
    return {**metrics, "leaves": len(leaves)}


def adaptive_oracle(target_mod: int, max_steps: int, seed: str = "0"):
    graph = {}
    values = {}
    prev = None
    for i in range(max_steps):
        name = f"step{i}"
        parents = (prev,) if prev is not None else ()
        graph[name] = parents
        msg = f"{name}:{seed}".encode() + (values[prev] if prev is not None else b"")
        val = hashlib.sha256(msg).digest()
        values[name] = val
        prev = name
        if val[0] % target_mod == 0:
            break
    return graph, values


def verify_adaptive(
    target_mod, max_steps, outputs, events, delay, *, seed="0", after_status_events=()
):
    if after_status_events:
        raise ValueError("status inspection launched work")
    graph, values = adaptive_oracle(target_mod, max_steps, seed)
    if set(outputs) != set(values) or any(outputs[k] != v for k, v in values.items()):
        raise ValueError("wrong, missing, or extra adaptive step output")
    metrics = graphs.verify_launches(graph, 1, set(graph), events, delay)
    return {**metrics, "steps": len(values)}


def dedup_oracle(branches: int):
    graph = {"shared": (), **{f"branch{i}": ("shared",) for i in range(branches)}}
    values = graphs.expected(graph, dict.fromkeys(graph, "0"))
    return graph, values


def verify_dedup(branches, jobs, outputs, events, delay):
    graph, values = dedup_oracle(branches)
    expected_branches = {f"branch{i}": values[f"branch{i}"] for i in range(branches)}
    if not expected_branches.keys() <= set(outputs) or any(
        outputs[k] != v for k, v in expected_branches.items()
    ):
        raise ValueError("wrong or missing branch output")
    metrics = graphs.verify_launches(graph, jobs, set(graph), events, delay)
    parsed = [graphs.normalize_event(e) for e in events]
    edges = []
    for e in parsed:
        if e["name"].startswith("branch"):
            edges.extend([(e["start"], 1), (e["end"], -1)])
    active = consumer_peak = 0
    for _, delta in sorted(edges):
        active += delta
        consumer_peak = max(consumer_peak, active)
    return {**metrics, "consumer_peak": consumer_peak}


def default_resource_specs():
    return {
        "wide_a": {"cores": 2, "exclusive": False, "parents": ()},
        "wide_b": {"cores": 2, "exclusive": False, "parents": ()},
        "small_a": {"cores": 1, "exclusive": False, "parents": ()},
        "small_b": {"cores": 1, "exclusive": False, "parents": ()},
        "alone": {"cores": 2, "exclusive": True, "parents": ()},
        "join": {"cores": 1, "exclusive": False, "parents": ("wide_a", "alone")},
    }


def verify_resources(specs, allowed_cpus, outputs, events, delay):
    allowed = set(allowed_cpus)
    graph = {name: tuple(spec.get("parents", ())) for name, spec in specs.items()}
    values = graphs.expected(graph, dict.fromkeys(graph, "0"))
    if set(outputs) != set(values) or any(outputs[k] != v for k, v in values.items()):
        raise ValueError("wrong or missing resource output")
    metrics = graphs.verify_launches(graph, len(allowed), set(graph), events, delay)
    parsed = [graphs.normalize_event(e) for e in events]
    by_name = {e["name"]: e for e in parsed}

    for name, spec in specs.items():
        aff = by_name[name].get("affinity")
        if not isinstance(aff, list) or not aff or not set(aff) <= allowed:
            raise ValueError(f"affinity outside allowed CPUs at {name}")
        if spec.get("exclusive"):
            if len(aff) < spec["cores"]:
                raise ValueError(f"insufficient CPUs for exclusive task {name}")
        elif len(aff) != spec["cores"]:
            raise ValueError(f"wrong CPU count at {name}: expected {spec['cores']}, got {len(aff)}")

    items = list(by_name.values())
    for i, a in enumerate(items):
        for b in items[i + 1 :]:
            if a["start"] < b["end"] and b["start"] < a["end"]:
                if specs[a["name"]].get("exclusive") or specs[b["name"]].get("exclusive"):
                    raise ValueError(
                        f"exclusive task overlapped with sibling ({a['name']}, {b['name']})"
                    )
                if set(a["affinity"]) & set(b["affinity"]):
                    raise ValueError(
                        f"overlapping tasks shared CPU cores ({a['name']}, {b['name']})"
                    )

    core_edges = []
    for e in parsed:
        c = specs[e["name"]]["cores"]
        core_edges.extend([(e["start"], c), (e["end"], -c)])
    active = peak_cores = 0
    for _, delta in sorted(core_edges):
        active += delta
        peak_cores = max(peak_cores, active)
    if peak_cores > len(allowed):
        raise ValueError("total CPU core limit exceeded")
    return {**metrics, "peak_cores": peak_cores}


def failure_graph():
    return {
        "bad_root": (),
        "bad_child": ("bad_root",),
        "good_root": (),
        "good_child": ("good_root",),
    }


def verify_failures(mode, outputs, failed, events, delay):
    if mode not in ("fail_fast", "continue"):
        raise ValueError(f"unknown failure mode {mode!r}")
    graph = failure_graph()
    values = graphs.expected(graph, dict.fromkeys(graph, "0"))
    parsed = [graphs.normalize_event(e) for e in events]
    by_name = {e["name"]: e for e in parsed}

    if set(failed) != {"bad_root"}:
        raise ValueError(f"expected only bad_root to fail, got {sorted(failed)}")
    if "bad_root" not in by_name or by_name["bad_root"].get("status") != "failed":
        raise ValueError("missing failed journal event for bad_root")
    if "bad_child" in outputs or "bad_child" in by_name:
        raise ValueError("consumer of failed stage launched")

    for name, data in outputs.items():
        if name not in ("good_root", "good_child") or data != values[name]:
            raise ValueError(f"wrong output for {name}")

    if mode == "continue":
        if "good_root" not in outputs or "good_child" not in outputs:
            raise ValueError("independent branch did not complete in continue mode")
        for name in ("good_root", "good_child"):
            ev = by_name.get(name)
            if not ev or ev.get("status") != "ok":
                raise ValueError(f"missing successful launch for {name}")
        if by_name["good_root"]["end"] > by_name["good_child"]["start"]:
            raise ValueError("good_child started before good_root finished")
    else:
        if "good_child" in outputs or "good_child" in by_name:
            raise ValueError("new stage started after bad_root failure in fail_fast mode")
        bad_end = by_name["bad_root"]["end"]
        for name, ev in by_name.items():
            if name not in ("bad_root", "good_root") and ev["start"] > bad_end:
                raise ValueError(f"stage {name} started after bad_root failure in fail_fast mode")
    return {"mode": mode, "launches": len(parsed), "completed": sorted(outputs), "failed": sorted(failed)}


def verify_takeover(
    expected_value, output, attempts_reported, events, delay, *, after_status_events=()
):
    if after_status_events:
        raise ValueError("status inspection launched work")
    if output != expected_value:
        raise ValueError("wrong or corrupted takeover output")
    if attempts_reported < 2:
        raise ValueError("lost attempt missing from reported history")
    parsed = [graphs.normalize_event(e) for e in events]
    if len(parsed) < 2 or any(e["name"] != "target" for e in parsed):
        raise ValueError("expected at least two target attempts in journal")
    interrupted = [e for e in parsed if e.get("status") in ("started", "failed")]
    succeeded = [e for e in parsed if e.get("status") == "ok" and e.get("end") is not None]
    if not interrupted or not succeeded:
        raise ValueError("expected both a lost/failed attempt and a successful takeover")
    if any(e["end"] - e["start"] < delay * 1_000_000 for e in succeeded):
        raise ValueError("invalid takeover payload duration")
    return {
        "journal_attempts": len(parsed),
        "interrupted": len(interrupted),
        "succeeded": len(succeeded),
        "reported_attempts": attempts_reported,
    }


def _kill_first_attempt(pid_file: Path, *, timeout: float = 5.0):
    """Wait for the first attempt's PID file and send SIGKILL once."""
    done = threading.Event()
    result = {"killed_pid": None}

    def watch():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pid_file.exists():
                text = pid_file.read_text().strip()
                if text.isdigit():
                    pid = int(text)
                    try:
                        os.kill(pid, signal.SIGKILL)
                        result["killed_pid"] = pid
                    except ProcessLookupError:
                        pass
                    done.set()
                    return
            time.sleep(0.01)
        done.set()

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    return thread, done, result


def evaluate_dynamic(adapter: RunnerAdapter, *, probes=16, jobs=8, delay=30):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = graphs.install_payload(root)
        try:
            outputs, collect_fn = adapter.run_dynamic(root, probes, jobs, delay)
        except NotImplementedError as exc:
            return {"status": "unsupported", "reason": str(exc) or "not implemented"}
        events = graphs.read_journal(journal, clear=True)
        collected = collect_fn()
        after_events = graphs.read_journal(journal, clear=True)
        final_outputs = outputs if collected is None else collected
        return {
            "status": "pass",
            **verify_dynamic(
                probes, jobs, final_outputs, events, delay, after_collect_events=after_events
            ),
        }


def evaluate_adaptive(adapter: RunnerAdapter, *, target_mod=3, max_steps=12, delay=0, seed="0"):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = graphs.install_payload(root)
        try:
            outputs, status_fn = adapter.run_adaptive(root, target_mod, max_steps, delay, seed)
        except NotImplementedError as exc:
            return {"status": "unsupported", "reason": str(exc) or "not implemented"}
        events = graphs.read_journal(journal, clear=True)
        status_fn()
        after_events = graphs.read_journal(journal, clear=True)
        return {
            "status": "pass",
            **verify_adaptive(
                target_mod,
                max_steps,
                outputs,
                events,
                delay,
                seed=seed,
                after_status_events=after_events,
            ),
        }


def evaluate_dedup(adapter: RunnerAdapter, *, branches=4, jobs=4, delay=40):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = graphs.install_payload(root)
        try:
            outputs = adapter.run_dedup(root, branches, jobs, delay)
        except NotImplementedError as exc:
            return {"status": "unsupported", "reason": str(exc) or "not implemented"}
        events = graphs.read_journal(journal, clear=True)
        return {"status": "pass", **verify_dedup(branches, jobs, outputs, events, delay)}


def evaluate_resources(adapter: RunnerAdapter, *, specs=None, cpus=None, delay=30):
    specs = default_resource_specs() if specs is None else specs
    available = sorted(os.sched_getaffinity(0))
    need = max(4, max(s["cores"] for s in specs.values()))
    if cpus is None:
        if len(available) < need:
            return {"status": "unmeasured", "reason": f"need {need} CPUs, host has {len(available)}"}
        cpus = available[:need]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = graphs.install_payload(root)
        try:
            outputs = adapter.run_resources(root, specs, cpus, delay)
        except NotImplementedError as exc:
            return {"status": "unsupported", "reason": str(exc) or "not implemented"}
        events = graphs.read_journal(journal, clear=True)
        return {"status": "pass", **verify_resources(specs, cpus, outputs, events, delay)}


def evaluate_failures(adapter: RunnerAdapter, *, mode="fail_fast", delay=250):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = graphs.install_payload(root)
        try:
            outputs, failed = adapter.run_failures(root, mode, delay)
        except NotImplementedError as exc:
            return {"status": "unsupported", "reason": str(exc) or "not implemented"}
        events = graphs.read_journal(journal, clear=True)
        return {"status": "pass", **verify_failures(mode, outputs, failed, events, delay)}


def evaluate_takeover(adapter: RunnerAdapter, *, delay=80):
    expected_value = graphs.expected({"target": ()}, {"target": "0"})["target"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = graphs.install_payload(root)
        try:
            output, attempts_reported, status_fn = adapter.run_takeover(
                root, delay, _kill_first_attempt
            )
        except NotImplementedError as exc:
            return {"status": "unsupported", "reason": str(exc) or "not implemented"}
        events = graphs.read_journal(journal, clear=True)
        status_fn()
        after_events = graphs.read_journal(journal, clear=True)
        return {
            "status": "pass",
            **verify_takeover(
                expected_value,
                output,
                attempts_reported,
                events,
                delay,
                after_status_events=after_events,
            ),
        }


def run_suite(adapter: RunnerAdapter, *, probes=8, jobs=4, delay=20):
    """Run every capability check against one candidate adapter."""
    graph = graphs.workload("random", 7, 42)
    try:
        static = {"status": "pass", "passes": graphs.evaluate(adapter.run_static, graph, jobs=2, delay=delay)}
    except NotImplementedError as exc:
        static = {"status": "unsupported", "reason": str(exc) or "not implemented"}
    return {
        "runner": adapter.name,
        "static": static,
        "dynamic": evaluate_dynamic(adapter, probes=probes, jobs=jobs, delay=delay),
        "adaptive": evaluate_adaptive(adapter, delay=delay),
        "dedup": evaluate_dedup(adapter, branches=4, jobs=jobs, delay=max(delay, 30)),
        "resources": evaluate_resources(adapter, delay=delay),
        "fail_fast": evaluate_failures(adapter, mode="fail_fast", delay=max(delay, 250)),
        "continue_on_error": evaluate_failures(adapter, mode="continue", delay=delay),
        "takeover": evaluate_takeover(adapter, delay=max(delay, 60)),
    }


def main():
    from . import adapters

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", choices=["praxic", "native", "poisson"])
    parser.add_argument("--probes", type=int, default=8)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--delay", type=int, default=20)
    args = parser.parse_args()
    if args.runner == "native":
        from .native import NativeAdapter

        adapter = NativeAdapter()
    else:
        adapter = adapters.PraxicAdapter() if args.runner == "praxic" else adapters.PoissonAdapter()
    print(json.dumps(run_suite(adapter, probes=args.probes, jobs=args.jobs, delay=args.delay), indent=2))


if __name__ == "__main__":
    main()

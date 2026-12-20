"""Run independent process, scheduler and end-to-end file graph checks."""

import argparse
import hashlib
import json
import random
import sys
import tempfile
import time
from pathlib import Path

from . import adapters


def workload(shape, size, seed):
    graph = {}
    rng = random.Random(seed)
    for i in range(size):
        if shape == "chain":
            parents = [i - 1] if i else []
        elif shape == "fan":
            parents = [0] if i else []
        elif shape == "diamonds":
            if i % 3:
                parents = [i - i % 3]
            else:
                parents = [i - 2, i - 1] if i else []
        elif shape == "random":
            parents = rng.sample(range(i), rng.randint(0, min(i, 4)))
        elif shape == "wide":
            parents = []
        else:
            raise ValueError(shape)
        graph[f"n{i}"] = tuple(f"n{p}" for p in parents)
    return graph


def expected(graph, seeds):
    values = {}
    for name, parents in graph.items():
        message = (name + ":" + seeds[name]).encode() + b"".join(values[p] for p in parents)
        values[name] = hashlib.sha256(message).digest()
    return values


def normalize_event(item):
    """Accept either dict journal entries or legacy (name, start, end) tuples."""
    if isinstance(item, dict):
        return item
    name, start, end = item
    return {"name": name, "start": start, "end": end, "status": "ok", "pid": None, "affinity": None}


def read_journal(journal: Path, *, clear: bool = False) -> list[dict]:
    events = []
    for item in sorted(journal.iterdir()):
        if item.name.startswith("."):
            continue
        events.append(normalize_event(json.loads(item.read_text())))
        if clear:
            item.unlink()
    return events


def verify(graph, jobs, values, previous, outputs, events, delay):
    """Use only the workload, returned bytes, freshness flags and payload journal."""
    fresh = {name for name in graph if previous.get(name) != values[name]}
    if set(outputs) != set(graph) or any(outputs[k][0] != v for k, v in values.items()):
        raise ValueError("wrong or missing output")
    if any(outputs[k][1] is not (k in fresh) for k in graph):
        raise ValueError("incorrect fresh/reuse report")
    return verify_launches(graph, jobs, fresh, events, delay)


def verify_launches(graph, jobs, fresh, events, delay):
    parsed = [normalize_event(e) for e in events]
    if any(e.get("status", "ok") != "ok" or e.get("end") is None for e in parsed):
        raise ValueError("incomplete or failed launch in successful run")
    spans = {e["name"]: (e["start"], e["end"]) for e in parsed}
    if set(spans) != fresh or len(parsed) != len(fresh):
        raise ValueError("unexpected, duplicate or missing launch")
    edges = []
    latency = []
    for name, (start, end) in spans.items():
        if end - start < delay * 1_000_000 or end <= start:
            raise ValueError("invalid payload duration")
        ready = max((spans[p][1] for p in graph[name] if p in spans), default=None)
        if ready is not None:
            if ready > start:
                raise ValueError("child started before its last parent finished")
            latency.append(start - ready)
        edges.extend([(start, 1), (end, -1)])
    active = peak = 0
    for _, change in sorted(edges):
        active += change
        peak = max(active, peak)
    if peak > jobs:
        raise ValueError("job limit exceeded")
    return {"launches": len(parsed), "peak": peak, "max_child_wait_ns": max(latency, default=None)}


def install_payload(root):
    journal = root / "events"
    journal.mkdir()
    script = root / "work.py"
    script.write_text(
        f"#!{sys.executable}\n"
        + Path(__file__).with_name("payload.py").read_text()
        + f"\nmain(Path({str(journal)!r}))\n"
    )
    script.chmod(0o700)
    return journal


def evaluate(adapter, graph, jobs=2, delay=0, reuse=True):
    if jobs <= 0 or delay < 0 or not graph:
        raise ValueError("expected positive jobs and size and nonnegative delay")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        journal = install_payload(root)
        results = {}
        previous = {}
        seeds = dict.fromkeys(graph, "0")
        for run in ["cold", "warm", "change", "fresh"] if reuse else ["cold"]:
            if run == "change":
                seeds[next(iter(graph))] = "1"
            values = expected(graph, seeds)
            start = time.monotonic_ns()
            outputs = adapter(root, graph, jobs, seeds.copy(), delay, run)
            elapsed = time.monotonic_ns() - start
            events = read_journal(journal, clear=True)
            check = verify(
                graph, jobs, values, {} if run == "fresh" else previous, outputs, events, delay
            )
            results[run] = dict(
                check,
                elapsed_ns=elapsed,
                retained_bytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
            )
            previous = values
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", choices=["bare", "scheduler", "praxic", "native", "poisson"])
    parser.add_argument(
        "--shape", choices=["chain", "fan", "diamonds", "random", "wide"], default="diamonds"
    )
    parser.add_argument("--size", type=int, default=10)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--delay", type=int, default=0, help="milliseconds per payload")
    args = parser.parse_args()
    graph = workload(args.shape, args.size, args.seed)
    if args.runner == "native":
        from .native import NativeAdapter

        run = NativeAdapter().run_static
    else:
        run = getattr(adapters, args.runner)
    results = evaluate(
        run,
        graph,
        args.jobs,
        args.delay,
        args.runner in ("praxic", "native", "poisson"),
    )
    print(json.dumps(dict(vars(args), results=results), indent=2))


if __name__ == "__main__":
    main()

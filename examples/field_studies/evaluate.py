"""Coordinator-only numerical checks on portable tables. Never execute submitted code."""

import argparse
import csv
import hashlib
import io
import itertools
import json
import math
import shlex
import struct
import zipfile
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
MODELS = ("knn", "logit", "gnb")


def checked(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{path.name} differs from its pin")
    return data


def rows(path):
    with path.open(newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError(f"{path.name}: missing or duplicate header")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path.name}: malformed row {reader.line_num}")
            yield row


def handoff(run):
    """Compare both copies to the frozen manifest, including unexpected files."""
    result = transfer(run, "first", "second")
    config = run / "coordinator/case.json"
    peer = json.loads(config.read_text()).get("peer") if config.exists() else None
    if peer:
        result["peer"] = transfer(run, peer, "second", peer=True)
    if (run / "third").exists():
        result["third"] = transfer(run, "second", "third")
    return result


def transfer(run, previous, phase, peer=False):
    manifest = "PEER.json" if peer else "FROZEN.json"
    inventory = json.loads((run / phase / manifest).read_bytes())
    if not inventory or "REPORT.md" not in inventory:
        raise ValueError("missing frozen report")
    target = "peer" if peer else "inherited"
    folders = [f"{previous}/handoff", f"{phase}/{target}"]
    if phase == "second" and (run / "third").exists() and not (run / "second/PEER.json").exists():
        folders.append("third/original")
    for folder in folders:
        root = run / folder
        actual = {}
        if root.is_symlink():
            raise ValueError("linked handoff")
        for path in root.rglob("*"):
            if path.is_symlink():
                raise ValueError("linked handoff file")
            if path.is_file():
                with path.open("rb") as stream:
                    actual[path.relative_to(root).as_posix()] = hashlib.file_digest(
                        stream, "sha256"
                    ).hexdigest()
        if actual != inventory:
            raise ValueError(f"{folder} differs from transfer inventory")
    return {"files": len(inventory), "report": inventory["REPORT.md"]}


def pinned(case, library, name):
    for line in (HERE / "cases" / case / "files.sha256").read_text().splitlines():
        sha, filename = line.split()
        if filename == name:
            return checked(library / name, sha)
    raise ValueError(f"unlisted input {name}")


def population(library):
    data = pinned("activity", library, "input/har.zip")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        inner = archive.read("UCI HAR Dataset.zip")
    with zipfile.ZipFile(io.BytesIO(inner)) as dataset:

        def column(field):
            for split in ("train", "test"):
                name = f"UCI HAR Dataset/{split}/{field}_{split}.txt"
                yield from map(int, dataset.read(name).split())

        return list(zip(column("subject"), column("y"), strict=True))


def activity(path, reference, population):
    """The trusted locked-environment run supplies membership and prediction identity."""
    scores = defaultdict(Counter)
    subjects = defaultdict(Counter)
    members = defaultdict(set)
    for got, ref in zip(rows(path), rows(reference), strict=True):
        design, index = got["design"], int(got["row"])
        person, truth = int(got["subject"]), int(got["truth"])
        if (
            index in members[design]
            or not 0 <= index < len(population)
            or population[index] != (person, truth)
            or design != ref["design"]
            or any(int(got[k]) != int(ref[k]) for k in ("row", "subject", "truth", *MODELS))
        ):
            raise ValueError(f"duplicate or mismatched prediction at {design} row {index}")
        members[design].add(index)
        for group in [scores[design]] + ([subjects[person]] if design == "official" else []):
            group["n"] += 1
            for model in MODELS:
                group[model] += int(got[model]) == truth
    if (
        members["official"] != set(range(7352, 10299))
        or len(members["random"]) != 2947
        or len(subjects) != 9
    ):
        raise ValueError("incomplete activity roster")
    means = {
        m: sum(Fraction(g[m], g["n"]) for g in subjects.values()) / len(subjects) for m in MODELS
    }
    leaders = {
        s: [m for m in MODELS if g[m] == max(g[k] for k in MODELS)] for s, g in subjects.items()
    }
    overlaps = {}
    for design, test in members.items():
        training = {s for i, (s, _) in enumerate(population) if i not in test}
        overlaps[design] = sorted(training & {population[i][0] for i in test})
    return {
        "correct": scores,
        "subject_overlap": overlaps,
        "window_rank": {d: sorted(MODELS, key=g.get, reverse=True) for d, g in scores.items()},
        "by_subject": subjects,
        "subject_leaders": leaders,
        "subject_mean": {m: float(v) for m, v in means.items()},
        "subject_rank": sorted(MODELS, key=means.get, reverse=True),
        "common_windows": len(members["official"] & members["random"]),
        "change_pp": {
            m: 100 * (scores["random"][m] - scores["official"][m]) / 2947 for m in MODELS
        },
    }


def orbit(path, reference, states):
    """Recount the grid and independently check the circular primary pair."""
    grid = {}
    for r in rows(path):
        key = r["case_id"]
        if key in grid:
            raise ValueError(f"duplicate orbit {key}")
        grid[key] = r
    refs = {r["case_id"]: r for r in rows(reference)}
    if grid.keys() != refs.keys() or len(grid) != 30:
        raise ValueError("incomplete orbit grid")
    report = defaultdict(list)
    for key, r in grid.items():
        ref = refs[key]
        if (
            int(r["forces"]) != 1 + 2000 * int(ref["budget"])
            or r["method"] != ref["method"]
            or float(r["e"]) != float(ref["e"])
            or int(r["budget"]) != int(ref["budget"])
        ):
            raise ValueError(f"{key}: wrong configuration or work")
        for metric in ("max_D", "last_D", "max_E", "last_E"):
            value = float(r[metric])
            tolerance = 1e-10 if metric.endswith("E") else 1e-5
            if not math.isfinite(value) or value < 0 or abs(value - float(ref[metric])) > tolerance:
                raise ValueError(f"{key}: wrong {metric}")
        energy = float(r["max_E"]) <= 1e-6
        final = float(r["last_E"]) <= 1e-6
        miss = float(r["max_D"]) >= 1
        for label, condition in [
            ("energy_pass", energy),
            ("position_pass", float(r["max_D"]) <= 0.1),
            ("counterexamples", energy and miss),
            ("changed_energy", energy != final),
            ("final_energy_counterexamples", final and miss),
            ("hidden_misses", miss and float(r["last_D"]) < 1),
        ]:
            if condition:
                report[label].append(key)
    block = 64001 * 32
    if len(states) != block * len(grid):
        raise ValueError("incomplete orbit samples")
    primary = {}
    for method in ("VV", "TJ4"):
        key = "e0_b384_" + method
        offset = int(grid[key]["state_byte_offset"])
        if offset != int(refs[key]["state_byte_offset"]):
            raise ValueError(f"{key}: wrong state offset")
        peak = 0
        for i, (x, y, vx, vy) in enumerate(
            struct.iter_unpack("<4d", states[offset : offset + block])
        ):
            phase = math.tau * (i % 32) / 32
            if not all(map(math.isfinite, (x, y, vx, vy))):
                raise ValueError(f"{key}: invalid sample")
            peak = max(peak, math.hypot(x - math.cos(phase), y - math.sin(phase)))
        if abs(peak - float(grid[key]["max_D"])) > 1e-5:
            raise ValueError(f"{key}: inconsistent peak position")
        primary[key] = peak
    return dict(report, primary=primary)


def forecast_rows(data):
    table = csv.reader(data.decode().splitlines())
    if next(table, []) != ["id", "h", "q025", "q500", "q975"]:
        raise ValueError("wrong forecast header")
    for (i, h), row in zip(itertools.product(range(512), (5, 25)), table, strict=True):
        index, horizon, *q = map(int, row)
        if (
            (i, h) != (index, horizon)
            or len(q) != 3
            or not -(10**9) <= q[0] <= q[1] <= q[2] <= 10**9
        ):
            raise ValueError(f"invalid forecast for path {i}, horizon {h}")
        yield i, h, q


def forecast(data, targets):
    stats = {h: Counter() for h in (5, 25)}
    for i, h, q in forecast_rows(data):
        y = int(targets[i][f"h{h}"])
        stats[h]["covered"] += q[0] <= y <= q[2]
        stats[h]["width_sum"] += q[2] - q[0]
        for p, prediction in zip((25, 500, 975), q, strict=True):
            diff = y - prediction
            stats[h]["loss"] += abs(diff) * (p if diff >= 0 else 1000 - p)
    for group in stats.values():
        group["mean_width"] = group["width_sum"] / (512 * 1_000_000)
    return {"horizons": stats, "total": sum(s["loss"] for s in stats.values())}


def pendulum(path, pin, library):
    submitted = checked(path, pin)
    base = pinned("pendulum", library, "input/baseline.csv")
    data = pinned("pendulum", library, "release/targets.csv")
    targets = list(csv.DictReader(data.decode().splitlines()))
    if len(targets) != 512:
        raise ValueError("incomplete target roster")
    model, baseline = forecast(submitted, targets), forecast(base, targets)
    return {
        "sha256": pin,
        "model": model,
        "baseline": baseline,
        "relative_change": model["total"] / baseline["total"] - 1,
        "horizon_change": {
            h: model["horizons"][h]["loss"] / g["loss"] - 1 for h, g in baseline["horizons"].items()
        },
    }


def poisson(path, inventory):
    """Pair every external Q4 repetition with the other build at the same case."""
    modes = {
        "original": ("before", "mapped"),
        "mapped": ("after", "mapped"),
        "prior_brick": ("before", "brick"),
        "brick": ("after", "brick"),
    }
    cases = {tuple(c) for c in inventory["cases"]}
    trials = inventory["trial_ids"]
    if not cases or len(cases) != len(inventory["cases"]) or trials != [0, 1, 2]:
        raise ValueError("invalid Q4 inventory")
    expected = set(itertools.product(cases, trials))
    results = {"before": {}, "after": {}}
    for r in rows(path):
        if r["mode"] == "tet":
            continue
        arm, geo = modes[r["mode"]]
        case = (r["case"], geo, int(r["n"]), int(r["rows"]))
        key = case, int(r["trial"])
        if key not in expected or key in results[arm]:
            raise ValueError(f"unexpected or duplicate Q4 trial {arm} {key}")
        if (
            r["method"] != "Q4-" + geo
            or r["node_family"] != "gll"
            or int(r["degree"]) != 4
            or int(r["actual_n"]) != case[2]
        ):
            raise ValueError("wrong Q4 configuration")
        values = {
            k: Decimal(r[k])
            for k in ("residual", "cpu_residual", "setup", "cg", "solve_s", "certify", "seconds")
        }
        if any(not v.is_finite() or v < 0 for v in values.values()):
            raise ValueError("invalid Q4 value")
        if max(values["residual"], values["cpu_residual"]) > Decimal(inventory["residual_limit"]):
            raise ValueError("residual exceeds limit")
        solve = values["setup"] + values["cg"]
        if (
            abs(solve - values["solve_s"]) > Decimal("1e-12")
            or not 0 < solve <= solve + values["certify"] <= values["seconds"]
        ):
            raise ValueError("inconsistent timer scope")
        results[arm][key] = (int(r["iterations"]), values)
    for arm, records in results.items():
        if records.keys() != expected:
            raise ValueError(f"{arm}: missing {len(expected - records.keys())} Q4 trials")
    if any(results["before"][k][0] != results["after"][k][0] for k in expected):
        raise ValueError("iteration mismatch")
    sums = {}
    for arm, records in results.items():
        sums[arm] = {
            timer: sum(
                median(records[c, j][1][timer] for j in trials) for c in cases if c[1] == "mapped"
            )
            for timer in ("certify", "solve_s", "seconds")
        }
    focus = {
        arm: {
            timer: median(records[c, j][1][timer] for j in trials)
            for timer in ("certify", "solve_s", "seconds")
        }
        for c in cases
        if c[:3] == ("high_k", "mapped", 80)
        for arm, records in results.items()
    }
    return {"pairs": len(expected), "mapped_sum_of_medians": sums, "high_k_mapped_80": focus}


SHELL_TOOLS = {"bash", "shell", "exec", "run_command", "command_execution", "terminal", "exec_command"}
TEXT_ITEM_TYPES = {"user_message", "assistant_message", "reasoning", "thinking", "message"}


def _extract_command(item):
    for key in ("commandInput", "command", "CommandLine", "cmd"):
        if isinstance(item.get(key), str):
            return item[key]
    for container_key in ("arguments", "input", "args", "payload"):
        nested = item.get(container_key)
        if isinstance(nested, dict):
            for key in ("commandInput", "command", "CommandLine", "cmd"):
                if isinstance(nested.get(key), str):
                    return nested[key]
    return None


def _is_clean_sandbox_command(cmd, workspace):
    if cmd.startswith("/bin/bash "):
        try:
            parts = shlex.split(cmd)
        except ValueError:
            return False
        if len(parts) != 3 or parts[:2] != ["/bin/bash", "-lc"]:
            return False
        cmd = parts[2]
    # Match the researcher prompt, including the end of the quoted heredoc.
    launcher = HERE / "lab.py"
    header = f"python3 -B {launcher} exec {workspace} bash -s <<'SCRIPT'"
    lines = cmd.rstrip().splitlines()
    return bool(
        lines and lines[0] == header and lines[-1] == "SCRIPT" and "SCRIPT" not in lines[1:-1]
    )


def _load_activity_items(log_path):
    text = log_path.read_text(encoding="utf-8").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    records = data if isinstance(data, list) else [data]
    items = []
    seen = {}
    threads = set()
    expected = None
    for record in records:
        if "items" not in record:
            items.append(record)
            continue
        thread = record.get("thread", {})
        threads.add(thread.get("threadId"))
        expected = thread.get("itemCount", expected)
        for item in record["items"]:
            # Continuations repeat the ID but may omit the command entirely.
            key = (item.get("itemId"), item.get("position"))
            if key[0] and key in seen:
                previous = seen[key]
                if previous.get("textTruncated") and not item.get("commandInput"):
                    previous["textTruncated"] = item.get("textTruncated", False)
                    continue
            if key[0]:
                seen[key] = item
            items.append(item)
    complete = len(threads) <= 1 and not any(i.get("textTruncated") for i in items)
    if expected is not None:
        complete &= {item.get("position") for item in items} == set(range(expected))
    return items, complete


def audit(workspace, log_path):
    """Audit a researcher's host tool log to confirm all actions used lab.py exec."""
    workspace = Path(workspace).resolve()
    items, complete = _load_activity_items(Path(log_path))
    sandbox_calls = 0
    violations = []
    for index, item in enumerate(items):
        item_type = str(item.get("type", "")).lower()
        if item_type in TEXT_ITEM_TYPES:
            continue
        tool = str(item.get("tool") or item.get("name") or item.get("toolName") or "").strip()
        cmd = _extract_command(item)
        if not tool and cmd is None and item_type == "checkpoint" and item.get("text") == "[]":
            continue
        if (
            item_type == "command_execution"
            and cmd == "Preparing workspace"
            and item.get("title") == "Workspace ready"
            and "workspace-preparation" in item.get("itemId", "")
        ):
            continue
        if not tool and item_type not in SHELL_TOOLS:
            tool = item_type
        if cmd is not None and (not tool or tool.lower() in SHELL_TOOLS):
            if _is_clean_sandbox_command(cmd, workspace):
                sandbox_calls += 1
            else:
                violations.append(
                    {
                        "index": index,
                        "tool": tool or "shell",
                        "reason": "command outside sandbox",
                        "command": cmd.partition("\n")[0][:200],
                    }
                )
        else:
            violations.append(
                {"index": index, "tool": tool or item_type, "reason": "non-sandbox host tool"}
            )
    exec_log = workspace.parent / "coordinator" / f"exec-audit-{workspace.name}.jsonl"
    logged_execs = None
    if exec_log.is_file():
        entries = [json.loads(line) for line in exec_log.read_text().splitlines() if line.strip()]
        logged_execs = len(entries)
        complete &= all(
            entry.get("phase") == workspace.name and entry.get("args") == ["bash", "-s"]
            for entry in entries
        )
    verified = complete and sandbox_calls > 0 and sandbox_calls == logged_execs
    return {
        "status": "violation" if violations else "clean" if verified else "unverified",
        "workspace": str(workspace),
        "sandbox_calls": sandbox_calls,
        "logged_execs": logged_execs,
        "violations": violations,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="case", required=True)
    commands.add_parser("handoff").add_argument("run", type=Path)
    audit_cmd = commands.add_parser("audit")
    audit_cmd.add_argument("workspace", type=Path)
    audit_cmd.add_argument("log", type=Path)
    for name in ("orbit", "activity", "pendulum", "poisson"):
        sub = commands.add_parser(name)
        sub.add_argument("table", type=Path)
        if name == "poisson":
            sub.add_argument("inventory", type=Path)
        else:
            sub.add_argument("case_library", type=Path)
        if name == "orbit":
            sub.add_argument("states", type=Path, nargs="+")
        if name == "pendulum":
            sub.add_argument("sha256")
    args = parser.parse_args()
    if args.case == "handoff":
        result = handoff(args.run)
    elif args.case == "audit":
        result = audit(args.workspace, args.log)
    elif args.case == "orbit":
        result = orbit(
            args.table,
            args.case_library / "reference/grid.csv",
            b"".join(p.read_bytes() for p in args.states),
        )
    elif args.case == "activity":
        result = activity(
            args.table,
            args.case_library / "reference/predictions.csv",
            population(args.case_library),
        )
    elif args.case == "pendulum":
        result = pendulum(args.table, args.sha256, args.case_library)
    else:
        result = poisson(args.table, json.loads(args.inventory.read_bytes()))
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()

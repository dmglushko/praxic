"""Reopen Poisson campaign stores and native receipts, including negative controls."""

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path
from statistics import median

from praxic_evidence import dispatch, flow_cache, performance, poisson_check
from praxic_evidence.engines import receipts
from praxic_evidence.graph import View
from praxic_evidence.poisson import ceil_ppb
from praxic_evidence.records import require
from praxic_evidence.science import Science
from praxic_evidence.store import Store, parse

from . import control, numerical, parallel

# Managers in the saved comparison. Their launchers remain on dm/lean-workflow-managers.
MANAGERS = ("poisson", "parsl", "snakemake", "redun", "nextflow", "aiida")
TOOLS = ("adiak", "hwloc", "reframe", "spack")
SOLVE = "p2_solve_native"
CHILDREN = {"p2_build_solution", "p2_diff_solution", "p2_assess"}
BRANCH = CHILDREN | {SOLVE}


def read(path):
    return json.loads(path.read_bytes())


def profiles():
    for k in range(len(TOOLS) + 1):
        for names in itertools.combinations(TOOLS, k):
            yield "+".join(names) or "bare", set(names)


def output(store, job, name):
    return parse(store.blob(store.get(job["outputs"][name])["blob"]))


def graph(store, summary, engine, *, check_native=True):
    """Treat the portable record as primary and all sidecar results as assertions."""
    report = dispatch.inspect_run(store, summary["id"])
    nodes = report["nodes"]
    require(
        report["engine"] == engine
        and all(summary[k] == report[k] for k in ("engine", "submission", "version", "elapsed_ns")),
        "Inconsistent run headers",
    )
    for flag in ("fresh", "cached", "duplicate"):
        require(
            {k for k, v in nodes.items() if v[flag]} == set(summary[flag]), f"Wrong {flag} list"
        )
    if check_native:
        attempt = store.root / summary["attempt"]
        count = receipts.check(store, report, attempt)
        if len(nodes) == 14:
            require(count == 24, "Wrong screened-slab graph")
    require(
        set(summary["rows"]) == {d for d in ("1", "2") if f"p{d}_assess" in nodes}
        and "2" in summary["rows"],
        "Incomplete scientific readings",
    )
    for d, row in summary["rows"].items():
        poisson_check.check(store, report, int(d))
        prefix = f"p{d}_"
        job = nodes[prefix + "solve_native"]
        assess = nodes[prefix + "assess"]
        meta = output(store, job, "solver-meta.json")
        metric = output(store, assess, "metrics.json")
        require(
            job["outputs"]["solver-meta.json"] == row["solver_meta"]
            and job["execution"] == row["execution"]
            and assess["outputs"]["metrics.json"] == row["metrics_artifact"]
            and meta["affinity"] == job["facts"]["affinity"]
            and all(row[k] == v for k, v in metric.items())
            and row["degree"] == int(d)
            and row["l2_rel_ceil_ppb"] == ceil_ppb(metric["l2_rel"])
            and metric["passes"] == int(row["l2_rel_ceil_ppb"] <= metric["limit_ppm"] * 1000)
            and row["fresh"] == job["fresh"]
            and row["solver_elapsed_ns"] == (meta["elapsed_ns"] if job["fresh"] else None),
            f"Inconsistent P{d} reading",
        )
        names = {
            "mesh": "import_mesh",
            "stats": "mesh_stats",
            "problem": prefix + "assemble_native",
            "solver_result": prefix + "solve_native",
            "solution": prefix + "build_solution",
            "diff": prefix + "diff_solution",
        }
        require(
            {k: store.get(nodes[v]["outputs"]["out.h5"])["blob"] for k, v in names.items()}
            == row["sha256"],
            "File identities disagree",
        )
    return report


def reframe(store, record, status, samples):
    check = store.get(record)
    result = json.loads(store.blob(check["output"]))
    data = json.loads(store.blob(check["input"]))
    if "samples" in check:
        performance.inspect_check(store, record)
        require(
            [v["measurement"] for v in check["samples"]] == [v["solver_meta"] for v in samples],
            "ReFrame used a different requesting step",
        )
    else:
        require(
            check["parents"] == sorted(row["execution"] for row in samples),
            "Inconsistent legacy timing receipts",
        )
    require(
        result["status"] == status
        and check["passed"] == (status == "pass")
        and result["input_sha256"] == check["input"]
        and len(data["samples"]) == len(samples),
        "Invalid performance record",
    )
    for declared, row in zip(data["samples"], samples, strict=True):
        require(
            row["execution"] == declared["id"]
            and declared["fresh"] == row["fresh"]
            and declared["seconds"] == (row["solver_elapsed_ns"] / 1e9 if row["fresh"] else None),
            "ReFrame used the wrong sample",
        )
    if status == "ineligible":
        require(check["native"] is None and not result["observed"], "Timed a cached result")
    else:
        require(check["native"] == result["report_sha256"], "ReFrame report digest changed")
        native = json.loads(store.blob(check["native"]))
        (run,) = native["runs"]
        require(
            run["num_failures"] == int(status == "fail")
            and run["num_cases"] == 1
            and all(
                obs["id"] == row["execution"] and obs["seconds"] == row["solver_elapsed_ns"] / 1e9
                for obs, row in zip(result["observed"], samples, strict=True)
            ),
            "ReFrame sessions disagree",
        )


def observations(store, job, requested):
    facts = job["facts"]
    meta = output(store, job, "solver-meta.json")
    actual = {k for k in ("hwloc", "spack") if k in facts}
    if "adiak" in meta:
        actual.add("adiak")
    require(actual == requested - {"reframe"}, "Unexpected observer set")
    if "hwloc" in actual:
        require(facts["hwloc"]["affinity"] == meta["affinity"], "hwloc binding mismatch")
    if "adiak" in actual:
        obs = meta["adiak"]
        hashes = set(obs["library_digests"].values())
        require(
            obs["pid"] == meta["pid"]
            and obs["executable_digest"] == meta["executable_digest"]
            and set(facts["libraries"].values()) <= hashes,
            "Different loaded libraries",
        )
    if "spack" in actual:
        identity = facts["spack"]
        require(
            identity["applicable"] is True
            and len(identity["packages"]) == 5
            and identity["observed"]["executable_digest"] == meta["executable_digest"]
            and job["decision"]["match"]["spack.spec_digest"] == identity["spec_digest"],
            "Unbound Spack observation",
        )
    if {"spack", "adiak"} <= actual:
        planned = {
            item["sha256"]: Path(item["path"]).name
            for mapping in (
                identity["observed"]["libraries"],
                identity["help_probe"]["additional_libraries"],
            )
            for item in mapping.values()
        }
        measured = {v: Path(k).name for k, v in obs["library_digests"].items()}
        return {
            "common_digests": len(set(planned) & set(measured)),
            "setup_only": sorted(planned[k] for k in planned.keys() - measured.keys()),
            "solve_exit_only": sorted(measured[k] for k in measured.keys() - planned.keys()),
        }


def pair(root, engine, tools, baseline):
    data = read(root / "pair.json")
    require(set(data["tools"]) == tools and data["engine"] == engine, "Profile mismatch")
    require(
        set(data["rejected_pairs"])
        == {"diff+diff_info", "problem", "solver_result", "solution", "diff_info"},
        "Missing negative test",
    )
    store = Store(root)
    overlap = []
    before = graph(store, data["cold"], engine)
    after = graph(store, data["warm"], engine)
    require(len(before["nodes"]) == len(after["nodes"]) == 14, "Expected 14 jobs")
    for name, first in before["nodes"].items():
        second = after["nodes"][name]
        require(
            first["fresh"]
            and second["cached"]
            and not second["duplicate"]
            and second["elapsed_ns"] is None
            and first["execution"] == second["execution"]
            and first["producer"] == second["producer"]
            and first["request"] != second["request"],
            "Wrong scientific producer on replay",
        )
    for d in ("1", "2"):
        for key in ("cold", "warm"):
            actual = data[key]["rows"][d]
            reference = baseline["cold"]["rows"][d]
            require(
                actual["sha256"] == reference["sha256"]
                and actual["limit_ppm"] == baseline["limit_ppm"]
                and all(
                    float(actual[k]) == reference[k]
                    for k in ("h1_rel", "l2_rel", "energy_rel", "n_elements", "n_nodes")
                ),
                "Poisson reference mismatch",
            )
        job = before["nodes"][f"p{d}_solve_native"]
        extra = observations(store, job, tools)
        if extra:
            overlap.append(extra)
    if "reframe" in tools:
        for phase, kind, expected in (("cold", "fresh", "pass"), ("warm", "cached", "ineligible")):
            reframe(store, data["tools"]["reframe"][kind], expected, [data[phase]["rows"]["2"]])
    stage_ns = {name: job["elapsed_ns"] for name, job in before["nodes"].items()}
    return {
        "engine": engine,
        "command_ns": stage_ns,
        "version": before["version"],
        "profile": root.name,
        "placement": before["placement"],
        "cold_id": before["id"],
        "warm_id": after["id"],
        "cold_ns": before["elapsed_ns"],
        "warm_ns": after["elapsed_ns"],
        "common_libraries": overlap,
        "affinity": before["nodes"][SOLVE]["facts"]["affinity"],
    }


def observer_cost(root, baseline):
    """Reconstruct paired solver intervals and check the external observer timers."""
    data = read(root / "pairs.json")
    require(len(data) > 0 and len(data) % 2 == 0, "Incomplete observer pairs")
    rows = []
    identities = set()
    executions = set()
    for i, pair_data in enumerate(data):
        order = ["plain", "adiak"] if i % 2 == 0 else ["adiak", "plain"]
        require(pair_data["order"] == order, "Expected alternating probe order")
        store = Store(root / f"pair-{i + 1}")
        durations = {}
        previous = None
        graphs = []
        for label in order:
            summary = pair_data[label]
            report = graph(store, summary, "local")
            job = report["nodes"][SOLVE]
            tools = {"spack", "hwloc"} | ({"adiak"} if label == "adiak" else set())
            observations(store, job, tools)
            sample = performance.sample(store, report)
            facts = sample["facts"]
            require(
                summary["rows"]["2"]["sha256"] == baseline["cold"]["rows"]["2"]["sha256"]
                and sample["fresh"]
                and sample["execution"] not in executions
                and facts["topology"] == pair_data["topology"]
                and facts["software"] == pair_data["spec"],
                "Different numerical output, earlier observation or changed software",
            )
            if previous:
                require(
                    [k for k in performance.MATCH if previous[k] != facts[k]] == ["instrumentation"]
                    and not pair_data["match"]["eligible"]
                    and all(
                        node["cached"]
                        for name, node in report["nodes"].items()
                        if name not in BRANCH
                    ),
                    "The control changed more than instrumentation",
                )
            previous = facts
            identities.add((tuple(facts["affinity"]), facts["topology"], facts["software"]))
            executions.add(sample["execution"])
            durations[label + "_ns"] = sample["elapsed_ns"]
            durations[label + "_wrapper_ns"] = job["elapsed_ns"]
            graphs.append(report["id"])
        reframe(store, pair_data["check"], "pass", [pair_data["adiak"]["rows"]["2"]])
        for key in ("hwloc_ns", "spack_ns", "reframe_ns"):
            require(type(pair_data[key]) is int and pair_data[key] > 0, "Invalid observer timer")
            durations[key] = pair_data[key]
        rows.append({"order": order, "graphs": graphs, **durations})
    require(len(identities) == 1, "The allocation or software changed between pairs")
    ((cpus, topology, software),) = identities
    return {"cpus": cpus, "topology": topology, "software": software, "pairs": rows}


def matrix(root, baseline):
    rows = []
    for manager in MANAGERS:
        for name, tools in profiles():
            rows.append(pair(root / manager / name, manager, tools, baseline))
        print(f"Audited 16 {manager} profiles", flush=True)
    require(
        len({r[k] for r in rows for k in ("cold_id", "warm_id")}) == 2 * len(rows),
        "Repeated submissions in the matrix",
    )
    return rows


def batch(root, engine):
    store = Store(root / "project")
    data = read(root / "batch.json")
    record = store.get(data["record"])
    files = record["receipts"]
    result = json.loads(store.blob(files["result.json"]))
    live = json.loads(store.blob(files["running.json"]))
    submission = json.loads(store.blob(files["submission.json"]))
    require(
        data["completed"] == result
        and data["running"] == live
        and result["job_state"] == ["COMPLETED"]
        and live["job_state"] == ["RUNNING"]
        and result["exit_code"] == 0
        and result["restart_cnt"] == 0
        and result["cpus"] == 1
        and all(result[k] == live[k] for k in ("sluid", "start_time", "name", "job_id"))
        and result["job_id"] == submission["job_id"]
        and store.blob(files["launches"]).decode().splitlines() == [str(result["job_id"])],
        "Unverified Slurm recovery",
    )
    retained = {}
    if "controller.conf" in files:
        config = store.blob(files["controller.conf"]).decode().splitlines()
        retained = json.loads(store.blob(files["retained.json"]))
        require(
            retained["completed"] == result
            and retained["delay_ns"] >= 15_000_000_000
            and "MinJobAge = 3600 sec" in config
            and f"SLURM_VERSION = {result['version']}" in config,
            "Unverified Slurm job retention",
        )
    summary = data["graph"]
    report = graph(store, summary, engine, check_native=False)
    require(len(summary["fresh"]) == 9 and record["parents"] == [report["id"]], "Wrong batch graph")
    receipt = next(
        p for p in (store.root / "dispatch").glob("*/attempt-*") if (p / "manager.log").exists()
    )
    receipts.check(store, report, receipt)
    observations(store, report["nodes"][SOLVE], {"adiak", "hwloc"})
    return {
        "sluid": result["sluid"],
        "version": result["version"],
        "run": report["id"],
        "job": record["id"],
        "launches": 1,
        "delay_ns": retained.get("delay_ns"),
    }


def acceptance(root, engine):
    data = read(root / "acceptance.json")
    require(data["engine"] == engine, "Wrong manager")
    ids = []

    def reopen(case, row, expected=None, *, tools=("hwloc", "adiak")):
        store = Store(root / case)
        report = graph(store, row, engine, check_native="attempt" in row)
        require(len(report["nodes"]) == 9, "Incomplete P2 graph")
        if expected is not None:
            require(set(row["fresh"]) == expected, f"Unexpected reruns in {case}")
        ids.append(row["id"])
        job = report["nodes"][SOLVE]
        observations(store, job, set(tools))
        return job

    recovery = data["recover"]
    store = Store(root / "recover")
    solve = reopen("recover", recovery["result"], CHILDREN)
    attempts = [a for a in View(store).by_kind["attempt"] if a["study"].endswith("/" + SOLVE)]
    failure = store.get(recovery["failure"])
    require(
        solve["duplicate"]
        and not solve["cached"]
        and solve["elapsed_ns"] is None
        and len(attempts) == 1
        and attempts[0]["id"] == store.get(solve["execution"])["attempt"]
        and failure["submission"] == recovery["result"]["submission"]
        and output(store, solve, "solver-meta.json")["pid"] == recovery["interrupted"]["solver"],
        "Could not verify interrupted solver",
    )
    edits = data["edits"]
    original = reopen("edits", edits["baseline"])
    revised = reopen("edits", edits["binary"], BRANCH)
    require(
        original["execution"] != revised["execution"] and len(set(edits["solver_digests"])) == 2,
        "Solver did not change",
    )
    for name in ("analysis", "threshold", "restored"):
        item = reopen("edits", edits[name], set() if name == "restored" else {"p2_assess"})
        require(item["execution"] == original["execution"], "Lost original solver")
    require(
        edits["threshold"]["rows"]["2"]["passes"] == 0
        and edits["analysis"]["rows"]["2"]["passes"] == 1,
        "Threshold did not change",
    )
    libs = data["libraries"]
    store = Store(root / "libraries")
    standard = reopen("libraries", libs["openblas"])
    alternative = reopen("libraries", libs["netlib"], BRANCH)
    restored = reopen("libraries", libs["restored"], set())
    require(restored["execution"] == standard["execution"], "Failed to restore BLAS producer")
    left, right = [flow_cache.identity(store.get(r["request"])) for r in (standard, alternative)]
    require(
        [k for k in left if left[k] != right[k]] == ["conditions"]
        and all(
            standard["facts"]["libraries"][lib] != alternative["facts"]["libraries"][lib]
            for lib in ("libblas.so.3", "liblapack.so.3")
        ),
        "Confounded library change",
    )
    cpu = data["placement"]
    accuracy = reopen("placement", cpu["accuracy"])
    warm = reopen("placement", cpu["other_cpu"], set())
    fixed = [reopen("placement", cpu[k], BRANCH) for k in ("strict", "strict_other")]
    require(
        warm["execution"] == accuracy["execution"]
        and warm["facts"] == accuracy["facts"]
        and warm["allocation"]["affinity"] != warm["facts"]["affinity"]
        and fixed[0]["facts"]["affinity"] != fixed[1]["facts"]["affinity"]
        and not cpu["match"]["eligible"]
        and cpu["vary"]["eligible"],
        "Placement mismatch",
    )
    bench = data["benchmark"]
    samples = []
    for i, row in enumerate(bench["repetitions"]):
        fresh = reopen("benchmark", row, {SOLVE} if i else None)
        require(fresh["fresh"], "Invalid timing")
        samples.append(row["rows"]["2"])
    require(
        len({s["execution"] for s in samples}) == 3 and not bench["duplicate"]["eligible"],
        "Repeated an execution in the benchmark",
    )
    for name, status in (("allow", "pass"), ("reject", "fail")):
        reframe(Store(root / "benchmark"), bench["reframe"][name]["evidence"], status, samples)
    if "mixed" in bench:
        mixed = bench["mixed"]
        plain = reopen("benchmark", mixed["plain"], BRANCH, tools=("hwloc",))
        require(
            plain["fresh"]
            and not mixed["decision"]["eligible"]
            and mixed["decision"]["reasons"] == ["sample 1 differs on instrumentation"],
            "Adiak and plain timings compared as equivalent",
        )
        reframe(
            Store(root / "benchmark"),
            mixed["evidence"],
            "ineligible",
            [samples[0], mixed["plain"]["rows"]["2"]],
        )
    parents, refined = [], []
    for entry in data["adaptive"]:
        row = entry["result"]
        reopen("adaptive", row)
        sub = Store(root / "adaptive").get(row["submission"])
        require(sub["parents"] == parents, "Broken refinement link")
        metric = row["rows"]["2"]
        parents = [metric["metrics_artifact"]]
        refined.append(metric["l2_rel_ceil_ppb"])
    require(
        len(refined) > 1 and min(refined[:-1]) > 100000 >= refined[-1],
        "Did not refine until passing",
    )
    reference = libs["openblas"]["rows"]["2"]
    changed = libs["netlib"]["rows"]["2"]
    require(len(ids) == len(set(ids)), "Reused a submission")
    return {
        "graphs": ids,
        "refined_ppb": refined,
        "fresh_after_binary": edits["binary"]["fresh"],
        "fresh_after_analysis": edits["analysis"]["fresh"],
        "solver_attempts": len(attempts),
        "repeat_executions": [s["execution"] for s in samples],
        "instrumentation": bench.get("mixed", {}).get("decision"),
        "cpu_match": cpu["match"],
        "cpu_vary": cpu["vary"],
        "l2_rel": [reference["l2_rel"], changed["l2_rel"]],
        "changed_files": sorted(
            k for k in reference["sha256"] if reference["sha256"][k] != changed["sha256"][k]
        ),
    }


def handoff(root):
    key = (root / "conclusion.id").read_text().strip()
    science = Science(root)
    snapshot = (root.parent / "evidence/inventory.sha256").read_text().strip()
    graph = science.trace(key, snapshot=snapshot)
    require(graph["objects"][key]["status"] == "supported", "Unsupported finding")
    record = next(r for r in graph["objects"].values() if r["role"] == "Experiment")
    rows = science.manifest(record["id"])["metrics"]
    for row in rows:
        require(
            row["execution"] in graph["records"]
            and row["manager_run"] in graph["records"]
            and key in science.impact(row["execution"])["records"],
            "Missing links to evidence or dependents",
        )
    return {
        "snapshot": snapshot,
        "conclusion": key,
        "table": record["table"],
        "records": len(graph["records"]),
        "types": dict(Counter(science[k]["kind"] for k in graph["records"])),
        "rows": rows,
    }


def replay(root, evidence, toolchain):
    """Confirm both the conditional result and the separate strict-equality control."""
    data = read(root / "evidence/report.json")
    key, pin = evidence["conclusion"], evidence["snapshot"]
    require(data["downstream"] == key and data["trace"]["snapshot"] == pin, "Wrong proof study")
    science = Science(root / "handoff")
    audit = science.replay(key, snapshot=pin, toolchain=toolchain)
    control = science.replay(data["false_threshold"], snapshot=pin, toolchain=toolchain)
    proofs = {item["id"]: item for item in audit["proofs"]}
    original, alternative, final, negative = (
        data["proofs"][name]["id"]
        for name in ("first", "alternative", "downstream", "false_threshold")
    )
    require(
        audit["ok"]
        and audit["live"]["supported"]
        and audit["lean_runs"] == 3
        and set(proofs) == {original, alternative, final}
        and all(p["outcome"] == "confirmed_accepted" for p in proofs.values())
        and proofs[original]["blocked_by"] == [data["assumptions"]["exact"]]
        and data["assumptions"]["upper"] in proofs[alternative]["using"]
        and proofs[alternative]["current"]
        and proofs[final]["current"]
        and control["ok"]
        and control["lean_runs"] == 1
        and not control["live"]["supported"]
        and [p["id"] for p in control["proofs"]] == [negative]
        and control["proofs"][0]["outcome"] == "confirmed_rejected",
        "Fresh Lean checks disagree with the reported proofs",
    )
    return {"conclusion": audit, "control": control}


def timing(root, baseline):
    settings = read(root / "campaign.json")["settings"]
    timings = {}
    for manager in settings["engines"]:
        rows = []
        for i in range(settings["rounds"]):
            directory = root / f"round-{i + 1}" / manager
            if manager == "native":
                raw = read(directory / "control.json")
                entry = {}
                for phase in ("cold", "warm"):
                    entry[phase + "_ns"] = raw[phase].pop("elapsed_ns")
                    require(raw[phase] == baseline[phase], "Native baseline changed")
                    entry[phase + "_native"] = control.verify(
                        directory / phase, baseline[phase]["rows"], warm=phase == "warm"
                    )
            else:
                entry = pair(directory / "bare", manager, set(), baseline)
                require(entry["affinity"] == settings["cpus"], "Timing CPU changed")
                if entry["placement"] is not None:
                    require(
                        entry["placement"]["coordinator_affinity"] == settings["cpus"]
                        and entry["placement"]["effective_jobs"] == 1,
                        "Coordinator changed",
                    )
            rows.append(entry)
        timings[manager] = {"samples": rows}
        for phase in ("cold", "warm"):
            seconds = [entry[phase + "_ns"] / 1e9 for entry in rows]
            timings[manager][phase] = {
                "min": min(seconds),
                "median": median(seconds),
                "max": max(seconds),
            }
    return timings


def overlap(root, manager):
    store = Store(root)
    data = read(root / "overlap.json")
    durations = []
    executions = set()
    for entry in data["pairs"]:
        summary = entry["summary"]
        report = graph(store, summary, manager)
        require(store.get(report["submission"])["jobs"] == 2, "Wrong job limit")
        require(
            report["placement"]["coordinator_affinity"] == data["cpus"]
            and report["placement"]["effective_jobs"]
            == (1 if manager in ("aiida", "poisson") else 2),
            "Unexpected manager CPU binding or job limit",
        )
        starts, ends = [], []
        for degree in ("1", "2"):
            job = report["nodes"][f"p{degree}_solve_native"]
            observations(store, job, {"hwloc", "adiak"})
            meta = output(store, job, "solver-meta.json")
            require(
                job["fresh"] and meta["affinity"] == data["cpus"] and meta["threads"] == 1,
                "Unexpected CPU binding or cached solve",
            )
            starts.append(meta["started_monotonic_ns"])
            ends.append(starts[-1] + meta["elapsed_ns"])
            executions.add(job["execution"])
        duration = max(0, min(ends) - max(starts))
        require(entry["overlap_ns"] == duration, "Inconsistent launch-to-wait intervals")
        durations.append(duration)
    require(len(executions) == 6 and len(durations) == 3, "Missing or duplicated solver run")
    return {
        "graphs": [entry["summary"]["id"] for entry in data["pairs"]],
        "overlap_ns": durations,
        "executions": sorted(executions),
        "affinity": data["cpus"],
    }


def switches(root):
    store = Store(root)
    data = read(root / "switch.json")
    original, runs = {}, []
    for summary in data["runs"]:
        report = graph(store, summary, summary["engine"])
        producer = {key: v["execution"] for key, v in report["nodes"].items()}
        if not original:
            require(len(summary["fresh"]) == 14, "Missing first executions")
            original = producer
        else:
            require(
                producer == original
                and len(summary["cached"]) == 14
                and not summary["fresh"]
                and not summary["duplicate"],
                "Changed a producer during the manager switch",
            )
        runs.append(
            {"engine": report["engine"], "run": report["id"], "cached": len(summary["cached"])}
        )
    require({item["engine"] for item in runs} == set(MANAGERS), "Missing manager")
    return runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--skip-timing", action="store_true")
    parser.add_argument("--extra", action="store_true", help="Check manager switching and overlap")
    parser.add_argument(
        "--parallel", nargs="?", const="parallel", help="Check the four-mesh campaign folder"
    )
    parser.add_argument(
        "--grouped", action="store_true", help="Also verify one-stage native sweeps"
    )
    parser.add_argument("--toolchain", type=Path, help="Replay all four proof submissions in Lean")
    parser.add_argument("--cost", action="store_true", help="Verify paired observer timings")
    parser.add_argument("--hdf5", action="store_true", help="Reassemble each recorded system")
    args = parser.parse_args()
    root = args.lab.resolve()
    revisions = {
        name: read(root / name / "campaign.json") for name in ("matrix", "batch", "acceptance")
    }
    baseline = read(Path(revisions["matrix"]["settings"]["native"]))
    require(baseline["cold"]["rows"] == baseline["warm"]["rows"], "Native reference changed")
    result = {
        "native": baseline,
        "campaigns": revisions,
        "matrix": matrix(root / "matrix", baseline),
        "acceptance": {},
        "batch": {},
    }
    for manager in MANAGERS:
        result["batch"][manager] = batch(root / "batch" / manager, manager)
        result["acceptance"][manager] = acceptance(root / "acceptance" / manager, manager)
        print(f"Verified {manager} recovery, perturbations, repetitions and refinement", flush=True)
    result["handoff"] = handoff(root / "handoff")
    if args.toolchain:
        result["replay"] = replay(root, result["handoff"], args.toolchain)
    if args.extra:
        result["overlap"] = {m: overlap(root / "overlap" / m, m) for m in MANAGERS}
        revisions["overlap"] = read(root / "overlap/campaign.json")
        result["switch"] = switches(root / "switch")
    if args.parallel:
        location = root / args.parallel
        revisions["parallel"] = read(location / "campaign.json")
        require(revisions["parallel"]["settings"]["mode"] == "parallel", "Wrong graph campaign")
        result["parallel_directory"] = args.parallel
        result["parallel"] = parallel.audit(location, result["handoff"]["rows"][1:])
    if args.grouped:
        location = root / "grouped"
        revisions["grouped"] = read(location / "campaign.json")
        require(revisions["grouped"]["settings"]["mode"] == "grouped", "Wrong grouped campaign")
        result["grouped"] = parallel.audit(location, result["handoff"]["rows"][1:])
    if args.cost:
        result["cost"] = observer_cost(root / "cost", baseline)
    if not args.skip_timing:
        result["timing"] = timing(root / "timing", baseline)
        revisions["timing"] = read(root / "timing/campaign.json")
    if args.hdf5:
        result["numerical"] = numerical.audit_all(root, result)
        print(f"Numerical checks by degree {result['numerical']['counts']}", flush=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False, sort_keys=True) + "\n")
    print(
        f"Verified {len(result['matrix'])} profiles, {len(result['batch'])} Slurm jobs, "
        f"{result['handoff']['records']} records in the conclusion trace"
    )


if __name__ == "__main__":
    main()

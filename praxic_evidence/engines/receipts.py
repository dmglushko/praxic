"""Cross-check scheduler-specific raw evidence without importing a workflow manager.

Only the local runner still executes plans. Receipts saved by the retired
Parsl, Snakemake, redun, Nextflow, AiiDA and Poisson adapters, including their
local Slurm fixture runs, stay readable and are checked here offline.
"""

import csv
import json
import math
import re
import sqlite3
import zipfile
from contextlib import closing

from praxic_evidence.engines import (
    nextflow_slurm,
    parse_plan,
    parsl_slurm,
    slurm_bridge,
    snakemake_slurm,
)
from praxic_evidence.records import nonempty, require
from praxic_evidence.store import canonical, digest, parse


def _ids(nodes, field):
    ids = {key: value[field] for key, value in nodes.items()}
    require(len(set(ids.values())) == len(ids), f"Repeated {field}")
    return ids


def _edges(plan, ids):
    return {(ids[n.id], ids[dep]) for n in plan.nodes for dep in n.deps}


def _command(argv):
    return digest(json.dumps(argv, separators=(",", ":")).encode())


def parsl(folder, plan, engine):
    ids = _ids(engine["nodes"], "task_id")
    log = (folder / engine["log"]).read_text()
    actual = {(int(a), int(b)) for a, b in re.findall(r"Task (\d+) has dependency task (\d+)", log)}
    done = re.findall(r"Task (\d+) changing state from launched to exec_done", log)
    require(sorted(map(int, done)) == sorted(ids.values()), "Missing Parsl task completion")
    require(actual == _edges(plan, ids), "Parsl future edges disagree with the plan")
    parsl_slurm.check(folder, plan, engine, log)


def snakemake(folder, plan, engine):
    nodes = engine["nodes"]
    ids = _ids(nodes, "jobid")
    for node in plan.nodes:
        item = nodes[node.id]
        raw = (folder / item["receipt"]).read_bytes()
        record = json.loads(raw)
        require(
            digest(raw) == item["sha256"]
            and type(record["jobid"]) is int
            and record["jobid"] == ids[node.id]
            and record["rule"] == item["rule"]
            and type(record["returncode"]) is int
            and record["returncode"] == 0
            and ("slurm" in record) == ("slurm" in item)
            and record["argv_sha256"] == _command(node.argv)
            and record["inputs"] == {nodes[p]["receipt"]: nodes[p]["sha256"] for p in node.deps},
            f"Missing or mismatched Snakemake receipt for {node.id}",
        )
    snakemake_slurm.validate_files(folder, plan, engine)


def redun(folder, plan, engine):
    ids = _ids(engine["nodes"], "job_id")
    calls = _ids(engine["nodes"], "call_hash")
    uri = (folder / engine["database"]).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        records = dict(
            db.execute(
                "SELECT id, call_hash FROM job WHERE execution_id=? AND cached=0 "
                "AND end_time IS NOT NULL AND parent_id IS NOT NULL",
                (engine["execution_id"],),
            )
        )
        require(records == {ids[key]: calls[key] for key in ids}, "Unexpected redun jobs")
        edges = set(
            db.execute(
                "SELECT call_hash, result_call_hash FROM argument "
                "JOIN argument_result USING (arg_hash)"
            )
        )
        require(edges == _edges(plan, calls), "Unexpected redun argument graph")
        for node in plan.nodes:
            require(
                engine["nodes"][node.id]["argv_sha256"] == digest(json.dumps(node.argv).encode()),
                "Mismatched redun command",
            )


def aiida(folder, plan, engine):
    nodes = engine["nodes"]
    ids = _ids(nodes, "uuid")
    receipts = _ids(nodes, "receipt_uuid")
    commands = _ids(nodes, "command_uuid")
    with (
        zipfile.ZipFile(folder / engine["archive"]) as archive,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        db.deserialize(archive.read("db.sqlite3"))
        values = {k: json.loads(v) for k, v in db.execute("SELECT uuid,attributes FROM db_dbnode")}
        extras = {k: json.loads(v) for k, v in db.execute("SELECT uuid,extras FROM db_dbnode")}
        links = set(
            db.execute(
                "SELECT a.uuid,b.uuid,l.type FROM db_dblink l "
                "JOIN db_dbnode a ON a.id=l.input_id JOIN db_dbnode b ON b.id=l.output_id"
            )
        )
        require(values[engine["workflow"]["uuid"]]["exit_status"] == 0, "AiiDA workflow failed")
        for node in plan.nodes:
            key = node.id
            command = values[commands[key]]
            require(
                canonical(extras[ids[key]].get("slurm")) == canonical(nodes[key].get("slurm")),
                f"AiiDA archive and Slurm allocation disagree at {key}",
            )
            require(
                command["id"] == key
                and command["argv"] == list(node.argv)
                and command["deps"] == list(node.deps),
                "AiiDA command differs from plan",
            )
            require(
                values[ids[key]]["exit_status"] == 0
                and values[receipts[key]] == {"id": key, "returncode": 0}
                and (ids[key], receipts[key], "create") in links,
                "AiiDA calculation failed",
            )
            upstream = {a for a, b, t in links if b == ids[key] and t == "input_calc"}
            require(
                upstream == {commands[key], *(receipts[dep] for dep in node.deps)},
                "Unexpected AiiDA input links",
            )


def nextflow(folder, plan, engine):
    ids = _ids(engine["nodes"], "task_id")
    script = (folder / "main.nf").read_text()
    with (folder / engine["trace"]).open(newline="") as stream:
        data = list(csv.DictReader(stream, delimiter="\t"))
    rows = {r["process"]: r for r in data}
    require(len(rows) == len(data) == len(ids), "Unexpected Nextflow trace length")
    for node in plan.nodes:
        row = rows["px_" + node.id]
        deps = ", ".join(f"px_{k}.out" for k in node.deps)
        require(f"    px_{node.id}({deps})" in script.splitlines(), "Unexpected Nextflow channels")
        require(
            row["task_id"] == ids[node.id]
            and all(row[k] == v for k, v in engine["nodes"][node.id].items() if k != "workdir")
            and row["status"] == "COMPLETED"
            and row["exit"] == "0"
            and row["attempt"] == "1",
            "Unexpected Nextflow task",
        )
    nextflow_slurm.validate(engine, folder)


def poisson(folder, plan, engine):
    nodes = engine["nodes"]
    ids = _ids(nodes, "request_key")
    saved = folder / engine["report"]
    report = json.loads(saved.read_bytes())
    (branch,) = report["branches"]
    stages = {v["stage"]: v for v in branch["stages"]}
    require(report["cache_misses"] == len(ids) == len(stages), "Incomplete native schedule")
    for node in plan.nodes:
        item = stages[node.id]
        manifest = item["content_ids"]["manifest"]
        doc = json.loads((saved.parent / "objects" / f"{manifest}.json").read_bytes())
        require(
            item["request_key"] == ids[node.id]
            and item["status"] == "MISS"
            and nodes[node.id]["manifest"] == manifest
            and doc["node"] == node.id
            and doc["argv_sha256"] == _command(node.argv)
            and doc["inputs"] == {key: nodes[key]["manifest"] for key in node.deps},
            "Unexpected native Poisson dependency or cache hit",
        )


_CHECKS = {
    "parsl": parsl,
    "snakemake": snakemake,
    "redun": redun,
    "nextflow": nextflow,
    "aiida": aiida,
    "poisson": poisson,
}
_IDS = {
    "parsl": "task_id",
    "snakemake": "jobid",
    "redun": "job_id",
    "nextflow": "task_id",
    "aiida": "uuid",
    "poisson": "request_key",
}


def _hex(value, size=64):
    return isinstance(value, str) and len(value) == size and re.fullmatch("[0-9a-f]+", value)


def _uuid(value):
    return isinstance(value, str) and re.fullmatch(
        "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", value
    )


def _deps(stage):
    return sorted(
        {x["step"] for x in stage["step"].get("inputs", {}).values() if isinstance(x, dict)}
    )


def _successful(engine, name, item, stage):
    if not isinstance(item, dict):
        return False
    if engine == "parsl":
        return (
            type(item.get("task_id")) is int
            and item["task_id"] >= 0
            and item.get("status") == "exec_done"
        )
    if engine == "snakemake":
        return (
            type(item.get("jobid")) is int
            and item["jobid"] >= 0
            and item.get("rule") == f"praxic_{name}"
            and item.get("receipt") == f"receipts/{name}.json"
            and _hex(item.get("sha256"))
        )
    if engine == "redun":
        return (
            _uuid(item.get("job_id"))
            and _hex(item.get("call_hash"), 40)
            and item.get("cached") is False
            and item.get("deps") == _deps(stage)
            and _hex(item.get("argv_sha256"))
            and nonempty(item.get("end_time"))
        )
    if engine == "aiida":
        return (
            type(item.get("pk")) is int
            and item["pk"] > 0
            and all(_uuid(item.get(k)) for k in ("uuid", "command_uuid", "receipt_uuid"))
        )
    if engine == "nextflow":
        return (
            nonempty(item.get("task_id"))
            and item["task_id"].isdecimal()
            and item.get("process") == f"px_{name}"
            and item.get("status") == "COMPLETED"
            and item.get("attempt") == "1"
            and item.get("exit") == "0"
        )
    if engine == "poisson":
        return (
            _hex(item.get("request_key"))
            and _hex(item.get("manifest"))
            and item.get("status") == "MISS"
            and type(item.get("wall_time_s")) in (float, int)
            and math.isfinite(item["wall_time_s"])
            and item["wall_time_s"] >= 0
        )
    return engine == "local" and type(item.get("elapsed_ns")) is int and item["elapsed_ns"] > 0


def _aiida_jobs(native):
    nodes = native["nodes"]
    if "scheduler" not in native:
        require(
            "transport" not in native and all("slurm" not in item for item in nodes.values()),
            "Missing AiiDA scheduler information",
        )
        return
    require(
        native["scheduler"] == "core.slurm" and native.get("transport") == "core.local",
        "Unexpected AiiDA scheduler or transport",
    )
    for name, item in nodes.items():
        job = item.get("slurm")
        require(isinstance(job, dict), f"Missing AiiDA allocation for {name}")
        worker = job.get("worker")
        require(isinstance(worker, dict), f"Missing AiiDA worker for {name}")
        cpus = worker.get("affinity")
        times = [job.get(key) for key in ("submit_time", "start_time", "end_time")]
        require(
            job.get("name") == worker.get("name") == "aiida-" + item["uuid"]
            and type(job.get("job_id")) is int
            and job["job_id"] > 0
            and type(worker.get("job_id")) is int
            and worker["job_id"] == job["job_id"]
            and nonempty(job.get("sluid"))
            and job.get("job_state") == ["COMPLETED"]
            and all(
                type(job.get(k)) is int and job[k] == 0
                for k in ("exit_code", "signal", "restart_cnt")
            )
            and all(type(t) is int and t > 0 for t in times)
            and times == sorted(times)
            and job.get("partition") == "local"
            and job.get("cluster")
            == job.get("batch_host")
            == job.get("nodes")
            == worker.get("hostname")
            == "praxic"
            and type(job.get("cpus")) is int
            and job["cpus"] == 1
            and isinstance(cpus, list)
            and len(cpus) == 1
            and type(cpus[0]) is int
            and cpus[0] >= 0
            and _hex(worker.get("argv_sha256"))
            and job.get("version") == "25.11.4",
            f"Invalid AiiDA worker allocation at {name}",
        )
    for key in ("job_id", "sluid"):
        _ids({name: row["slurm"] for name, row in nodes.items()}, key)


def allocations(native):
    """Normalize native allocations for comparison with each scheduled worker, including hits."""
    if not {"scheduler", "slurm", "slurm_bridge"}.intersection(native):
        return {}
    engine, rows = native["engine"], {}
    for name, item in native["nodes"].items():
        if engine == "parsl":
            job, worker = native["slurm"], item["worker"]
        elif engine == "nextflow":
            job = native["slurm"]["jobs"][item["native_id"]]
            worker = job["worker"]
        else:
            job = item["slurm"]
            worker = job if engine == "snakemake" else job["worker"]
        rows[name] = {
            "job_id": job["job_id"],
            "sluid": job["sluid"],
            "cluster": job["cluster"],
            "partition": job["partition"],
            "affinity": worker["affinity"],
            "hostname": job["hostname"] if engine == "snakemake" else job["batch_host"],
        }
    return rows


def check_workers(native, nodes, record):
    """A recovered execution can have a different original job from the current wrapper."""
    for name, job in allocations(native).items():
        worker = nodes[name]["allocation"]
        for field in ("hostname", "affinity"):
            if field in record:
                require(
                    canonical(worker.get(field)) == canonical(job[field]),
                    f"Slurm allocation differs from observed {field} at {name}",
                    "corrupt",
                )
        if "slurm" in record:
            facts = worker.get("slurm", {})
            require(
                canonical(facts.get("job_id")) == canonical(job["job_id"])
                and all(facts[k] == job[k] for k in ("cluster", "partition") if k in facts),
                f"Slurm job differs from current worker at {name}",
                "corrupt",
            )


def peak(intervals):
    """Count overlapping half-open intervals on one host's monotonic clock."""
    events = []
    for row in intervals:
        start, duration = row.get("started_monotonic_ns"), row.get("elapsed_ns")
        require(
            type(start) is int and start > 0 and type(duration) is int and duration > 0,
            "Invalid process interval",
            "corrupt",
        )
        events.extend(((start, 1), (start + duration, -1)))
    active = maximum = 0
    for _, delta in sorted(events):  # Equal timestamps finish before they start.
        active += delta
        maximum = max(maximum, active)
    return maximum


def _local_inventory(native, sub):
    """Version 1 recorded durations only, even when several slots were requested."""
    nodes = native["nodes"]
    keys = {"engine", "version", "nodes"}
    if native["version"] == "1":
        fields = {"elapsed_ns"}
        if "slurm_bridge" in native:
            keys.add("slurm_bridge")
            fields.add("slurm")
        require(
            native.keys() == keys and all(item.keys() == fields for item in nodes.values()),
            "Unexpected serial scheduler evidence",
            "corrupt",
        )
        return
    require(native["version"] == "2", "Unsupported local scheduler version", "corrupt")
    require(
        "dispatcher" in sub
        and native.keys() == keys | {"jobs"}
        and type(native["jobs"]) is int
        and type(sub.get("jobs")) is int
        and native["jobs"] == sub["jobs"] > 0
        and nodes,
        "Invalid local scheduler job limit or inventory",
        "corrupt",
    )
    require(peak(nodes.values()) <= native["jobs"], "Local job limit exceeded", "corrupt")
    for name, row in nodes.items():
        require(
            row.keys() == {"parents", "started_monotonic_ns", "elapsed_ns"}
            and row["parents"] == _deps(sub["stages"][name]),
            f"Wrong local dependencies at {name}",
            "corrupt",
        )
        for parent in row["parents"]:
            require(
                parent in nodes
                and nodes[parent]["started_monotonic_ns"] + nodes[parent]["elapsed_ns"]
                <= row["started_monotonic_ns"],
                f"Local task {name} started before {parent} finished",
                "corrupt",
            )


def inventory(raw, sub):
    """Check native task identities and completion fields on every read."""
    engine = sub["engine"]
    # Historical Poisson reports contain floating-point timings.
    native = parse(raw) if engine == "local" else json.loads(raw)
    require(
        isinstance(native, dict)
        and native.get("engine") == engine
        and nonempty(native.get("version"))
        and isinstance(native.get("nodes"), dict)
        and native["nodes"].keys() == sub["stages"].keys(),
        "Missing or inconsistent native task inventory",
        "incomplete_graph",
    )
    nodes = native["nodes"]
    for name, item in nodes.items():
        require(
            _successful(engine, name, item, sub["stages"][name]),
            f"Invalid or unsuccessful {engine} task {name}",
            "incomplete_graph",
        )
    if engine == "local":
        _local_inventory(native, sub)
    if engine in _IDS:
        _ids(nodes, _IDS[engine])
    if engine == "aiida":
        for key in ("pk", "command_uuid", "receipt_uuid"):
            _ids(nodes, key)
        _aiida_jobs(native)
    if engine == "nextflow":
        nextflow_slurm.validate(native)
    if engine == "snakemake":
        snakemake_slurm.validate_inventory(native)
    if engine == "parsl":
        parsl_slurm.sources(native)
    require(
        ("scheduler" not in native or engine == "aiida")
        and ("slurm" not in native or engine in ("parsl", "snakemake", "nextflow")),
        "Unexpected Slurm scheduler fields",
    )
    slurm_bridge.sources(native)
    if engine == "redun":
        _ids(nodes, "call_hash")
    if engine == "poisson":
        _ids(nodes, "manifest")
    return native


def validate_plan(blob, sub, *, attempt=None):
    """Match commands and dependencies before launch and on offline inspection."""
    plan = parse_plan(blob)
    require(
        {n.id for n in plan.nodes} == set(sub["stages"])
        and type(sub["jobs"]) is int
        and plan.jobs == sub["jobs"],
        "Plan mismatch",
        "corrupt",
    )
    if attempt is not None:
        require(
            plan.run_dir == (attempt / "engine").resolve(), "Plan belongs to a different attempt"
        )
    for node in plan.nodes:
        require(
            list(node.deps) == _deps(sub["stages"][node.id])
            and len(node.argv) >= 3
            and node.argv[-1] == node.id
            and node.argv[-3] == sub["id"],
            "Worker plan differs from the submission",
            "corrupt",
        )
        if "dispatcher" in sub:
            spec = sub["dispatcher"]
            require(
                len(node.argv) == 10
                and node.argv[1:4] == ("-I", "-B", "-c")
                and digest(node.argv[4].encode()) == spec["bootstrap"]
                and node.argv[0] == spec["python"]
                and node.argv[5:7] == (spec["source"], spec["root"])
                and node.argv[-2] == str(plan.run_dir.parent)
                and plan.run_dir.name == "engine",
                f"Worker command changed at {node.id}",
                "corrupt",
            )
    return plan


def _sources(native):
    """The verbose log or database stays with the attempt, outside the handoff."""
    engine = native["engine"]
    if engine == "parsl":
        require(re.fullmatch(r"[0-9]+/parsl\.log", native["log"]), "Invalid Parsl log path")
        return [native["log"], *parsl_slurm.sources(native)]
    if engine == "snakemake":
        return [*(v["receipt"] for v in native["nodes"].values()), *snakemake_slurm.sources(native)]
    if engine == "poisson":
        require(native["report"] == "poisson/run/report.json", "Invalid Poisson report path")
        return [
            native["report"],
            *(f"poisson/run/objects/{v['manifest']}.json" for v in native["nodes"].values()),
            *slurm_bridge.sources(native),
        ]
    if engine == "local":
        return ["engine.json", *slurm_bridge.sources(native)]
    field, value = {
        "redun": ("database", "redun.db"),
        "aiida": ("archive", "provenance.aiida"),
        "nextflow": ("trace", "trace.tsv"),
    }[engine]
    require(native[field] == value, "Invalid scheduler evidence path")
    if engine == "nextflow":
        return [value, "main.nf"] + (["slurm.json", "nextflow.config"] if "slurm" in native else [])
    return [value, *slurm_bridge.sources(native)]


def _projection(sub, plan, native, sources):
    """Keep the checked native dependency identities, without logs or environment dumps."""
    engine = sub["engine"]
    tasks = native["nodes"]
    ids = _ids(tasks, _IDS[engine]) if engine in _IDS else {n.id: n.id for n in plan.nodes}
    projection = {
        "version": 1,
        "engine": engine,
        "release": native["version"],
        "submission": sub["id"],
        "sources": sources,
        "tasks": {
            n.id: {
                "id": ids[n.id],
                "parents": [ids[k] for k in n.deps],
                "argv_sha256": _command(n.argv),
                "exit": 0,
            }
            for n in plan.nodes
        },
    }
    jobs = allocations(native)
    if jobs:
        if engine == "aiida":
            for node in plan.nodes:
                require(
                    tasks[node.id]["slurm"]["worker"]["argv_sha256"] == _command(node.argv),
                    f"AiiDA worker command changed at {node.id}",
                )
        # Native Poisson records contain floating-point durations.
        encoded = json.dumps(native, sort_keys=True, separators=(",", ":"), allow_nan=False)
        projection["slurm"] = {"inventory_sha256": digest(encoded.encode()), "tasks": jobs}
    return projection


def collect(attempt, sub, raw):
    """Accept an edge or successful task only after checking the native source."""
    folder = attempt / "engine"
    require((folder / "engine.json").read_bytes() == raw, "Manager report bytes changed")
    native = inventory(raw, sub)
    plan_blob = (attempt / "plan.json").read_bytes()
    plan = validate_plan(plan_blob, sub, attempt=attempt)
    files = _sources(native)
    slurm_bridge.validate(plan, native, folder=folder)
    if sub["engine"] != "local":
        _CHECKS[sub["engine"]](folder, plan, native)
    sources = {key: digest((folder / key).read_bytes()) for key in files}
    return plan_blob, canonical(_projection(sub, plan, native, sources))


def controller(session, jobs):
    """Match saved Slurm controller logs to the (job_id, sluid) pairs, allowing no extras."""
    pattern = r"JobId=(\d+) SLUID=(\S+)"
    base = session / "slurm"
    config = (base / "controller.conf").read_text().splitlines()
    require(
        "SLURM_VERSION = 25.11.4" in config and "MinJobAge = 3600 sec" in config,
        "Slurm setup changed",
    )
    submitted = re.findall(
        r"_slurm_rpc_submit_batch_job: " + pattern, (base / "slurmctld.log").read_text()
    )
    launched = re.findall("Launching batch " + pattern, (base / "slurmd.log").read_text())
    require(
        sorted(submitted) == sorted(launched) == sorted((str(i), s) for i, s in jobs)
        and len({i for i, _ in jobs}) == len({s for _, s in jobs}) == len(jobs),
        "Missing, duplicated or unexpected Slurm work",
    )


def verify(store, run, sub, native):
    """Replay the portable checks. Original file hashes also allow a full local recheck."""
    require(
        "plan" in run and "receipts" in run and "dispatcher" in sub,
        "Missing plan or native receipts",
        "corrupt",
    )
    plan = validate_plan(store.blob(run["plan"]), sub)
    slurm_bridge.validate(plan, native)
    raw = store.blob(run["receipts"])
    projection = parse(raw)
    sources = projection.get("sources") if isinstance(projection, dict) else None
    require(
        isinstance(sources, dict)
        and sources.keys() == set(_sources(native))
        and (sub["engine"] != "local" or sources["engine.json"] == run["native"])
        and all(_hex(v) for v in sources.values())
        and raw == canonical(_projection(sub, plan, native, sources)),
        "Saved native task evidence differs from plan or inventory",
        "corrupt",
    )
    return plan


def check(store, report, attempt):
    """Recheck the raw native files against both the plan and the portable projection."""
    run = store.get(report["id"])
    sub = store.get(report["submission"])
    plan, projection = collect(attempt, sub, store.blob(run["native"]))
    if "plan" in run:
        require(
            plan == store.blob(run["plan"]) and projection == store.blob(run["receipts"]),
            "Raw scheduler files differ from recorded evidence",
            "corrupt",
        )
    return sum(len(n.deps) for n in parse_plan(plan).nodes)

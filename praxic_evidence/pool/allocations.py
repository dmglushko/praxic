"""Physical worker and placement constraints shared by admission and replay."""

from ..engines import payload
from ..instruments import slurm
from ..records import nonempty
from . import observers, ranks
from .budget import SECOND
from .receipts import check, positive


def domains(w):
    """CPU IDs of a worker grouped by NUMA node, in node order."""
    return [cpus for _, cpus in w["numa"]]


def available(wid, w, running):
    cpus, devices, memory = set(w["cpus"]), set(w["devices"]), w["memory"]
    for a in running:
        if a["worker"] == wid:
            if a["exclusive"]:
                return [], [], 0
            cpus.difference_update(a["cpus"])
            devices.difference_update(a["devices"])
            memory -= a["memory"]
    return sorted(cpus), [d for d in w["devices"] if d in devices], memory


def check_worker(w, wc, *, policy, thread_variables, workers, live):
    cpus, devices = w["cpus"], w["devices"]
    check(
        nonempty(w["host"])
        and positive(w["pid"])
        and nonempty(w["boot_id"])
        and type(w["start_ticks"]) is int
        and positive(w["start_mono"])
        and positive(w["duration_ns"])
        and w["duration_ns"] <= wc.walltime * SECOND
        and len(cpus) == wc.cores
        and sorted(set(cpus)) == cpus
        and all(type(c) is int and c >= 0 for c in cpus)
        and len(set(devices)) == len(devices) == wc.gpu
        and positive(w["memory"])
        and w["memory"] <= wc.memory,
        "Invalid allocation",
    )
    layout = w["numa"]
    check(
        isinstance(layout, list)
        and all(
            isinstance(e, list)
            and len(e) == 2
            and type(e[0]) is int
            and e[0] >= 0
            and isinstance(e[1], list)
            and e[1]
            and e[1] == sorted(set(e[1]))
            for e in layout
        )
        and [e[0] for e in layout] == sorted({e[0] for e in layout})
        and sorted(c for e in layout for c in e[1]) == cpus,
        "Invalid NUMA layout",
    )
    check(
        wc.numa_cores is None or max(len(e[1]) for e in layout) >= wc.numa_cores,
        "Allocation breaks its class NUMA promise",
    )
    payload.command_environment(
        len(cpus),
        devices,
        cuda_order=w.get("cuda_order"),
        thread_variables=thread_variables,
    )
    check(
        isinstance(w["facts"], dict)
        and w["facts"].keys() <= set(policy.record) - observers.PER_TASK,
        "Undeclared worker observation",
    )
    if "cuda" in policy.record:
        check(policy.cuda_devices(w["facts"]) == devices, "Inconsistent device assignment")
    if mask := policy.cpus():
        check(set(cpus) <= set(mask), "CPU assignment exceeds policy mask")
    for field, expected in (("affinity", cpus), ("hostname", w["host"]), ("slurm", w["slurm"])):
        if field in w["facts"]:
            check(w["facts"][field] == expected, f"Inconsistent allocation {field}")
    # A multi-node worker owns a whole job: one task per node, launched by its own srun.
    if wc.nodes > 1:
        job = w["slurm"]
        check(
            isinstance(job, dict)
            and job.get("nodes") == wc.nodes
            and job.get("tasks", wc.nodes) == wc.nodes,
            "Multi-node worker outside a matching Slurm job",
        )
        ranks.check_launcher(w["launcher"])
    else:
        check("launcher" not in w, "Launcher on a single-node worker")
    if w["slurm"] is not None or "slurm" in policy.placement:
        slurm.check(w["slurm"], policy.placement.get("slurm", {}))
        job = w["slurm"]
        check(
            job.get("cpus_per_task", wc.cores) >= wc.cores
            and (not job.get("memory_per_node_mb") or job["memory_per_node_mb"] >= w["memory"])
            and (
                not job.get("memory_per_cpu_mb")
                or job["memory_per_cpu_mb"] * wc.cores >= w["memory"]
            ),
            "Worker exceeds Slurm allocation",
        )
        check(
            not any((p["slurm"] or {}).get("job_id") == job["job_id"] for p in workers),
            "Duplicate Slurm allocation",
        )
    for peer in live:
        if peer["host"] == w["host"] and peer["boot_id"] == w["boot_id"]:
            check(
                set(cpus).isdisjoint(peer["cpus"]) and set(devices).isdisjoint(peer["devices"]),
                "Overlapping allocations on one host",
            )


def check_placement(event, w, wc, r, *, free, pin):
    name, wid = event["task"], event["worker"]
    cpus, devices, memory = free
    elapsed = event["mono"] - w["start_mono"]
    assigned, visible = event["cpus"], event["devices"]
    check(
        r.worker_class in (None, w["class"]) and r.nodes == wc.nodes and pin in (None, wid),
        f"Placement violation for {name}",
    )
    check(
        positive(event["mono"])
        and w["last_mono"] <= event["mono"]
        and isinstance(assigned, list)
        and all(type(c) is int for c in assigned)
        and len(set(assigned)) == len(assigned) == r.cores
        and set(assigned) <= set(cpus)
        and (not r.numa or any(set(assigned) <= set(group) for group in domains(w)))
        and isinstance(visible, list)
        and len(set(visible)) == len(visible) == r.gpu
        and set(visible) <= set(devices)
        and positive(event["memory"])
        and r.memory <= event["memory"] <= memory
        and (not r.host or w["host"] == r.host)
        and (not r.exclusive or len(cpus) == len(w["cpus"]))
        and elapsed >= 0
        and elapsed + r.seconds * SECOND <= w["duration_ns"],
        f"Resource or walltime violation for {name}",
    )

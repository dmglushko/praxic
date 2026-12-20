"""Pool transitions shared by workers, readers and the offline receipt verifier.

A successful link gives the event its position in the history. Ownership is
an attempt token, never just a task or process name. All resource accounting
below uses this order, without comparing monotonic clocks across machines.
"""

from __future__ import annotations

import re
import signal
from collections import Counter, defaultdict
from functools import partial

from .. import capture, flow_cache, worker
from ..engines import payload
from ..engines.scheduling import WorkerClass, split
from ..instruments import slurm
from ..policy import matches
from ..records import nonempty, require
from ..store import Error
from . import observers, ranks, spec
from .budget import MS, Budget
from .spec import Resources, Task

SECOND = 10**9
LIVE = {"active", "draining"}
LOCALITY_LOST = "local_to allocation ended"
LOCALITY_UNFIT = "local_to allocation cannot host task"
LOCALITY_CACHED = "local_to requires an execution in this pool. Use fresh for the upstream"


def check(condition, message):
    require(condition, message, "corrupt")


def _token(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _positive(value):
    return type(value) is int and value > 0


def _clear_request(row):
    """Keep earlier requests on their own attempts when a task becomes ready again."""
    for field in ("request_op", "request", "key", "decision", "allocation"):
        row.pop(field, None)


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


def _outcome(result, attempt, allocation, grace_ns):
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
        # State.check_ranks verifies these with the task, policy and earlier steps.
        result = {k: v for k, v in result.items() if k not in ("ranks", "step_window")}
    run, proc = result["execution"], result["worker"]
    check(
        result.keys() == {"execution", "worker", "affinity", "peak_mib", "oom", "oom_kills", "end"}
        and proc.keys() == {"pid", "boot_id", "start_ticks", "claimed_ns", "python", "package"}
        and result["affinity"] == attempt["cpus"]
        and _positive(proc["pid"])
        and proc["boot_id"] == allocation["boot_id"]
        and _positive(result["end"])
        and result["end"] >= attempt["mono"]
        and type(proc["start_ticks"]) is int
        and proc["start_ticks"] >= 0
        and _positive(proc["claimed_ns"])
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
        or (_positive(run["elapsed_ns"]) and _positive(run["finished_ns"])),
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
            _positive(start)
            and attempt["mono"] <= start
            and _positive(run["elapsed_ns"])
            and start + run["elapsed_ns"] <= result["end"],
            "Invalid execution interval",
        )
        code = run["exit_code"]
        check(
            (type(code) is int and 0 <= code <= 255 and run["signal"] is None)
            or (code is None and _positive(run["signal"]) and run["signal"] < signal.NSIG),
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
            and _positive(run["elapsed_ns"])
            and _positive(run["finished_ns"])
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
                    (_positive(run["exit_code"]) and run["signal"] is None)
                    or (run["exit_code"] is None and _positive(run["signal"]))
                )
            ),
            "Inconsistent failed command",
        )
    return run


class State:
    def __init__(self, manifest, *, blobs=None):
        self.manifest = manifest
        self.budget = Budget(manifest)
        self.cancellation = None
        self.exhausted = None
        self.budget_skipped = None
        self.policy = spec.check_config(manifest)
        self.classes = {k: WorkerClass(**v) for k, v in manifest["classes"].items()}
        self.slots = manifest["allocation_limit"] * max(w.cores for w in self.classes.values())
        self.tasks = {}
        self.nodes = {}
        self.outputs = {}
        self.consumers = defaultdict(list)
        self.ready = {}
        self.waiting = {}
        self._capacities = {}
        self.running = {}
        self.unfinished_steps = []
        self.producing = {}
        self.followers = {}
        self.waiting_probes = {}
        self.observation_blobs = blobs
        self.spack_locks = set()
        self.failed_keys = {}
        self.waiters = defaultdict(list)
        self.bindings = {k: v for k, v in manifest["cache"].items() if not v.get("refresh_only")}
        # Tasks that must share the allocation of an upstream, by upstream
        # and, once released, by the worker that ran it.
        self.local = defaultdict(list)
        self.content_slots = defaultdict(set)
        self.expanding = set()
        self.pins = defaultdict(list)
        self.workers = {}
        # Reader-local scheduling hints. Never consulted by transition checks.
        self.observed_workers = {}
        self.observed_ready = {}
        self._held = None
        self.peaks = Counter()
        self.durations = defaultdict(list)
        self.overheads = Counter()
        self.failures = set()
        self.tokens = set()
        self.history = []
        self.peak_allocations = 0
        self._add(self.validate(manifest["tasks"]), None, None)
        check(self.tasks, "Empty pool")

    def validate(self, rows):
        require(isinstance(rows, list), "Expected a task list")
        require(len(self.tasks) + len(rows) <= self.manifest["max_tasks"], "Task budget exceeded")
        previous = dict(self.outputs)
        tasks = []
        for row in rows:
            task = Task.load(row)
            spec.check_task(
                task,
                previous,
                self.policy,
                self.classes.values(),
                expandable=self.manifest["expand"] is not None,
            )
            spec.check_materials(self.manifest, task)
            previous[task.id] = task.step.get("outputs", [])
            tasks.append(task)
        return tasks

    def _add(self, tasks, origin, now):
        for task in tasks:
            name = task.id
            self.tasks[name] = task
            self.waiting[name] = task
            self.outputs[name] = task.step.get("outputs", [])
            self.nodes[name] = {
                "status": "waiting",
                "origin": origin,
                "attempts": [],
                "decisions": [],
                "outputs": {},
                "retries": [],
                "min_runtime": 0,
            }
            for parent in task.dependencies:
                self.consumers[parent].append(name)
            if task.resources.local_to is not None:
                self.local[task.resources.local_to].append(name)
            self._release(name, now)

    def _release(self, name, now):
        row = self.nodes[name]
        if row["status"] == "failed":
            return  # Its allocation ended before another parent finished.
        if all(self.nodes[p]["status"] == "succeeded" for p in self.tasks[name].dependencies):
            self.waiting.pop(name, None)
            if "request" in row:
                _clear_request(row)
            row.update(status="ready", released_ns=now)
            self.ready[name] = None
            if self.tasks[name].resources.local_to is None:
                return
            if (wid := self.pinned(name)) is not None:
                self.pins[wid].append(name)
                self._check_pin(name)
            elif not self.stopped:
                # Imported artifacts cannot recreate an allocation's private state.
                self.ready.pop(name)
                self._fail(name, "failed", LOCALITY_CACHED, {})

    def pinned(self, name):
        """The worker a task must run on, once its local_to upstream has succeeded."""
        upstream = self.tasks[name].resources.local_to
        if upstream is None or self.nodes[upstream]["status"] != "succeeded":
            return None
        return self._producer_worker(upstream)

    def _producer_worker(self, upstream):
        row = self.nodes[upstream]
        if "reuse" in row:
            # A same-pool alias can be accepted by a worker other than
            # the one that actually materialized this computation.
            origin = row["reuse"]["source"].get("task")
            if origin is None:
                return None
            row = self.nodes[origin]
        return row["attempts"][-1]["worker"]

    def domains(self, wid):
        """CPU IDs of a worker grouped by NUMA node, in node order."""
        return [cpus for _, cpus in self.workers[wid]["numa"]]

    def assign(self, name, wid, cpus, devices):
        """Pick a live placement. Replay accepts any safe assignment."""
        r = self.resources(name)
        if len(cpus) < r.cores or len(devices) < r.gpu:
            return None
        free = set(cpus)
        nodes = [[c for c in group if c in free] for group in self.domains(wid)]
        take = split([len(group) for group in nodes], r.cores, r.numa)
        if take is None:
            return None
        return sorted(c for group, n in zip(nodes, take) for c in group[:n]), devices[: r.gpu]

    def _unhostable(self, name, wid):
        """Why a pinned task can never start on its worker, judged from recorded facts only."""
        w, r = self.workers[wid], self.tasks[name].resources
        if w["state"] != "active":
            return LOCALITY_LOST
        if (
            r.cores > len(w["cpus"])
            or r.gpu > len(w["devices"])
            or r.memory > w["memory"]
            or r.worker_class not in (None, w["class"])
            or r.nodes != self.classes[w["class"]].nodes
            or r.host not in (None, w["host"])
            or (r.numa and r.cores > max(len(group) for group in self.domains(wid)))
        ):
            return LOCALITY_UNFIT
        return None

    def _check_pin(self, name):
        """Fail a ready pinned task at once if its allocation can no longer run it."""
        if self.stopped or self.nodes[name]["status"] != "ready":
            return
        wid = self.pinned(name)
        if wid is not None and (reason := self._unhostable(name, wid)):
            self.ready.pop(name, None)
            self._fail(name, "failed", reason, {})

    def _unpin(self, wid):
        for name in self.pins.get(wid, ()):
            self._check_pin(name)

    @property
    def live(self):
        return {k: w for k, w in self.workers.items() if w["state"] in LIVE}

    @property
    def stopped(self):
        return bool(self.cancellation or self.exhausted) or (
            bool(self.failures) and self.manifest["failure_mode"] == "fail_fast"
        )

    def check_retry(self, name, reason, *, code="invalid_record"):
        """Do not clear an uncertain outcome unless a new offer is possible."""
        require(
            not self.live and not self.cancellation and name in self.failures and nonempty(reason),
            "Expected an investigated unknown outcome in an idle, uncancelled pool",
            code,
        )
        # A fail-fast pool can resume only if every failure can be retried.
        # The operator still investigates and authorizes each one separately.
        required = (
            sorted(self.failures) if self.manifest["failure_mode"] == "fail_fast" else (name,)
        )
        for task in required:
            require(
                self.nodes[task]["status"] == "unknown_outcome",
                f"Cannot retry after a permanent failure of {task}",
                code,
            )
            require(
                self.tasks[task].resources.local_to is None,
                f"Cannot retry after the local_to allocation for {task} ended",
                code,
            )
            # Allocation counts can be extended. Compute and capture limits
            # cannot, but a cache lookup may still satisfy an unfunded task.
            require(
                not self.exhausted and self.affordable(task),
                f"Cannot retry with an exhausted study budget for {task}",
                code,
            )

    def affordable(self, name):
        if not self.shortfall(name):
            return True
        if self.running or self.nodes[name]["status"] == "deciding":
            return False
        # A cache lookup costs no command time or output capacity. A miss
        # must be recorded so it cannot hide another ready task's hit.
        rules = self.policy.reuse
        mode = rules.get(self.tasks[name].step["name"], rules.get("*", {})).get("mode")
        return (
            mode == "read_only"
            or (mode in ("content", "named") and bool(self.bindings))
            or (mode == "content" and bool(self.manifest.get("sharing")))
        )

    def shortfall(self, name):
        return self.budget.shortfall(
            self.tasks[name].resources, self.nodes[name]["status"] == "deciding"
        )

    def _parallelism(self, claim):
        if self.budget.compute is None or not self.ready:
            return 1
        # Bound competing reservations by the worker capacity of the pool.
        free = self.slots - sum(len(a["cpus"]) for a in self.running.values())
        return max(1, min(len(self.ready), free // len(claim["cpus"])))

    @property
    def complete(self):
        return not self.running and (self.stopped or not self.ready)

    def resources(self, name):
        task = self.tasks[name]
        if self.nodes[name]["status"] == "deciding":
            # A decision runs on the batch host of a worker that fits the task.
            return Resources(
                memory=task.expand_memory
                or min(task.resources.memory, self.manifest["execution"]["default_expand_memory"]),
                host=task.resources.host,
                nodes=task.resources.nodes,
            )
        return task.resources

    def memory(self, name):
        r = self.resources(name)
        if self.nodes[name]["status"] == "deciding":
            return r.memory
        learned = self.peaks[self.tasks[name].step["name"]]
        if r not in self._capacities:
            self._capacities[r] = max(w.memory for w in self.classes.values() if r.fits(w))
        maximum = self._capacities[r]
        if (wid := self.pinned(name)) is not None:
            maximum = min(maximum, self.workers[wid]["memory"])
        return min(maximum, max(r.memory, learned))

    def free(self, wid):
        w = self.workers[wid]
        cpus, devices, memory = set(w["cpus"]), set(w["devices"]), w["memory"]
        for a in self.running.values():
            if a["worker"] == wid:
                if a["exclusive"]:
                    return [], [], 0
                cpus.difference_update(a["cpus"])
                devices.difference_update(a["devices"])
                memory -= a["memory"]
        return sorted(cpus), [d for d in w["devices"] if d in devices], memory

    def identify(self, name, wid, cpus, devices, *, observed=None):
        info = self.workers[wid]
        facts = info["facts"].copy()
        if observed:
            facts.update(observed)
        if "affinity" in facts:
            facts["affinity"] = cpus
        if "cuda" in facts:
            inventory = facts["cuda"]
            assigned = [d for d in inventory["devices"] if d["uuid"] in devices]
            facts["cuda"] = {**inventory, "devices": assigned, "visible_uuids": devices}
        return spec.request(
            self.manifest,
            self.policy,
            self.tasks[name],
            self.nodes,
            facts,
            devices,
            cuda_order=info.get("cuda_order"),
            launcher=info.get("launcher"),
        )

    def transition(self, event):
        """Check first, then return the change to apply only if this writer wins.

        Workers and offline readers validate the same transition. Preparing
        one never copies the entire graph or mutates an attempt in progress.
        """
        try:
            change = self._validate(event)
        except Error:
            raise
        except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
            raise Error("corrupt", f"Malformed pool event: {exc}") from exc

        def accept():
            change()
            # A positive remainder can still be too small to start even one
            # millisecond on the fewest cores required by any ready task.
            if (
                (self.budget.compute is not None or self.budget.storage is not None)
                and not self.running
                and (self.ready or self.budget_skipped)
                and not self.stopped
                and not any(map(self.affordable, self.ready))
            ):
                self.exhausted = self.budget_skipped or self.shortfall(next(iter(self.ready)))
            self.history.append(event)
            self._held = None
            self.followers.clear()
            self.waiting_probes.clear()

        return accept

    def apply(self, event):
        self.transition(event)()

    def _validate(self, event):
        op, now = event["op"], event["at"]
        check(_positive(now), "Invalid pool event time")
        if op == "extend":
            check(
                event.keys() == {"op", "at", "max_allocations", "reason"}
                and _positive(event["max_allocations"])
                and event["max_allocations"] > self.budget.max_allocations
                and nonempty(event["reason"])
                and not self.cancellation,
                "Invalid allocation budget increase",
            )
            return partial(self.budget.extend, event)
        if op == "cancel":
            check(
                event.keys() == {"op", "at", "reason", "force"}
                and nonempty(event["reason"])
                and type(event["force"]) is bool
                and (not self.cancellation or (event["force"] and not self.cancellation["force"]))
                and (not self.complete or self.live),
                "Invalid cancellation",
            )
            return partial(self._cancel, event)
        if op == "retry":
            check(event.keys() == {"op", "at", "task", "reason"}, "Invalid retry decision")
            self.check_retry(event["task"], event["reason"], code="corrupt")
            return partial(self._retry, event)
        wid = event["worker"]
        keys = {"op", "at", "worker"}
        if op == "join":
            check(event.keys() == keys | {"info"}, "Invalid join")
            self._check_join(wid, event)
            return partial(self._join, wid, event)
        w = self.workers[wid]
        check(w["state"] in LIVE, "Event from a retired worker")
        if op in ("leave", "lost", "drain"):
            check(
                event.keys() == keys | {"reason"} and nonempty(event["reason"]),
                "Missing worker retirement reason",
            )
            if op == "drain":
                return partial(self._drain, wid, w, event)
            active = [k for k, a in self.running.items() if a["worker"] == wid]
            check(op == "lost" or not active, "Busy worker retired")
            return partial(self._retire, event, w, active)
        if op == "fence":
            check(event.keys() == keys, "Invalid ticket fence")
            return lambda: None
        if op == "grant":
            claim = self.running[event["task"]]
            check(
                event.keys() == keys | {"task", "token", "unit", "amount"}
                and claim["token"] == event["token"]
                and claim["worker"] == wid,
                "Budget increment on a superseded attempt",
            )
            return self.budget.grant(claim, event["unit"], event["amount"])
        if op in ("start", "reuse", "miss", "block", "probe_error", "budget_skip"):
            return self._check_start(event, w)
        if op == "finish":
            name, outcome, result = event["task"], event["outcome"], event["result"]
            attempt = self.running[name]
            check(
                event.keys() == keys | {"task", "outcome", "result", "token"}
                and attempt["worker"] == wid
                and attempt["token"] == event["token"],
                "Completion from a superseded attempt",
            )
            children = None
            if result is None:
                check(
                    outcome in ("lost", "walltime", "interrupted", "invalid_receipt")
                    or (
                        attempt["action"] == "expand"
                        and outcome == self.budget.timeout_reason(attempt)
                    ),
                    "Missing process receipt",
                )
            else:
                children = self.check_result(attempt, result)
                check(
                    outcome == classify(attempt, result, self.budget),
                    "Inconsistent process outcome",
                )
            return partial(self._end, name, outcome, now, result, children)
        raise Error("corrupt", f"Unsupported pool event {op}")

    def _cancel(self, event):
        self.cancellation = event
        for w in self.live.values():
            w.update(state="draining", reason=event["reason"])

    def _retry(self, event):
        name = event["task"]
        self.failures.remove(name)
        row = self.nodes[name]
        row.pop("error", None)
        row["retries"].append(event)
        self._release(name, event["at"])

    def _drain(self, wid, w, event):
        w.update(state="draining", reason=event["reason"])
        self._unpin(wid)

    def _retire(self, event, w, active):
        for name in active:
            self._end(name, "lost", event["at"])
        w.update(
            state="lost" if event["op"] == "lost" else "exited",
            reason=event["reason"],
            end_ns=event["at"],
        )
        self._unpin(event["worker"])

    def _check_join(self, wid, event):
        w = event["info"]
        wc = self.classes[w["class"]]
        cpus, devices = w["cpus"], w["devices"]
        check(
            wc.python is None or w.get("python") == wc.python,
            "Worker used a different Python interpreter",
        )
        check(
            _token(wid)
            and wid not in self.workers
            and len(self.live) < self.manifest["allocation_limit"]
            and len(self.workers) < self.budget.max_allocations
            and not self.cancellation
            and (
                wc.max_concurrent is None
                or sum(p["class"] == wc.name for p in self.live.values()) < wc.max_concurrent
            ),
            "Allocation cap exceeded",
        )
        check(
            nonempty(w["host"])
            and _positive(w["pid"])
            and nonempty(w["boot_id"])
            and type(w["start_ticks"]) is int
            and _positive(w["start_mono"])
            and _positive(w["duration_ns"])
            and w["duration_ns"] <= wc.walltime * SECOND
            and len(cpus) == wc.cores
            and sorted(set(cpus)) == cpus
            and all(type(c) is int and c >= 0 for c in cpus)
            and len(set(devices)) == len(devices) == wc.gpu
            and _positive(w["memory"])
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
            thread_variables=self.manifest["execution"]["thread_variables"],
        )
        check(
            isinstance(w["facts"], dict)
            and w["facts"].keys() <= set(self.policy.record) - observers.PER_TASK,
            "Undeclared worker observation",
        )
        if "cuda" in self.policy.record:
            check(self.policy.cuda_devices(w["facts"]) == devices, "Inconsistent device assignment")
        if mask := self.policy.cpus():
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
        if w["slurm"] is not None or "slurm" in self.policy.placement:
            slurm.check(w["slurm"], self.policy.placement.get("slurm", {}))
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
                not any(
                    (p["slurm"] or {}).get("job_id") == job["job_id"] for p in self.workers.values()
                ),
                "Duplicate Slurm allocation",
            )
        for peer in self.live.values():
            if peer["host"] == w["host"] and peer["boot_id"] == w["boot_id"]:
                check(
                    set(cpus).isdisjoint(peer["cpus"]) and set(devices).isdisjoint(peer["devices"]),
                    "Overlapping allocations on one host",
                )

    def _join(self, wid, event):
        w = event["info"]
        self.workers[wid] = dict(
            w,
            state="active",
            started_ns=event["at"],
            last_mono=w["start_mono"],
            completed=0,
            failed_attempts=0,
        )
        self.peak_allocations = max(self.peak_allocations, len(self.live))
        for name in self.ready:
            if self.nodes[name]["released_ns"] is None:
                self.nodes[name]["released_ns"] = event["at"]

    def offer(self, name, wid, cpus, devices, *, collect=False, observation=None, memory=None):
        """Resolve cache policy for a selected, already allocated resource set."""
        event = {
            "op": "start",
            "worker": wid,
            "task": name,
            "cpus": cpus,
            "devices": devices,
            "memory": self.memory(name) if memory is None else memory,
            "action": "execute",
        }
        if self.nodes[name]["status"] == "deciding":
            event["action"] = "expand"
            return event, None, None
        task = self.tasks[name]
        observed = None
        if names := observers.selected(self.policy, task):
            check("spack" not in names or self.observation_blobs is not None, "Missing Spack blobs")
            args = names, task, event["cpus"], self.manifest["programs"]
            if collect:
                observation = self.waiting_probes.get(observers.assignment(event))
                if observation is None:
                    observation = observers.collect(*args, blobs=self.observation_blobs)
            else:
                observers.verify(observation, *args, blobs=self.observation_blobs)
            event["observation"] = observation
            if "error" in observation:
                event.update(op="probe_error")
                return event, None, None
            observed = observation["facts"]
        req, policy, key = self.identify(
            name, wid, event["cpus"], event["devices"], observed=observed
        )
        event["key"] = key
        if policy["cache"] == "read_only" and policy["missing"]:
            event.update(op="miss")
        elif policy["cache"] != "off":
            slot = flow_cache.pool_slot(req, key)
            if collect and slot in self.producing:
                return None, None, None
            check(slot not in self.producing, "Duplicate in-flight computation")
            if policy["cache"] != "refresh" and slot in self.bindings:
                cached = self.bindings[slot]
                if "cache_name" in req:
                    original = cached["identity"]
                    if original["outputs"] != req["outputs"] or not matches(
                        cached["observed"], policy["match"]
                    ):
                        event.update(op="miss", error="cache_incompatible")
                        return event, req, policy
                    event.update(
                        producer_key=flow_cache.key(original),
                        drift=flow_cache._drift(original, flow_cache.identity(req)),
                    )
                event.update(op="reuse", source=cached["source"])
            elif slot in self.failed_keys and self.failed_keys[slot] != name:
                event.update(op="block", producer=self.failed_keys[slot])
            elif policy["cache"] == "read_only":
                event.update(op="miss")
        if event["op"] == "start" and not self.running and (reason := self.shortfall(name)):
            event.update(op="budget_skip", error=reason)
        return event, req, policy

    def timeout_limits(self, event, request):
        """Derive the allocation ceiling before applying a share of the study budget."""
        task = self.tasks[event["task"]]
        worker = self.workers[event["worker"]]
        remaining = (worker["start_mono"] + worker["duration_ns"] - event["mono"]) // MS
        limit = task.expand_timeout * 1000 if event["action"] == "expand" else request["timeout_ms"]
        return {"timeout_ceiling_ms": min(limit, remaining), "walltime_limited": remaining < limit}

    def _check_start(self, event, w):
        name, wid = event["task"], event["worker"]
        row = self.nodes[name]
        check(
            w["state"] == "active" and name in self.ready and not self.stopped,
            f"Unavailable task {name}",
        )
        decision = row["status"] == "deciding"
        r = self.resources(name)
        cpus, devices, memory = self.free(wid)
        elapsed = event["mono"] - w["start_mono"]
        assigned, visible = event["cpus"], event["devices"]
        check(
            r.worker_class in (None, w["class"])
            and r.nodes == self.classes[w["class"]].nodes
            and (decision or self.pinned(name) in (None, wid)),
            f"Placement violation for {name}",
        )
        check(
            _positive(event["mono"])
            and w["last_mono"] <= event["mono"]
            and isinstance(assigned, list)
            and all(type(c) is int for c in assigned)
            and len(set(assigned)) == len(assigned) == r.cores
            and set(assigned) <= set(cpus)
            and (not r.numa or any(set(assigned) <= set(group) for group in self.domains(wid)))
            and isinstance(visible, list)
            and len(set(visible)) == len(visible) == r.gpu
            and set(visible) <= set(devices)
            and _positive(event["memory"])
            and r.memory <= event["memory"] <= memory
            and (not r.host or w["host"] == r.host)
            and (not r.exclusive or len(cpus) == len(w["cpus"]))
            and elapsed >= 0
            and elapsed + r.seconds * SECOND <= w["duration_ns"],
            f"Resource or walltime violation for {name}",
        )
        expected, req, policy = self.offer(
            name,
            wid,
            assigned,
            visible,
            memory=event["memory"],
            observation=event.get("observation"),
        )
        expected.update(at=event["at"], mono=event["mono"])
        if expected["op"] in ("start", "budget_skip") and event["op"] in ("reuse", "miss"):
            from .sharing import eligible

            check(eligible(self.manifest, self.tasks[name], req), "Sharing disabled for request")
            expected.pop("error", None)
            if event["op"] == "reuse":
                source = event["source"]
                shared = source["shared"]
                check(
                    source.keys() == {"shared"}
                    and shared.keys() == {"submission", "task", "token", "native"}
                    and _token(shared["token"])
                    and nonempty(shared["task"])
                    and sorted(event["outputs"]) == req["outputs"]
                    and all(
                        re.fullmatch("[0-9a-f]{64}", v)
                        for v in (
                            shared["submission"],
                            shared["native"],
                            *event["outputs"].values(),
                        )
                    ),
                    "Invalid shared result",
                )
                from .sharing import check_claim

                check_claim(self.observation_blobs, shared, event["key"], event["outputs"])
                expected.update(op="reuse", source=source, outputs=event["outputs"])
            else:
                ref = event["uncertain"]
                check(
                    ref.keys() == {"submission", "token"}
                    and _token(ref["token"])
                    and re.fullmatch("[0-9a-f]{64}", ref["submission"]),
                    "Bad shared refusal",
                )
                expected.update(op="miss", error="shared_unknown_outcome", uncertain=ref)
        if expected["op"] == "start":
            check(not self.shortfall(name), "Study budget exhausted")
            token = event["token"]
            check(_token(token) and token not in self.tokens, "Invalid claim")
            expected.update(token=token, timeout_ms=event["timeout_ms"])
            limits = self.timeout_limits(expected, req)
            check(
                _positive(event["timeout_ms"])
                and event["timeout_ms"] <= limits["timeout_ceiling_ms"],
                "Invalid timeout or walltime reservation",
            )
            self.budget.check_reservation(dict(expected, **limits), self.tasks[name].resources)
            attempts = row["decisions" if decision else "attempts"]
            check(
                len(attempts) < self.manifest["max_attempts"] + len(row["retries"]),
                "Too many attempts",
            )
        check(
            event == expected,
            "Claim disagrees with computation identity or reuse policy",
        )
        return partial(self._start, event, w, req, policy)

    def _start(self, event, w, req, policy):
        name, wid = event["task"], event["worker"]
        row = self.nodes[name]
        w["last_mono"] = event["mono"]
        del self.ready[name]
        self.observed_ready.pop(name, None)
        if "spack_lock" in event.get("observation", {}):
            self.spack_locks.add(event["observation"]["spack_lock"])
        if event["op"] == "probe_error":
            self._fail(name, "failed", "probe_error: " + event["observation"]["error"], w)
            return
        if req is not None:
            key = event["key"]
            slot = flow_cache.pool_slot(req, key)
            row.update(
                request_op=event["op"],
                request=req,
                key=key,
                decision=policy,
                allocation={
                    **(event["observation"]["facts"] if "observation" in event else {}),
                    "worker": wid,
                    "class": w["class"],
                    "hostname": w["host"],
                    "affinity": event["cpus"],
                    "numa_nodes": [n for n, group in w["numa"] if set(group) & set(event["cpus"])],
                    "devices": event["devices"],
                    "memory_mib": event["memory"],
                },
            )
            if event["op"] == "budget_skip":
                self.budget_skipped = event["error"]
                row.update(status="cancelled", error=event["error"])
                return
            if event["op"] == "reuse":
                if "shared" in event["source"] and "outputs" in event:
                    self.bindings[slot] = {"source": event["source"], "outputs": event["outputs"]}
                row.update(reuse=event, outputs=self.bindings[slot]["outputs"])
                if "producer_key" in event:
                    row["producer_key"] = event["producer_key"]
                self._success(name, event["at"])
                return
            if event["op"] == "block":
                row.update(status="blocked", blocked_by=event["producer"])
                self.waiters[event["producer"]].append(name)
                return
            if event["op"] == "miss":
                reason = "missing_observations" if policy["missing"] else "cache_miss"
                self._fail(name, "failed", event.get("error", reason), w)
                return
            if policy["cache"] in flow_cache.PUBLISH:
                self.producing[slot] = name
        self.tokens.add(event["token"])
        decision = event["action"] == "expand"
        claim = dict(
            event,
            exclusive=self.resources(name).exclusive,
            request=row["request"],
            status="running",
        )
        claim["deadline"] = w["start_mono"] + w["duration_ns"]
        claim.update(self.timeout_limits(event, row["request"]))
        self.budget.reserve(claim, self.tasks[name].resources)
        row["decisions" if decision else "attempts"].append(claim)
        self.running[name] = claim
        row["status"] = "running"

    def _success(self, name, now):
        row = self.nodes[name]
        if self.tasks[name].expand and "children" not in row:
            self.expanding.add(name)
            row.update(status="deciding", released_ns=now)
            self.ready[name] = None
        else:
            self.expanding.discard(name)
            row.update(status="succeeded", finished_ns=now)
            slot = flow_cache.pool_slot(row["request"], row["key"])
            # A failed decision must not turn a failed logical stage into
            # a successful producer for its siblings or for a later pool.
            if self.producing.get(slot) == name:
                del self.producing[slot]
                if row["request"]["cache"] == "refresh":
                    previous = self.bindings.get(slot) or self.manifest["cache"].get(slot)
                    if previous:
                        row["replaces"] = previous["source"]
                entry = {"source": {"task": name}, "outputs": row["outputs"]}
                if "cache_name" in row["request"]:
                    entry["identity"] = flow_cache.identity(row["request"])
                    entry["observed"] = row["request"]["observed"]
                else:
                    self.content_slots[tuple(row["request"]["argv"])].add(slot)
                self.bindings[slot] = entry
            # Reconsider followers after an investigated retry, even if a
            # different assignment changed the producer's observed identity.
            # Each follower still has to match its own full computation key.
            for attempt in row["attempts"]:
                prior = flow_cache.pool_slot(attempt["request"], attempt["key"])
                if self.failed_keys.get(prior) == name:
                    del self.failed_keys[prior]
            for waiter in self.waiters.pop(name, ()):
                self.nodes[waiter].pop("blocked_by")
                self._release(waiter, now)
            for child in self.consumers[name]:
                self._release(child, now)

    def _fail(self, name, status, reason, allocation):
        self.expanding.discard(name)
        row = self.nodes[name]
        row.update(status=status, error=reason)
        allocation.setdefault("failed_tasks", []).append(name)
        if "request" in row:
            slot = flow_cache.pool_slot(row["request"], row["key"])
            if self.producing.get(slot) == name:
                del self.producing[slot]
                self.failed_keys[slot] = name
        self.failures.add(name)

    def check_result(self, attempt, result):
        """Validate worker-supplied data before linking a finish event, and again on replay."""
        check(
            isinstance(result, dict)
            and _positive(result.get("end"))
            and result["end"] >= attempt["mono"],
            "Invalid attempt interval",
        )
        if "error" in result:
            check(result.keys() == {"error", "end"} and nonempty(result["error"]), "Invalid error")
        elif attempt["action"] == "expand":
            check(result.keys() == {"children", "end"}, "Invalid expansion")
            return self.validate(result["children"])
        else:
            if "cutoff_ms" in result or result["execution"]["status"] == "timeout":
                self.budget.check_cutoff(attempt, result)
                result = {k: v for k, v in result.items() if k != "cutoff_ms"}
            _outcome(
                result,
                attempt,
                self.workers[attempt["worker"]],
                self.manifest["execution"]["grace_ns"],
            )
            if "launch" in attempt["request"]["conditions"]:
                self.check_ranks(attempt, result)
        return None

    def check_ranks(self, attempt, result):
        """Rank reports, their own observations and the step's CPUs, live and on replay."""
        launch = attempt["request"]["conditions"]["launch"]
        reports, window = result["ranks"], result["step_window"]
        run = result["execution"]
        task = self.tasks[attempt["task"]]
        names = ranks.observed_names(self.policy, task)
        check(isinstance(reports, list), "Missing rank reports")
        for row in reports:
            ranks.check_report(row)
            if "observed" in row:
                ranks.check_observed(
                    row, names, task, self.manifest["programs"], self.observation_blobs
                )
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
                and all(_positive(t) for t in window)
                and attempt["mono"] <= window[0] <= window[1] <= result["end"]
                and (
                    started is None
                    or (window[0] <= started and window[1] == started + run["elapsed_ns"])
                )
            ),
            "Invalid step window",
        )
        if run["status"] == "succeeded":
            job = self.workers[attempt["worker"]]["slurm"]["job_id"]
            match = ranks.matched(attempt["request"])
            check(
                ranks.complete(reports, launch, job, names, match) is None,
                "Incomplete job step",
            )
            check(self.rank_conflict(attempt, result) is None, "Concurrent steps shared CPUs")

    def rank_conflict(self, attempt, result):
        """Why a step shared CPUs with an earlier finished step of its worker, or None.

        The later of two overlapping steps is the one refused. Both windows
        come from the same batch host, so they compare without clock skew.
        """
        window, reports = result.get("step_window"), result.get("ranks")
        if not window or not reports:
            return None
        for row in self.nodes.values():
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

    def _end(self, name, outcome, now, result=None, children=None):
        a = self.running.pop(name)
        if (
            outcome != "succeeded"
            and a["action"] == "execute"
            and "launch" in a["request"]["conditions"]
        ):
            # Lost workers and failed cancellations can both leave rank reports.
            self.unfinished_steps.append(a)
        self.budget.settle(a, result, self.running)
        if outcome in ("storage_budget", "compute_budget"):
            self.exhausted = outcome
        row, task = self.nodes[name], self.tasks[name]
        w = self.workers[a["worker"]]
        expanding = a["action"] == "expand"
        if result is not None:
            w["last_mono"] = max(w["last_mono"], result["end"])
            for rank in result.get("ranks", ()):
                if "spack" in rank.get("observed", {}):
                    self.spack_locks.add(rank["observed"]["spack"]["lock_digest"])
        a.update(status=outcome, finished_ns=now, result=result)
        if children is not None and outcome == "succeeded":
            row["children"] = [t.id for t in children]
            self._success(name, now)
            self._add(children, name, now)
            return
        if result is not None and "execution" in result:
            run = result["execution"]
            kind = task.step["name"]
            self.peaks[kind] = max(self.peaks[kind], result["peak_mib"])
            if outcome == "succeeded":
                w["completed"] += 1
                self.durations[kind].append(run["elapsed_ns"])
                # Command overruns belong to the task kind, not its worker class.
                overhead = result["end"] - a["mono"] - run["elapsed_ns"]
                self.overheads[w["class"]] = max(overhead, self.overheads[w["class"]] // 2)
                row["outputs"] = run["outputs"]
                self._success(name, now)
                return
            if outcome == "oom":
                self.peaks[kind] = max(self.peaks[kind], 2 * a["memory"])
        if not expanding and outcome == "walltime":
            row["min_runtime"] = max(row["min_runtime"], a["timeout_ms"] // 1000)
        w["failed_attempts"] += 1
        uncertain = outcome in (
            "lost",
            "interrupted",
            "worker_error",
            "walltime",
            "killed",
            "oom",
            "invalid_receipt",
            "grant_timeout",
        )
        count = len(row["decisions" if expanding else "attempts"])
        if uncertain and (expanding or task.repeatable) and count < self.manifest["max_attempts"]:
            if not expanding and row["request"]["cache"] in flow_cache.PUBLISH:
                slot = flow_cache.pool_slot(a["request"], a["key"])
                del self.producing[slot]
                # The original task owns the bounded retry. A ready alias
                # cannot reset that budget under a different logical name.
                self.failed_keys[slot] = name
            if not expanding:
                _clear_request(row)
            row.update(status="deciding" if expanding else "ready", released_ns=now)
            self.ready[name] = None
            self._check_pin(name)
        else:
            unknown = uncertain and not task.repeatable and not expanding
            reason = result.get("error", outcome) if result else outcome
            self._fail(name, "unknown_outcome" if unknown else "failed", reason, w)

    def report(self):
        statuses = {}
        for name, row in self.nodes.items():
            status = row["status"]
            if status == "waiting" and any(
                statuses[p] in ("failed", "blocked", "unknown_outcome")
                for p in self.tasks[name].dependencies
            ):
                status = "blocked"
            if self.stopped and status in ("waiting", "ready", "deciding"):
                status = "cancelled"
            statuses[name] = status
        counts = Counter(statuses.values())
        if counts["unknown_outcome"]:
            status = "unknown_outcome"
        elif self.cancellation and counts["succeeded"] != len(self.tasks):
            status = "cancelled" if self.complete else "draining"
        elif self.exhausted and counts["succeeded"] != len(self.tasks):
            status = "budget_exhausted"
        elif self.complete:
            status = "succeeded" if counts["succeeded"] == len(self.tasks) else "failed"
        else:
            status = "running" if self.live else "incomplete"
        return {
            "status": status,
            "complete": self.complete,
            "stopped": self.stopped,
            "cancellation": self.cancellation,
            "budget": {**self.budget.report(), "exhausted": self.exhausted},
            "counts": dict(counts),
            "statuses": statuses,
            "failures": {k: self.nodes[k]["error"] for k in sorted(self.failures)},
            "running": {
                k: {
                    field: a[field]
                    for field in (
                        "worker",
                        "token",
                        "action",
                        "at",
                        "cpus",
                        "devices",
                        "memory",
                        "timeout_ms",
                    )
                }
                for k, a in self.running.items()
            },
            "workers": self.workers,
            "peak_allocations": self.peak_allocations,
            "zero_work": [wid for wid, w in self.workers.items() if not w["completed"]],
            "outstanding": [
                k for k, v in statuses.items() if v in ("waiting", "ready", "running", "deciding")
            ],
        }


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

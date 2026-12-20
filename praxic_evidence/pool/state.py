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

from .. import capture, worker
from ..engines import payload
from ..engines.scheduling import WorkerClass
from ..instruments import slurm
from ..records import nonempty, require
from ..store import Error
from . import spec
from .spec import Resources, Task

SECOND = 10**9
LIVE = {"active", "draining"}


def check(condition, message):
    require(condition, message, "corrupt")


def _token(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _positive(value):
    return type(value) is int and value > 0


def check_captures(run, size):
    """Verify all bytes referenced by an execution, even after a failed command."""
    for stream in capture.STREAMS:
        key = run[stream + "_blob"]
        if key is not None:
            check(
                size(key) == min(run[stream + "_bytes"], capture.MAX_OUTPUT_BYTES),
                "Invalid captured stream size",
            )
    for key in run["outputs"].values():
        check(size(key) <= capture.MAX_OUTPUT_BYTES, "Oversized captured output")


def _outcome(result, attempt, allocation):
    """Tie a receipt to this actual process, command, claim interval and output contract."""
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
                and truncated is (count > capture.MAX_OUTPUT_BYTES),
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
            and run["elapsed_ns"] <= attempt["timeout_ms"] * 10**6 + capture.GRACE_NS
            and start + run["elapsed_ns"] <= attempt["deadline"] + capture.GRACE_NS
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
    def __init__(self, manifest):
        self.manifest = manifest
        self.policy = spec.check_config(manifest)
        self.classes = {k: WorkerClass(**v) for k, v in manifest["classes"].items()}
        self.tasks = {}
        self.nodes = {}
        self.outputs = {}
        self.consumers = defaultdict(list)
        self.ready = {}
        self.waiting = {}
        self._capacities = {}
        self.running = {}
        self.producing = {}
        self.followers = {}
        self.failed_keys = {}
        self.waiters = defaultdict(list)
        self.bindings = dict(manifest["cache"])
        self.workers = {}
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
            self._release(name, now)

    def _release(self, name, now):
        row = self.nodes[name]
        if all(self.nodes[p]["status"] == "succeeded" for p in self.tasks[name].dependencies):
            self.waiting.pop(name, None)
            row.update(status="ready", released_ns=now)
            self.ready[name] = None

    @property
    def live(self):
        return {k: w for k, w in self.workers.items() if w["state"] in LIVE}

    @property
    def stopped(self):
        return bool(self.failures) and self.manifest["failure_mode"] == "fail_fast"

    @property
    def complete(self):
        return not self.running and (self.stopped or not self.ready)

    def resources(self, name):
        task = self.tasks[name]
        if self.nodes[name]["status"] == "deciding":
            return Resources(memory=min(task.resources.memory, 64), host=task.resources.host)
        return task.resources

    def memory(self, name):
        r = self.resources(name)
        if self.nodes[name]["status"] == "deciding":
            return r.memory
        learned = self.peaks[self.tasks[name].step["name"]]
        if r not in self._capacities:
            self._capacities[r] = max(w.memory for w in self.classes.values() if r.fits(w))
        maximum = self._capacities[r]
        return min(maximum, max(r.memory, learned))

    def available_ns(self, w, elapsed):
        """Budget for payloads after staging, startup, capture and observed overruns.

        Round the class high-water mark up to the granularity of task estimates.
        A fresh allocation can still run a task estimated to take all but
        its first second, as promised by the class admission check.
        """
        left = w["duration_ns"] - max(0, elapsed)
        if elapsed < SECOND and w["last_mono"] == w["start_mono"]:
            return max(0, left)
        overhead = self.overheads[w["class"]]
        reserve = ((overhead + SECOND - 1) // SECOND) * SECOND
        return max(0, left - reserve)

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

    def identify(self, name, wid, cpus, devices):
        info = self.workers[wid]
        facts = info["facts"].copy()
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
            self.history.append(event)
            if event["op"] != "heartbeat":
                self.followers.clear()

        return accept

    def apply(self, event):
        self.transition(event)()

    def _validate(self, event):
        op, now = event["op"], event["at"]
        check(_positive(now), "Invalid pool event time")
        if op == "retry":
            row = self.nodes[event["task"]]
            check(
                event.keys() == {"op", "at", "task", "reason"}
                and row["status"] == "unknown_outcome"
                and nonempty(event["reason"])
                and not self.live,
                "Invalid retry decision",
            )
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
                return partial(w.update, state="draining", reason=event["reason"])
            active = [k for k, a in self.running.items() if a["worker"] == wid]
            check(op == "lost" or not active, "Busy worker retired")
            return partial(self._retire, event, w, active)
        if op == "heartbeat":
            check(event.keys() == keys, "Invalid heartbeat")
            return partial(w.update, heartbeat_ns=now)
        if op in ("start", "reuse", "miss", "block"):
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
                    or (attempt["action"] == "expand" and outcome == "timeout"),
                    "Missing process receipt",
                )
            else:
                children = self.check_result(attempt, result)
                check(outcome == classify(attempt, result), "Inconsistent process outcome")
            return partial(self._end, name, outcome, now, result, children)
        raise Error("corrupt", f"Unsupported pool event {op}")

    def _retry(self, event):
        name = event["task"]
        self.failures.remove(name)
        row = self.nodes[name]
        row.pop("error", None)
        row["retries"].append(event)
        self._release(name, event["at"])

    def _retire(self, event, w, active):
        for name in active:
            self._end(name, "lost", event["at"])
        w.update(
            state="lost" if event["op"] == "lost" else "exited",
            reason=event["reason"],
            end_ns=event["at"],
        )

    def _check_join(self, wid, event):
        w = event["info"]
        wc = self.classes[w["class"]]
        cpus, devices = w["cpus"], w["devices"]
        check(
            _token(wid)
            and wid not in self.workers
            and len(self.live) < self.manifest["allocation_limit"]
            and len(self.workers) < self.manifest["max_allocations"],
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
        payload.command_environment(len(cpus), devices, cuda_order=w.get("cuda_order"))
        check(
            isinstance(w["facts"], dict) and w["facts"].keys() <= set(self.policy.record),
            "Undeclared worker observation",
        )
        if "cuda" in self.policy.record:
            check(self.policy.cuda_devices(w["facts"]) == devices, "Inconsistent device assignment")
        if mask := self.policy.cpus():
            check(set(cpus) <= set(mask), "CPU assignment exceeds policy mask")
        for field, expected in (("affinity", cpus), ("hostname", w["host"]), ("slurm", w["slurm"])):
            if field in w["facts"]:
                check(w["facts"][field] == expected, f"Inconsistent allocation {field}")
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
            heartbeat_ns=event["at"],
            completed=0,
            failed_attempts=0,
        )
        self.peak_allocations = max(self.peak_allocations, len(self.live))
        for name in self.ready:
            if self.nodes[name]["released_ns"] is None:
                self.nodes[name]["released_ns"] = event["at"]

    def offer(self, name, wid, cpus, devices):
        """Derive the only admissible action on this assignment from the frozen policy."""
        r = self.resources(name)
        event = {
            "op": "start",
            "worker": wid,
            "task": name,
            "cpus": cpus[: r.cores],
            "devices": devices[: r.gpu],
            "memory": self.memory(name),
            "action": "execute",
        }
        if self.nodes[name]["status"] == "deciding":
            event["action"] = "expand"
            return event, None, None
        req, policy, key = self.identify(name, wid, event["cpus"], event["devices"])
        event["key"] = key
        if policy["cache"] == "read_only" and policy["missing"]:
            event.update(op="miss")
        elif policy["cache"] != "off":
            check(key not in self.producing, "Duplicate in-flight computation")
            if key in self.bindings:
                event.update(op="reuse", source=self.bindings[key]["source"])
            elif key in self.failed_keys and self.failed_keys[key] != name:
                event.update(op="block", producer=self.failed_keys[key])
            elif policy["cache"] == "read_only":
                event.update(op="miss")
        return event, req, policy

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
        check(
            _positive(event["mono"])
            and w["last_mono"] <= event["mono"]
            and len(cpus) >= r.cores
            and len(devices) >= r.gpu
            and self.memory(name) <= memory
            and (not r.host or w["host"] == r.host)
            and (not r.exclusive or len(cpus) == len(w["cpus"]))
            and elapsed >= 0
            and self.available_ns(w, elapsed) >= r.seconds * SECOND
            and event["cpus"] == cpus[: r.cores]
            and event["devices"] == devices[: r.gpu]
            and event["memory"] == self.memory(name),
            f"Resource or walltime violation for {name}",
        )
        expected, req, policy = self.offer(name, wid, cpus, devices)
        expected.update(at=event["at"], mono=event["mono"])
        if expected["op"] == "start":
            token = event["token"]
            check(_token(token) and token not in self.tokens, "Invalid claim")
            expected["token"] = token
            attempts = row["decisions" if decision else "attempts"]
            check(
                len(attempts) < self.manifest["max_attempts"] + len(row["retries"]),
                "Too many attempts",
            )
        check(
            event == expected
            and _positive(event["memory"])
            and all(type(cpu) is int for cpu in event["cpus"]),
            "Claim disagrees with computation identity or reuse policy",
        )
        return partial(self._start, event, w, req, policy)

    def _start(self, event, w, req, policy):
        name, wid = event["task"], event["worker"]
        row = self.nodes[name]
        w["last_mono"] = event["mono"]
        del self.ready[name]
        if req is not None:
            key = event["key"]
            row.update(
                request=req,
                key=key,
                decision=policy,
                allocation={
                    "worker": wid,
                    "hostname": w["host"],
                    "affinity": event["cpus"],
                    "devices": event["devices"],
                    "memory_mib": event["memory"],
                },
            )
            if event["op"] == "reuse":
                row.update(reuse=event, outputs=self.bindings[key]["outputs"])
                self._success(name, event["at"])
                return
            if event["op"] == "block":
                row.update(status="blocked", blocked_by=event["producer"])
                self.waiters[event["producer"]].append(name)
                return
            if event["op"] == "miss":
                reason = "missing_observations" if policy["missing"] else "cache_miss"
                self._fail(name, "failed", reason, w)
                return
            if policy["cache"] == "use":
                self.producing[key] = name
        self.tokens.add(event["token"])
        decision = event["action"] == "expand"
        claim = dict(
            event,
            exclusive=self.resources(name).exclusive,
            request=row["request"],
            status="running",
        )
        claim["deadline"] = w["start_mono"] + w["duration_ns"]
        limit = 30000 if decision else row["request"]["timeout_ms"]
        claim["timeout_ms"] = min(limit, (claim["deadline"] - event["mono"]) // 10**6)
        row["decisions" if decision else "attempts"].append(claim)
        self.running[name] = claim
        row["status"] = "running"

    def _success(self, name, now):
        row = self.nodes[name]
        if self.tasks[name].expand and "children" not in row:
            row.update(status="deciding", released_ns=now)
            self.ready[name] = None
        else:
            row.update(status="succeeded", finished_ns=now)
            key = row["key"]
            # A failed decision must not turn a failed logical stage into
            # a successful producer for its siblings or for a later pool.
            if self.producing.get(key) == name:
                del self.producing[key]
                self.bindings[key] = {"source": {"task": name}, "outputs": row["outputs"]}
            # Reconsider followers after an investigated retry, even if a
            # different assignment changed the producer's observed identity.
            # Each follower still has to match its own full computation key.
            for attempt in row["attempts"]:
                if self.failed_keys.get(attempt["key"]) == name:
                    del self.failed_keys[attempt["key"]]
            for waiter in self.waiters.pop(name, ()):
                self.nodes[waiter].pop("blocked_by")
                self._release(waiter, now)
            for child in self.consumers[name]:
                self._release(child, now)

    def _fail(self, name, status, reason, allocation):
        row = self.nodes[name]
        row.update(status=status, error=reason)
        allocation.setdefault("failed_tasks", []).append(name)
        if self.producing.get(row["key"]) == name:
            del self.producing[row["key"]]
            self.failed_keys[row["key"]] = name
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
            _outcome(result, attempt, self.workers[attempt["worker"]])
        return None

    def _end(self, name, outcome, now, result=None, children=None):
        a = self.running.pop(name)
        row, task = self.nodes[name], self.tasks[name]
        w = self.workers[a["worker"]]
        expanding = a["action"] == "expand"
        if result is not None:
            w["last_mono"] = max(w["last_mono"], result["end"])
        a.update(status=outcome, finished_ns=now, result=result)
        if children is not None:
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
                # Measure the complete time spent holding a reservation.
                # Under contention even the command can outlast its estimate.
                # An unusually short command must not hide staging costs.
                covered = min(task.resources.seconds * SECOND, run["elapsed_ns"])
                overhead = result["end"] - a["mono"] - covered
                self.overheads[w["class"]] = max(self.overheads[w["class"]], overhead)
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
        )
        count = len(row["decisions" if expanding else "attempts"])
        if uncertain and (expanding or task.repeatable) and count < self.manifest["max_attempts"]:
            if not expanding and row["request"]["cache"] == "use":
                del self.producing[a["key"]]
                # The original task owns the bounded retry. A ready alias
                # cannot reset that budget under a different logical name.
                self.failed_keys[a["key"]] = name
            row.update(status="deciding" if expanding else "ready", released_ns=now)
            self.ready[name] = None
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
        elif self.complete:
            status = "succeeded" if counts["succeeded"] == len(self.tasks) else "failed"
        else:
            status = "running" if self.live else "incomplete"
        return {
            "status": status,
            "complete": self.complete,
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


def classify(attempt, result):
    if "error" in result:
        return "error"
    if attempt["action"] == "expand":
        return "succeeded"
    run = result["execution"]
    if result["oom"]:
        return "oom"
    if run["status"] == "failed" and run["signal"] == signal.SIGKILL:
        return "killed"
    if run["status"] == "timeout" and attempt["timeout_ms"] < attempt["request"]["timeout_ms"]:
        return "walltime"
    if run["status"] == "interrupted" and result["end"] >= attempt["deadline"]:
        return "walltime"
    return run["status"]

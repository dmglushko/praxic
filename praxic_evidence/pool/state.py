"""Pool transitions shared by workers, readers and the offline receipt verifier.

A successful link gives the event its position in the history. Ownership is
an attempt token, never just a task or process name. All resource accounting
below uses this order, without comparing monotonic clocks across machines.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from functools import partial

from .. import flow_cache
from ..engines.scheduling import WorkerClass
from ..policy import matches
from ..records import nonempty, require
from ..store import Error
from . import allocations, observers, receipts, retry, spec
from .budget import MS, Budget
from .receipts import check, positive
from .spec import Resources, Task

LIVE = {"active", "draining"}
LOCALITY_LOST = "local_to allocation ended"
LOCALITY_UNFIT = "local_to allocation cannot host task"
LOCALITY_CACHED = "local_to requires an execution in this pool. Use fresh for the upstream"


def _token(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _clear_request(row):
    """Keep earlier requests on their own attempts when a task becomes ready again."""
    for field in ("request_op", "request", "key", "decision", "allocation"):
        row.pop(field, None)


class State:
    """Apply one ordered journal prefix. Only accepted transitions mutate the pool.

    Live readers can subscribe to accepted events with planning.Hints. A
    transition must be decidable from the plan, prior events and saved blobs.
    """

    def __init__(self, manifest, *, blobs=None, hints=None):
        self.hints = hints
        self.manifest = manifest
        self.budget = Budget(manifest)
        self.cancellation = None
        self.exhausted = None
        self.budget_skipped = None
        self.policy = spec.check_config(manifest)
        self.classes = {k: WorkerClass(**v) for k, v in manifest["classes"].items()}
        self.tasks = {}
        self.nodes = {}
        self.outputs = {}
        self.consumers = defaultdict(list)
        self.ready = {}
        self.waiting = {}
        self.running = {}
        self.unfinished_steps = []
        self.producing = {}
        self.observation_blobs = blobs
        self.spack_locks = set()
        self.failed_keys = {}
        self.waiters = defaultdict(list)
        self.bindings = {k: v for k, v in manifest["cache"].items() if not v.get("refresh_only")}
        self.retry_candidates = {
            entry["retry_key"] for entry in self.bindings.values() if "retry_key" in entry
        }
        # Tasks that must share the allocation of an upstream, by upstream
        # and, once released, by the worker that ran it.
        self.local = defaultdict(list)
        self.content_slots = defaultdict(set)
        self.expanding = set()
        self.pins = defaultdict(list)
        self.workers = {}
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
            or (
                r.numa
                and r.cores > max(len(group) for group in allocations.domains(self.workers[wid]))
            )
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

    def affordable(self, name):
        """May a ready task make an offer, including a speculative cache probe?"""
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

    def free(self, wid):
        return allocations.available(wid, self.workers[wid], self.running.values())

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
            if self.hints is not None:
                self.hints.accepted(event, self)

        return accept

    def apply(self, event):
        self.transition(event)()

    def _validate(self, event):
        op, now = event["op"], event["at"]
        check(positive(now), "Invalid pool event time")
        if op == "extend":
            check(
                event.keys() == {"op", "at", "max_allocations", "reason"}
                and positive(event["max_allocations"])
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
            retry.check_event(self, event)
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
                    outcome == receipts.classify(attempt, result, self.budget),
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
        # Reopen even if a previous authorization ended at a failed probe.
        row["status"] = "waiting"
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
        allocations.check_worker(
            w,
            wc,
            policy=self.policy,
            thread_variables=self.manifest["execution"]["thread_variables"],
            workers=self.workers.values(),
            live=self.live.values(),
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

    def offer(self, name, wid, cpus, devices, *, memory, observation=None):
        """Resolve cache policy for a selected, already allocated resource set."""
        event = {
            "op": "start",
            "worker": wid,
            "task": name,
            "cpus": cpus,
            "devices": devices,
            "memory": memory,
            "action": "execute",
        }
        if self.nodes[name]["status"] == "deciding":
            event["action"] = "expand"
            return event, None, None
        task = self.tasks[name]
        observed = None
        if observers.selected(self.policy, task):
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
            if slot in self.producing:
                return None, None, None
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
        allocations.check_placement(
            event,
            w,
            self.classes[w["class"]],
            r,
            free=self.free(wid),
            pin=None if decision else self.pinned(name),
        )
        task = self.tasks[name]
        if not decision and (names := observers.selected(self.policy, task)):
            check("spack" not in names or self.observation_blobs is not None, "Missing Spack blobs")
            observers.verify(
                event.get("observation"),
                names,
                task,
                event["cpus"],
                self.manifest["programs"],
                blobs=self.observation_blobs,
            )
        expected, req, policy = self.offer(
            name,
            wid,
            event["cpus"],
            event["devices"],
            memory=event["memory"],
            observation=event.get("observation"),
        )
        check(expected is not None, "Duplicate in-flight computation")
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
                positive(event["timeout_ms"])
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
                    self.retry_candidates.add(retry.candidate_key(req, key))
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
                    self.retry_candidates.add(retry.candidate_key(row["request"], slot))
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
            and positive(result.get("end"))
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
            receipts.check_execution(
                result,
                attempt,
                self.workers[attempt["worker"]],
                self.manifest["execution"]["grace_ns"],
            )
            if "launch" in attempt["request"]["conditions"]:
                receipts.check_ranks(
                    attempt,
                    result,
                    task=self.tasks[attempt["task"]],
                    policy=self.policy,
                    programs=self.manifest["programs"],
                    blobs=self.observation_blobs,
                    job=self.workers[attempt["worker"]]["slurm"]["job_id"],
                    nodes=self.nodes,
                )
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
        if outcome == "succeeded":
            w["completed"] += 1
            row["outputs"] = result["execution"]["outputs"]
            self._success(name, now)
            return
        if not expanding and outcome == "walltime":
            row["min_runtime"] = max(row["min_runtime"], a["timeout_ms"] // 1000)
        w["failed_attempts"] += 1
        uncertain = outcome in retry.UNCERTAIN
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
            statuses[name] = retry.reported_status(row, status)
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

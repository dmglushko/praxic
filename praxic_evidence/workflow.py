"""Small sequential workflows. Python chooses branches. The store holds the receipts."""

from pathlib import Path

from . import capture, flow_cache, flow_spec, worker
from .graph import View
from .records import nonempty, require, typed
from .store import Error, canonical


def _one(items, description):
    matches = list(items)
    require(len(matches) <= 1, f"Ambiguous {description}", "ambiguous_run")
    return matches[0] if matches else None


def _find(view, study, run_id):
    return _one(
        view.runs(study, run_id),
        f"workflow {run_id}",
    )


def _requests(view, run):
    if not run:
        return []
    rows = [r for r in view.related("request", run["id"]) if r.get("workflow") == run["id"]]
    require(
        len({r["step"] for r in rows}) == len(rows), "Conflicting step requests", "step_conflict"
    )
    return sorted(rows, key=lambda row: row["ordinal"])


def _match(requests, fields, *, recovery_view=None):
    old = next((r for r in requests if r["step"] == fields["step"]), None)
    if old is not None:
        # A new scheduler job can reattach to an existing worker receipt.
        # Keep all requested identity fields, including any Slurm facts
        # explicitly required by the cache policy, in the comparison.
        if (
            recovery_view is not None
            and "slurm" in fields.get("observed", {})
            and "slurm" in old.get("observed", {})
            and any(_receipt(recovery_view, old).values())
        ):
            fields = {
                **fields,
                "observed": {**fields["observed"], "slurm": old["observed"]["slurm"]},
            }
        require(
            canonical(fields) == canonical({k: old.get(k) for k in fields}),
            f"Step {fields['step']} changed. Choose a new run ID.",
            "step_conflict",
        )
    return old


def _balance(view, run, requests):
    """Charge command time once per execution, including failed attempts."""
    ids = {r["id"] for r in requests}
    starts = [r for r in view.related_many("attempt", ids) if r["request"] in ids]
    completed = {
        e["attempt"]: e for e in view.related_many("execution", ids) if e["request"] in ids
    }
    pending = {a["request"] for a in starts if a["id"] not in completed}
    used = sum(e["elapsed_ns"] or 0 for e in completed.values())
    return {
        "launches": len(starts),
        "launches_left": max(0, run["max_steps"] - len(starts)),
        "elapsed_ns": used,
        "remaining_ms": None
        if pending
        else max(0, run["wall_seconds"] * 1000 - (used + 999999) // 1000000),
        "unresolved_requests": sorted(pending),
    }


def _budget(view, run, requests):
    balance = _balance(view, run, requests)
    require(
        not balance["unresolved_requests"],
        "Resolve the outstanding attempt before starting more work",
        "unresolved_attempt",
    )
    left = balance["remaining_ms"]
    require(
        balance["launches_left"] > 0 and left > 0,
        "Workflow launch count or total command time exhausted",
        "budget_exceeded",
    )
    return left


def _receipt(view, request):
    rows = {}
    for kind in ("attempt", "execution", "cache_hit", "step_result"):
        rows[kind] = _one(
            (r for r in view.related(kind, request["id"]) if r.get("request") == request["id"]),
            f"{kind} for step {request['step']}",
        )
    require(
        not (rows["cache_hit"] and (rows["attempt"] or rows["execution"])),
        "A workflow step has both reuse and execution records",
        "corrupt",
    )
    if rows["execution"]:
        require(
            rows["attempt"] and rows["execution"]["attempt"] == rows["attempt"]["id"],
            "Execution with missing or inconsistent attempt",
            "corrupt",
        )
    return rows


def _summary(view, request, receipt, *, duplicate):
    run, hit, done, attempt = (
        receipt[k] for k in ("execution", "cache_hit", "step_result", "attempt")
    )
    status = "not_started"
    if done:
        require(
            done["execution"] == (hit["execution"] if hit else (run or {}).get("id"))
            and done["hit"] == (hit or {}).get("id"),
            "Incomplete step receipt",
            "corrupt",
        )
        status = "succeeded" if hit else run["status"]
    elif hit or run:
        # A worker may have finished while the coordinator was down. A read
        # can report this, but only an explicit resume may publish artifacts.
        status = "needs_resume"
    elif attempt:
        try:
            status = worker.state(view, attempt)
        except Error as exc:
            if exc.code != "has_outcome":
                raise
            # The worker finished after the read view was taken.
            status = "needs_resume"
    result = {
        "name": request["step"],
        "request": request["id"],
        "attempt": attempt["id"] if attempt else None,
        "execution": hit["execution"] if hit else (run or {}).get("id"),
        "elapsed_ns": (run or {}).get("elapsed_ns"),
        "cached": bool(hit),
        "hit": (hit or {}).get("id"),
        "drift": (hit or {}).get("drift", []),
        "status": status,
        "duplicate": duplicate,
        "error": (run or {}).get("error"),
        "stdout": (done or {}).get("stdout"),
        "stderr": (done or {}).get("stderr"),
        "outputs": (done or {}).get("outputs", {}),
        "result": (done or {}).get("id"),
        "binding": (done or {}).get("binding"),
    }
    if status == "succeeded":
        require(
            sorted(result["outputs"]) == request["outputs"], "Missing workflow outputs", "corrupt"
        )
        for name, key in _mapping(result).items():
            artifact = typed(view.store, key, "artifact")
            require(
                artifact["execution"] == result["execution"]
                and artifact.get("hit") == result["hit"]
                and artifact["stream"] == (name if name in capture.STREAMS else "file")
                and (name in capture.STREAMS or artifact["source"] == name),
                f"Step result cites a different producer or output for {name}",
                "corrupt",
            )
            capture.verify_artifact(view.store, artifact)
    return result


def _mapping(result):
    return {**result["outputs"], **{k: result[k] for k in capture.STREAMS}}


def _publish_artifacts(store, request, execution, hit):
    """Replay publication using only the immutable worker or cache receipt."""
    study = request["study"]
    if hit:
        artifacts = {}
        for name, key in hit["artifacts"].items():
            original = typed(store, key, "artifact")
            fields = {
                k: original[k] for k in ("stream", "source", "blob", "truncated", "execution")
            }
            new = store.add(
                "artifact",
                study,
                {
                    **fields,
                    "origin": "reused",
                    "original": key,
                    "hit": hit["id"],
                    "imported_ns": None,
                },
                parents=[key, hit["id"]],
            )
            capture.verify_artifact(store, new)
            artifacts[name] = new["id"]
        return artifacts
    artifacts = capture._artifacts(store, study, execution, {})
    for name, blob in execution["outputs"].items():
        fields = {
            "stream": "file",
            "source": name,
            "blob": blob,
            "truncated": False,
            "imported_ns": None,
            "origin": "captured",
            "execution": execution["id"],
        }
        artifacts[name] = store.add("artifact", study, fields, parents=[execution["id"]])["id"]
    return artifacts


def _finish(view, request, *, duplicate):
    """Recover a committed outcome. This function can never launch work."""
    store = view.store
    receipt = _receipt(view, request)
    run, hit = receipt["execution"], receipt["cache_hit"]
    if not run and not hit:
        summary = _summary(view, request, receipt, duplicate=duplicate)
        if summary["status"] != "needs_resume":
            return summary
        # A concurrent worker publication was detected by state(). Re-open
        # once, without submitting another attempt or repeating a cache lookup.
        view = View(store)
        receipt = _receipt(view, request)
        run = receipt["execution"]
        require(run, "Worker outcome disappeared during resume", "corrupt")
    if not receipt["step_result"] and (run or hit):
        with store.batch():
            artifacts = _publish_artifacts(store, request, run, hit)
            binding = hit["binding"] if hit else None
            if not hit and run["status"] == "succeeded" and request["cache"] in ("use", "refresh"):
                try:
                    binding = flow_cache.publish(store, View(store), request, run, artifacts)["id"]
                except Error as exc:
                    if exc.code not in {"binding_exists", "stale_producer"}:
                        raise
                    # A coordinator recovering an older successful run must
                    # preserve that result without replacing a newer binding.
            fields = {
                "request": request["id"],
                "execution": hit["execution"] if hit else run["id"],
                "stdout": artifacts["stdout"],
                "stderr": artifacts["stderr"],
                "outputs": {k: v for k, v in artifacts.items() if k not in capture.STREAMS},
                "hit": (hit or {}).get("id"),
                "binding": binding,
            }
            parents = [
                request["id"],
                fields["execution"],
                fields["hit"],
                binding,
                *artifacts.values(),
            ]
            receipt["step_result"] = store.add(
                "step_result", request["study"], fields, parents=[k for k in parents if k]
            )
    return _summary(view, request, receipt, duplicate=duplicate)


def _launch(store, view, header, rows, fields, request=None):
    """Only this path may initiate a new attempt or a new use of old results."""
    mode = fields["cache"]
    match = None
    if mode in ("use", "read_only"):
        match = flow_cache.lookup(view, {**fields, "study": header["study"]})
        require(
            mode != "read_only" or match is not None,
            f"Step {fields['step']} has no verified cache entry",
            "cache_miss",
        )
    if not match:
        remaining_ms = _budget(view, header, rows)
    if request is None:
        parents = [header["id"], *fields["about"]]
        parents.extend(f["artifact"] for f in fields["inputs"] if "artifact" in f)
        request = store.add(
            "request",
            header["study"],
            {**fields, "workflow": header["id"], "ordinal": len(rows)},
            parents=parents,
        )
    if match:
        flow_cache.hit(store, request, match)
    else:
        worker.launch(store, request, remaining_ms)
    return request


class Workflow:
    """One named local run. Reopen with the same configuration to resume it."""

    def __init__(
        self,
        store,
        study,
        run_id,
        *,
        cwd,
        max_steps=flow_spec.DEFAULT_STEPS,
        wall_seconds=flow_spec.DEFAULT_SECONDS,
        plan=None,
        cuda_devices=None,
    ):
        require(nonempty(run_id) and nonempty(study), "Give a run ID and a study")
        flow_spec.limits(max_steps, wall_seconds)
        self.store = store
        self.study = study
        self.cwd = Path(cwd).resolve(strict=True)
        self.run_id = run_id
        self.spec = {
            "run_id": run_id,
            "cwd": str(self.cwd),
            "max_steps": max_steps,
            "wall_seconds": wall_seconds,
            "plan": plan,
        }
        if cuda_devices is not None:
            capture.worker_environment(cuda_devices)
            self.spec["cuda_devices"] = cuda_devices.copy()

    def _header(self, view):
        match = _find(view, self.study, self.run_id)
        if match:
            require(
                canonical(self.spec) == canonical({k: match[k] for k in self.spec}),
                "Workflow configuration changed. Choose a new run ID.",
                "step_conflict",
            )
        return match

    def step(self, name, argv, **options):
        """Execute, recover or reuse a single step, preserving the original producer."""
        step = {"name": name, "argv": argv, **options}
        flow_spec.validate(step)
        with self.store.lock("workflow:" + self.study):
            view = View(self.store)
            view.require_complete()
            header = self._header(view)
            rows = _requests(view, header)
            fields = flow_spec.prepare(view, self.cwd, step, preview=False)
            if "cuda_devices" in self.spec:
                fields["cuda_devices"] = self.spec["cuda_devices"]
                fields["environment"] = capture.worker_environment(fields["cuda_devices"])
            request = _match(rows, fields, recovery_view=view)
            # An attempt is durable before spawn. Under this lock an empty
            # receipt is the only resumable gap before launch or cache use.
            if request and any(_receipt(view, request).values()):
                return _finish(view, request, duplicate=True)
            if not header:
                header = self.store.add("workflow_run", self.study, self.spec)
            submit = _launch(self.store, view, header, rows, fields, request)
            return _finish(View(self.store), submit, duplicate=request is not None)


def _report(view, run, steps):
    outcome = next((r["status"] for r in steps if r["status"] != "succeeded"), "succeeded")
    if outcome == "succeeded" and run["plan"] and len(steps) < len(run["plan"]):
        outcome = "incomplete"
    return {
        "id": run["id"],
        "run_id": run["run_id"],
        "status": outcome,
        "steps": steps,
        "study": run["study"],
        "budget": _balance(view, run, _requests(view, run)),
    }


def status(store, study, run_id):
    view = View(store)
    view.require_complete()
    run = _find(view, study, run_id)
    if not run:
        studies = sorted(
            {r["study"] for r in view.by_kind["workflow_run"] if r["run_id"] == run_id}
        )
        hint = (
            f". Set --study before flow. Available studies {', '.join(studies)}" if studies else ""
        )
        raise Error("not_found", f"Unknown workflow run {run_id} in study {study}{hint}")
    steps = [_summary(view, r, _receipt(view, r), duplicate=False) for r in _requests(view, run)]
    return _report(view, run, steps)


def _flow(store, study, run_id, path):
    path = path.resolve(strict=True)
    spec = flow_spec.load(path)
    return Workflow(store, study, run_id, cwd=path.parent, plan=spec.pop("steps"), **spec)


def run(store, study, plan, *, run_id):
    flow = _flow(store, study, run_id, plan)
    available = {}
    steps = []
    for step in flow.spec["plan"]:
        resolved = flow_spec.resolve(step, available)
        result = flow.step(**resolved)
        steps.append(result)
        if result["status"] != "succeeded":
            break
        available[step["name"]] = _mapping(result)
    view = View(store)
    return _report(view, flow._header(view), steps)


def plan(store, study, plan, *, run_id=None):
    """Look up only known inputs. Never turn a planning miss into a launch."""
    flow = _flow(store, study, run_id or "preview", plan)
    view = View(store)
    view.require_complete()
    header = flow._header(view) if run_id is not None else None
    rows = _requests(view, header)
    steps, available = [], {}
    balance = _balance(view, flow.spec, rows)
    available_launches = balance["launches_left"]
    pending_bindings = set()
    for spec in flow.spec["plan"]:
        name = spec["name"]
        step = flow_spec.resolve(spec, available)
        preview = {"name": name, "action": "deferred"}
        steps.append(preview)
        if not step:
            continue
        fields = flow_spec.prepare(view, flow.cwd, step, preview=True)
        preview["content_key"] = flow_cache.key(fields)
        preview["cache_name"] = fields["cache_name"]
        previous = _match(rows, fields)
        if previous and any(_receipt(view, previous).values()):
            summary = _summary(view, previous, _receipt(view, previous), duplicate=True)
            preview.update(action="resume", status=summary["status"], request=previous["id"])
            if summary["status"] == "succeeded":
                available[name] = _mapping(summary)
            continue
        if previous:
            preview.update(status="not_started", request=previous["id"])
        match = None
        slot = (
            ("name", fields["cache_name"])
            if fields["cache_name"]
            else ("file", preview["content_key"])
        )
        if fields["cache"] in ("use", "read_only"):
            if slot in pending_bindings:
                continue
            match = flow_cache.lookup(view, {**fields, "study": study})
        if match:
            preview.update(action="reuse", binding=match["binding"]["id"], drift=match["drift"])
            available[name] = match["artifacts"]
        elif fields["cache"] == "read_only":
            preview.update(action="blocked", reason="cache_miss")
        elif balance["unresolved_requests"]:
            preview.update(action="blocked", reason="unresolved_attempt")
        elif not available_launches or not balance["remaining_ms"]:
            preview.update(action="blocked", reason="budget_exceeded")
        else:
            preview["action"] = "run"
            available_launches -= 1
            if fields["cache"] in ("use", "refresh"):
                pending_bindings.add(slot)
    return {
        "study": study,
        "run_id": run_id,
        "max_steps": flow.spec["max_steps"],
        "wall_seconds": flow.spec["wall_seconds"],
        "steps": steps,
        "budget": balance,
    }

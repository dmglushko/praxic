"""Explain data and expansion paths without changing plan-wide support."""

from collections import defaultdict, deque

from . import dispatch, experiments
from .store import Error

_INVALID = (Error, KeyError, TypeError, ValueError, IndexError, AttributeError)


def _paths(parents, direct):
    """Keep all edges for joins and one deterministic shortest example per stage."""
    children = defaultdict(list)
    for name in sorted(parents):
        for parent in parents[name]:
            children[parent].append(name)
    paths = {name: [direct[name][0]["source"], name] for name in sorted(direct)}
    pending = deque(paths)
    while pending:
        parent = pending.popleft()
        for child in children[parent]:
            if child not in paths:
                paths[child] = [*paths[parent], child]
                pending.append(child)
    return paths


def _inputs(view, request):
    if not request:
        return {}
    return {f["path"]: f["artifact"] for f in view.get(request)["inputs"] if "artifact" in f}


def _graph(review, plan, nodes, sources, discredit):
    view = review.view

    def affected(artifact):
        return artifact in sources or (
            discredit and discredit["id"] in review.discredited(artifact)
        )

    saved = {stage["id"]: stage["step"].get("inputs", {}) for stage in plan["stages"]}
    parents = {}
    direct = defaultdict(list)
    for name in sorted(saved.keys() | nodes.keys()):
        row = nodes.get(name, {})
        parents[name] = {row["origin"]} if row.get("origin") else set()
        submitted = _inputs(view, row.get("request"))
        # Only checked native receipts can add dynamically released tasks.
        refs = saved[name] if name in saved else row["input_sources"]
        for path, ref in sorted(refs.items()):
            if isinstance(ref, dict):
                parents[name].add(ref["step"])
                # A decision about the intermediate output itself starts
                # at its consumers, even if its producer has no affected input.
                artifact = submitted.get(path)
                if artifact and (
                    artifact in sources
                    or (discredit and view.get(artifact).get("original") == discredit["target"])
                ):
                    direct[name].append({"source": artifact, "path": path, "via": "request"})
            elif ref in sources or affected(view.get(ref).get("artifact", ref)):
                via = "plan" if name in saved else "request"
                direct[name].append({"source": ref, "path": path, "via": via})
        if row.get("cached") and discredit:
            # Cache equality is about content. The original producer may
            # have staged a different acquisition under the same path.
            for path, artifact in sorted(_inputs(view, row["producer"]).items()):
                actual = submitted.get(path)
                if actual and affected(actual):
                    continue
                if affected(artifact):
                    direct[name].append({"source": artifact, "path": path, "via": "producer"})
    return parents, direct


def _explain(review, plan, run, blocked, sources, discredit):
    result = {
        "plan": plan["id"],
        "run": run,
        "plan_blocked": blocked,
        "basis": "saved_plan",
        "uncertainty": [],
        "stages": {},
    }
    notes = result["uncertainty"]
    nodes = {}
    if run:
        try:
            checked = dispatch.inspect_run(review.view, run)
        except _INVALID as exc:
            notes.append(f"Could not verify the run: {exc}")
        else:
            result["basis"] = "checked_run"
            nodes = checked["nodes"]
            if (
                checked.get("partial")
                or not checked.get("complete", True)
                or checked.get("status", "succeeded") != "succeeded"
            ):
                notes.append("Incomplete run. Further dependencies may be missing.")
    elif any(stage.get("expand") for stage in plan["stages"]):
        notes.append("Future expansion decisions are unknown.")
    try:
        parents, direct = _graph(review, plan, nodes, sources, discredit)
    except _INVALID as exc:
        notes.append(f"Could not establish dependencies: {exc}")
        return result
    if not direct and not blocked and plan["id"] not in sources and not notes:
        return None
    paths = _paths(parents, direct)
    for name in sorted(parents):
        row = nodes.get(name, {})
        if name in direct:
            effect = "direct"
        elif name in paths:
            effect = "downstream"
        elif notes:
            effect = "unknown"
        elif blocked is False:
            effect = "no_path"
        else:
            effect = "plan_only"
        result["stages"][name] = {
            "effect": effect,
            "path": paths.get(name),
            "inputs": direct.get(name, []),
            "dependencies": sorted(parents[name]),
            **{
                k: row[k]
                for k in ("request", "producer", "execution", "cached", "origin")
                if k in row
            },
        }
    return result


def blocked_recipe(review, plan, sources):
    """Explain a refused launch using only its initial recipe."""
    return _explain(review, plan, None, True, sources, None)


def explain(review, lost, *, roots=(), discredit=None, reach=False):
    """Summarize affected recipes and runs, including reuse from other recipes."""
    view = review.view
    sources = set(roots) | set(lost)
    plans = {k for k in lost if review.objects[k]["kind"] == experiments.KIND}
    candidates = set(plans)
    if reach:
        # A query about an artifact also reaches recipes that bind it
        # through a scoped interpretation. The converse is not true.
        sources.update(
            row["id"]
            for row in view.related_many("file_result", roots)
            if row.get("artifact") in roots
        )
        candidates.update(r["id"] for r in view.related_many(experiments.KIND, sources))
        candidates.update(
            k
            for k in sources
            if k in review.objects and review.objects[k]["kind"] == experiments.KIND
        )
    runs = defaultdict(set)
    if discredit:
        # A cache hit can lose its producer even when none of the new plan's
        # declared inputs lose support. Follow recorded links, never digests.
        for key in view.walk(discredit["target"], forward=True)["records"]:
            row = view.records.get(key)
            if row and row["kind"] == "manager_run":
                submission = view.records.get(row.get("submission"))
                if submission and submission["kind"] == "submission":
                    for plan in experiments.plan_ids(view, submission):
                        if plan in review.live or plan in plans:
                            runs[plan].add(key)
    for plan in sorted(candidates):
        submissions = view.related("submission", plan)
        runs[plan].update(
            r["id"] for r in view.related_many("manager_run", [s["id"] for s in submissions])
        )
    effects = []
    for key in sorted(runs):
        plan = view.get(key)
        blocked = None if reach else key in plans
        try:
            experiments.inspect_plan(view, plan)
        except _INVALID as exc:
            effects.append(
                {
                    "plan": key,
                    "run": None,
                    "plan_blocked": blocked,
                    "basis": "unknown",
                    "uncertainty": [f"Could not verify the recipe: {exc}"],
                    "stages": {},
                }
            )
            continue
        for run in sorted(runs[key]) or [None]:
            entry = _explain(review, plan, run, blocked, sources, discredit)
            if entry:
                effects.append(entry)
    return effects

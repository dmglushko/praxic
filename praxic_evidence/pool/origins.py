"""Resolve actual producers across pool, local and ordered workflows."""

from .. import dispatch, workflow
from ..graph import View
from ..inspection import EvidenceView
from ..policy import Policy
from ..records import nonempty, require, typed
from ..store import Error, canonical, parse


def producer_submission(source, study, request):
    submission = typed(source, request["pool"], "submission")
    require(
        submission["engine"] == "native"
        and submission["id"] in request["parents"]
        and submission["study"] == study == request["study"],
        "Inconsistent pool producer submission",
        "corrupt",
    )
    return submission


class Reports:
    """Share verified receipts only within one comparison, including the selected runs."""

    def __init__(self, store, reports):
        self.store = store
        self.candidates = {}
        self.inspected = {r["id"]: r for r in reports if r["engine"] == "native"}

    @property
    def view(self):
        if not isinstance(self.store, View):
            self.store = View(self.store)
        return self.store

    def origins(self, report, submission):
        if report["submission"] == submission:
            yield report
            return
        # A submission can have snapshots before and after an explicit retry.
        if submission not in self.candidates:
            self.candidates[submission] = [
                row["id"]
                for row in self.view.related("manager_run", submission)
                if row.get("submission") == submission and row.get("engine") == "native"
            ]
        for key in self.candidates[submission]:
            if key not in self.inspected:
                # Probe sibling snapshots against the same record inventory,
                # keeping their failures out of the selected evidence path.
                view = self.view
                candidate = view.context() if isinstance(view, EvidenceView) else view
                try:
                    self.inspected[key] = dispatch.inspect_run(candidate, key)
                except Error as exc:
                    if exc.code not in ("corrupt", "not_found"):
                        raise
                    self.inspected[key] = None
                else:
                    if candidate is not view:
                        view.checked.update(candidate.checked)
            if self.inspected[key] is not None:
                yield self.inspected[key]


def _ordered_origin(view, study, job, request):
    """A named hit can come from an ordered workflow with no manager submission."""
    require(
        job["cached"]
        and nonempty(request.get("cache_name"))
        and nonempty(request.get("workflow"))
        and request["workflow"] in request["parents"]
        and canonical(request.get("observed", {})) == canonical(job["facts"]),
        "Inconsistent ordered producer",
        "corrupt",
    )
    run = typed(view, request["workflow"], "workflow_run")
    binding = typed(view, job["binding"], "cache_binding")
    receipt = workflow._receipt(view, request)
    result = receipt["step_result"]
    # Native inspection already verified the captured bytes and original worker.
    # Require the workflow's own completed step to cite that same binding.
    require(
        result
        and result["study"] == run["study"] == request["study"] == study
        and result["hit"] is None
        and result["binding"] == binding["id"]
        and result["execution"] == job["execution"] == (receipt["execution"] or {}).get("id")
        and workflow._mapping(result) == binding["artifacts"]
        and result["parents"]
        == sorted({request["id"], job["execution"], binding["id"], *binding["artifacts"].values()}),
        "Missing or inconsistent ordered producer receipt",
        "corrupt",
    )
    return result


def producer(store, study, report, node, job, request, pools):
    """A shared producer can have a different task ID, even in the same submission."""
    if "pool" not in request:
        return request, _ordered_origin(pools.view, study, job, request), None
    submission = producer_submission(store, study, request)
    require(
        (job["cached"] or request["node"] == node)
        and canonical(request["observed"]) == canonical(job["facts"]),
        "Inconsistent pool producer",
        "corrupt",
    )
    # A binding proves the identity and bytes. Check the original allocation and
    # process against its own receipt, including tasks added by a decision.
    for origin in pools.origins(report, submission["id"]):
        source = origin["nodes"].get(request["node"])
        if (
            source
            and source["status"] == "succeeded"
            and source["producer"] == source["request"] == request["id"]
            and source["execution"] == job["execution"]
            and source["worker"] == job["worker"]
        ):
            break
    else:
        raise Error("corrupt", "Missing successful pool producer receipt")
    plan = parse(store.blob(submission["plan"]))
    placement = {"allocation_limit": plan["allocation_limit"]}
    if cpus := Policy(**plan["policy"]).cpus():
        placement["cpus"] = sorted(cpus)
    return request, submission, placement

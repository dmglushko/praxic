"""Saved experiment runs and post-hoc evaluation, fully separate from the experiment itself.

    report = run_experiment(experiment, cache=cache)
    report.save("results/sweep")                     # report.json + report.csv + report_long.csv

    saved = load_run("results/sweep")                # later, in another script
    def analysis(run, b):                            # b: one successful saved branch
        ref = saved.match(b, solver="direct")        # same choices except solver
        return {"err": run.run_stage(diff_stage, inputs={"a": b["solution"], "b": ref["solution"]})}
    ana = evaluate(saved, analysis, cache=cache)     # an ordinary ExperimentReport
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from ._evidence import SOURCE_BRANCH, check_branch, check_saved_report, coverage_flags, load_json, workflow_issue
from .bundle import list_bundled_names
from .cache import Cache
from .driver import RunContext, run_experiment
from .records import decode
from .report import BranchResult, ExperimentReport, StageTrace

__all__ = ["SOURCE_BRANCH", "SavedRun", "evaluate", "load_run"]


def _label(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


@dataclass
class SavedRun:
    """A run reloaded from `ExperimentReport.save(...)`."""

    path: Path
    report: ExperimentReport
    source_revision: str | None = None
    _loaded_state: bytes | None = dataclasses.field(default=None, init=False, repr=False, compare=False)

    def _state(self) -> bytes:
        """Bind the on-disk revision to the decoded report, one branch at a time."""
        digest = sha256()

        def add(value: Any) -> None:
            digest.update(json.dumps(value, separators=(",", ":"), allow_nan=False).encode())
            digest.update(b"\n")

        add([str(self.path), self.source_revision, self.report._metadata()])
        for row in self.report._encoded_branches():
            add(row)
        return digest.digest()

    def _checked_revision(self) -> str | None:
        if self._loaded_state is None:
            return None  # A manually assembled SavedRun has no verified source.
        if self._state() != self._loaded_state:
            raise ValueError(
                "Saved run changed in memory. Reload the report and use select= in evaluate() to filter branches."
            )
        return self.source_revision

    @property
    def branches(self) -> list[BranchResult]:
        return self.report.branches

    @property
    def successful(self) -> list[BranchResult]:
        return [b for b in self.report.branches if b.ok]

    def __iter__(self) -> Iterator[BranchResult]:
        return iter(self.report.branches)

    def __len__(self) -> int:
        return len(self.report.branches)

    def _known_keys(self) -> set[str]:
        return {k for b in self.report.branches for k in b.choice_labels}

    def _check_keys(self, keys: Any) -> None:
        unknown = sorted(set(keys) - self._known_keys())
        if unknown:
            raise KeyError(f"Unknown choice name(s) {unknown}; saved choices: {sorted(self._known_keys())}")

    def select(self, **labels: Any) -> list[BranchResult]:
        """All branches (failed ones included) whose choice labels equal the given values."""
        self._check_keys(labels)
        want = {k: _label(v) for k, v in labels.items()}
        return [b for b in self.report.branches if all(b.choice_labels.get(k) == v for k, v in want.items())]

    def one(self, **labels: Any) -> BranchResult:
        """The single successful branch with these choice labels; raises on 0, >1 or a failed match."""
        return self._exactly_one(self.select(**labels), {k: _label(v) for k, v in labels.items()})

    def match(self, branch: BranchResult, **overrides: Any) -> BranchResult:
        """The branch with `branch`'s choices, except the overridden ones.

        `saved.match(b, solver="direct")` finds the run that differs from `b` only in `solver`.
        The candidate must have exactly the resulting set of choices: pass `key=None` to ignore
        a choice on both sides (e.g. one that only exists on some branches). Raises when nothing,
        several branches, or a failed branch matches.
        """
        self._check_keys(overrides)
        ignored = {k for k, v in overrides.items() if v is None}
        target = {k: v for k, v in branch.choice_labels.items() if k not in ignored}
        for k, v in overrides.items():
            if v is not None:
                target[k] = _label(v)
        candidates = [
            b
            for b in self.report.branches
            if {k: v for k, v in b.choice_labels.items() if k not in ignored} == target
        ]
        return self._exactly_one(candidates, target)

    @staticmethod
    def _exactly_one(candidates: list[BranchResult], target: dict[str, str]) -> BranchResult:
        if not candidates:
            raise LookupError(f"No saved branch has choices {target}")
        if len(candidates) > 1:
            listed = "; ".join(f"#{b.index} {b.choice_labels}" for b in candidates)
            raise LookupError(
                f"{len(candidates)} saved branches match {target}: {listed}. "
                "Fix more choices, or pass key=None to drop one"
            )
        found = candidates[0]
        if not found.ok:
            raise LookupError(f"Saved branch #{found.index} matching {target} failed: {found.error}")
        return found

    def to_dataframe(self, *, layout: Literal["wide", "long"] = "wide") -> Any:
        return self.report.to_dataframe(layout=layout)

    def save_csv(self, path: str | os.PathLike[str], *, layout: Literal["wide", "long"] = "wide") -> None:
        self.report.save_csv(path, layout=layout)


def _stage_from_dict(
    d: dict[str, Any],
    objects_dir: Path | None,
    bundle_objects_dir: Path | None,
    bundled_names: set[str],
) -> StageTrace:
    if "stage" not in d:
        raise ValueError("Missing stage name")
    kw = dict(objects_dir=objects_dir, bundle_objects_dir=bundle_objects_dir, bundled_names=bundled_names)
    outputs = decode(d.get("outputs") or {}, **kw)
    return StageTrace(
        stage=d["stage"],
        cached=d.get("cached", d["status"] == "HIT"),
        reused=d.get("reused", d["status"] == "REUSED"),
        dry_run=d["dry_run"],
        request_key=d.get("request_key"),
        request_identity=dict(d.get("request_identity") or {}),
        cache_mode=d.get("cache_mode"),
        content_ids=dict(d.get("content_ids") or {}),
        settings=dict(decode(d.get("settings") or {}, **kw)),
        time_s=d.get("time_s"),
        wall_time_s=float(d.get("wall_time_s") or 0.0),
        max_rss_kb=d.get("max_rss_kb"),
        warnings=list(d.get("warnings") or []),
        info=dict(decode(d.get("info") or {}, **kw)),
        execution=dict(decode(d.get("execution") or {}, **kw)),
        outputs=outputs if isinstance(outputs, dict) else {},
        group=d.get("group") if isinstance(d.get("group"), str) else None,
    )


def load_run(directory: str | os.PathLike[str], *, cache: Cache | None = None) -> SavedRun:
    """Reload a run saved with `ExperimentReport.save(directory)`.

    Output artifacts resolve first in `<directory>/objects/` when bundled, else in the caller's
    cache (pass `cache=` for a non-default directory). Recorded cache paths are provenance.
    Records come back through `register_record` types (import the module that
    registers them before loading), else as `UnresolvedRecord`.
    """
    path = Path(directory)
    report_json = path / "report.json" if path.is_dir() else path
    raw = report_json.read_bytes()
    revision = sha256(raw).hexdigest()
    payload = load_json(raw)
    del raw
    check_saved_report(payload, report_json)
    if "workflow_evidence" in payload and payload["workflow_evidence"] is None:
        raise ValueError("Invalid workflow evidence")
    coverage_flags(payload)

    cache_root = cache.root if cache is not None else Cache._resolve_root(None)
    objects_dir = cache_root / "objects"
    if objects_dir.is_symlink():
        raise ValueError("Refusing a symlinked cache objects directory")
    bundle_objects_dir = report_json.parent / "objects"
    bundled_names = list_bundled_names(bundle_objects_dir)
    decode_kw = dict(objects_dir=objects_dir, bundle_objects_dir=bundle_objects_dir, bundled_names=bundled_names)

    branches: list[BranchResult] = []
    for bd in payload["branches"]:
        decisions = check_branch(bd, payload["branch_count"], payload.get("selection"))
        labels = bd["choices"]
        values = decode(bd["choice_values"], **decode_kw) if "choice_values" in bd else dict(labels)
        branches.append(
            BranchResult(
                index=bd["index"],
                choices=values if isinstance(values, dict) else dict(labels),
                choice_labels=labels,
                stages=[_stage_from_dict(sd, objects_dir, bundle_objects_dir, bundled_names) for sd in bd["stages"]],
                result=decode(bd["outputs"], **decode_kw),
                error=bd["error"],
                wall_time_s=float(bd.get("wall_time_s") or 0.0),
                dry_run_stopped=bd.get("dry_run_stopped"),
                decisions=decisions,
            )
        )
    limit = payload.get("branch_limit")
    report = ExperimentReport(
        branches=branches,
        total_wall_time_s=float(payload.get("total_wall_time_s") or 0.0),
        dry_run=payload["dry_run"],
        cache_root=cache_root,
        selection=payload.get("selection"),
        branch_limit=limit if limit is not None else payload.get("max_branches"),
        configuration=payload.get("configuration"),
        workflow_evidence=payload.get("workflow_evidence"),
        comparison=payload.get("comparison"),
        evaluation_sources=payload.get("evaluation_sources"),
    )
    report._from_saved = True
    saved = SavedRun(path=report_json.parent, report=report, source_revision=revision)
    saved._loaded_state = saved._state()
    return saved


def evaluate(
    saved: SavedRun | str | os.PathLike[str],
    fn: Callable[[RunContext, BranchResult], Any],
    **run_options: Any,
) -> ExperimentReport:
    """Run `fn(run, branch)` once per successful saved branch, as an ordinary experiment.

    `fn` may call cached stages and `compare(...)` like any pipeline. The returned report has the
    saved branch's index under `source_branch` (`source_branch.2`, etc. for further evaluations)
    and its choices as columns. A partial source remains partial in `evaluation_sources`.
    An evaluation choice whose name clashes with a saved choice is renamed `eval.<name>`
    (`eval.<name>~2`, ... if that is taken too). `run_options` go to `run_experiment`.
    Evaluation stages use `cache`, which defaults to the cache selected at load time.
    Saved outputs are read from where `load_run` resolved them. Pass a `SavedRun` loaded
    with `cache=` to relocate them.
    """
    if isinstance(saved, SavedRun):
        saved._checked_revision()
    else:
        saved = load_run(saved, cache=run_options.get("cache"))
    if saved.report.dry_run or any(
        b.dry_run_stopped is not None or any(s.dry_run for s in b.stages) for b in saved.branches
    ):
        raise ValueError("Cannot evaluate a dry-run report: its outputs are placeholders")
    if saved.report.workflow_evidence is not None:
        if issue := workflow_issue({"workflow_evidence": saved.report.workflow_evidence}):
            raise ValueError(issue)
    sources = saved.successful
    if not sources:
        raise ValueError(f"Saved run at {saved.path} has no successful branches to evaluate")
    source_keys = {k for b in saved.branches for k in b.choice_labels}
    ancestry = deepcopy(saved.report.evaluation_sources or [])
    if SOURCE_BRANCH in source_keys and not ancestry:
        raise ValueError(f"Saved run already uses the reserved choice name {SOURCE_BRANCH!r}. "
                         "For a legacy evaluation, evaluate the original run again to record source coverage.")
    source_key = SOURCE_BRANCH
    suffix = 2
    while source_key in source_keys:
        source_key = f"{SOURCE_BRANCH}.{suffix}"
        suffix += 1
    if run_options.get("cache") is None and saved.report.cache_root is not None:
        context_type = run_options.get("context_type", RunContext)
        run_options["cache"] = context_type.cache_type(saved.report.cache_root)

    options = {str(b.index): b for b in sources}

    def pipeline(run: RunContext) -> Any:
        branch = run.compare(source_key, options)
        return fn(run, branch)

    report = run_experiment(pipeline, **run_options)
    revision = saved._checked_revision()  # A callback can also mutate the original report.

    # One name per evaluation choice across the whole report, never shadowing a saved choice.
    used = set(source_keys) | {source_key}
    rename: dict[str, str] = {}
    for eb in report.branches:
        for k in eb.choice_labels:
            if k == source_key or k in rename:
                continue
            name = k
            if k in used:
                name = f"eval.{k}"
                n = 2
                while name in used:
                    name = f"eval.{k}~{n}"
                    n += 1
            rename[k] = name
            used.add(name)

    merged: list[BranchResult] = []
    for eb in report.branches:
        label = eb.choice_labels.get(source_key, "")
        src = options.get(label)
        labels: dict[str, str] = {source_key: label}
        values: dict[str, Any] = {source_key: int(label) if label.isdigit() else label}
        if src is not None:
            labels.update(src.choice_labels)
            values.update({k: src.choices.get(k, v) for k, v in src.choice_labels.items()})
        for k, v in eb.choice_labels.items():
            if k == source_key:
                continue
            key = rename[k]
            labels[key] = v
            values[key] = eb.choices.get(k)
        decisions = None
        if src is not None and src.decisions is not None and eb.decisions is not None:
            decisions = [dict(d) for d in src.decisions] + [
                {**d, "name": d["name"] if d["name"] == source_key else rename[d["name"]]}
                for d in eb.decisions
            ]
        merged.append(dataclasses.replace(eb, choice_labels=labels, choices=values, decisions=decisions))
    included = {b.choice_labels[source_key] for b in merged}
    ancestry.append({
        "report_sha256": revision,
        "branch_count": len(saved.branches),
        "choice": source_key,
        "selection": deepcopy(saved.report.selection),
        "branch_limit": saved.report.branch_limit,
        "included": [b.index for b in sources if str(b.index) in included],
        "omitted": [b.index for b in sources if str(b.index) not in included],
        "failed": [b.index for b in saved.branches if not b.ok],
    })
    selection = {rename.get(k, k): v for k, v in report.selection.items()} if report.selection else None
    return dataclasses.replace(report, branches=merged, selection=selection, evaluation_sources=ancestry)

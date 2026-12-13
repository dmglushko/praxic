"""Replay evidence of `compare()`: drift of labels and plain-data values is caught on every
execution path (sequential, parallel, selected, adaptive, pool), opaque values keep working
unchecked, and each branch saves the ordered `decisions` it took through save, load and resave."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from stagekit import StageKit, setup_kit

from praxic import (
    Cache,
    Compare,
    RunContext,
    compare,
    evaluate,
    load_run,
    run_experiment,
)
from praxic._choices import labels_digest, options_digest, value_digest
from praxic.driver import (
    _ChoiceStep,
    _ExperimentState,
    _make_config,
    _NullLease,
    _run_branch,
)
from praxic.pool import _path_from_json, _path_json

DECISION_KEYS = ["name", "index", "label", "options", "labels_digest", "value_digest"]


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)


MESHES = {"coarse": ("coarse.msh", 1e-4), "fine": ("fine.msh", 1e-6)}


def _sweep(kit: StageKit):
    work = kit.stage("work")

    def pipe(run: RunContext) -> dict:
        mesh, tol = compare("mesh", MESHES)
        solver = compare("solver", ["cg", "gmres"])
        out = run.run_stage(work, settings={"tag": f"{mesh}-{solver}-{tol}"})
        return {"out": out, "tol": tol}

    return pipe


def _decisions(report) -> list[list[tuple]]:
    return [[(d["name"], d["index"], d["label"], d["options"]) for d in b.decisions] for b in report.branches]


EXPECTED = [
    [("mesh", 0, "coarse", 2), ("solver", 0, "cg", 2)],
    [("mesh", 0, "coarse", 2), ("solver", 1, "gmres", 2)],
    [("mesh", 1, "fine", 2), ("solver", 0, "cg", 2)],
    [("mesh", 1, "fine", 2), ("solver", 1, "gmres", 2)],
]


# ------------------------------------------------------------------ digests


def test_value_digests_are_typed_and_stable() -> None:
    assert value_digest(1) != value_digest(True) != value_digest(1.0)
    assert value_digest(1) != value_digest("1")
    assert value_digest(0.0) != value_digest(-0.0)
    assert value_digest((1, 2)) != value_digest([1, 2])
    assert value_digest({"a": 1, "b": [2.5, None]}) == value_digest({"b": [2.5, None], "a": 1})
    assert value_digest(b"x") != value_digest("x")
    assert value_digest(10**5000) is not None  # past the int-to-decimal limit
    assert len(value_digest(("mesh.msh", 1e-6))) == 64
    assert labels_digest(["a", "b"]) != labels_digest(["b", "a"])
    assert labels_digest(["ab"]) != labels_digest(["a", "b"])


def test_value_digest_is_pinned_across_processes() -> None:
    code = "from praxic._choices import value_digest; print(value_digest({'m': ('fine.msh', 1e-6, [1, None, True])}))"
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True,
                         env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"), "PYTHONHASHSEED": "123"})
    assert out.stdout.strip() == value_digest({"m": ("fine.msh", 1e-6, [1, None, True])})


class _Trap:
    """Stands in for a pending lazy output: any attribute access or conversion is an error."""

    def __getattribute__(self, attr: str):
        raise AssertionError(f"touched .{attr}")


class _Point:
    def __init__(self, x: int) -> None:
        self.x = x


def test_opaque_values_have_no_digest_and_are_never_touched() -> None:
    class MyInt(int):
        pass

    for value in (_Trap(), [1, _Trap()], {"a": _Trap()}, _Point(1), Path("a"), MyInt(3), {1: "a"}, {1, 2}):
        assert value_digest(value) is None
    deep: list = []
    node = deep
    for _ in range(100):
        node.append([])
        node = node[0]
    assert value_digest(deep) is None  # too deep: opaque, no recursion error
    cyclic: list = []
    cyclic.append(cyclic)
    assert value_digest(cyclic) is None
    assert value_digest(list(range(200_000))) is None  # too large to hash on every call
    a = options_digest([value_digest(1), None])
    assert a == options_digest([value_digest(1), None]) != options_digest([value_digest(2), None])


# ------------------------------------------------------------------ duplicate labels


@pytest.mark.parametrize("options", [[1, "1"], {1: "a", "1": "b"}, ["x", "y", "x"]])
def test_duplicate_stringified_labels_are_rejected(options, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"compare\('k'\) has options whose labels are ambiguous: '(1|x)'"):
        Compare(options, name="k")

    def pipe(run: RunContext):
        return run.compare("k", options)

    with pytest.raises(ValueError, match="ambiguous"):
        run_experiment(pipe, cache=Cache(tmp_path / "cache"))


# ------------------------------------------------------------------ decisions on every path


@pytest.mark.parametrize(
    "options", [{}, {"cores": 3}, {"select": {"mesh": ["coarse", "fine"]}}, {"lazy": True, "cores": 2}],
    ids=["sequential", "parallel", "selected", "lazy"],
)
def test_decisions_are_recorded_in_order(kit: StageKit, options: dict) -> None:
    report = run_experiment(_sweep(kit), cache=Cache(kit.root / "cache"), **options)
    assert all(b.ok for b in report.branches), [b.error for b in report.branches]
    assert _decisions(report) == EXPECTED
    for b in report.branches:
        mesh, solver = b.decisions
        assert list(mesh) == DECISION_KEYS
        assert mesh["labels_digest"] == labels_digest(["coarse", "fine"])
        assert mesh["value_digest"] == value_digest(MESHES[mesh["label"]])
        assert solver["labels_digest"] == labels_digest(["cg", "gmres"])
        assert solver["value_digest"] == value_digest(solver["label"])


def test_decisions_of_late_choices_match_a_sequential_run(kit: StageKit) -> None:
    first, second = kit.stage("first"), kit.stage("second")

    def pipe(run: RunContext) -> dict:
        k = compare("k", ["a", "b"])
        out = run.run_stage(first, settings={"tag": k})
        late = compare("late", {"p": 1, "q": 2}) if out.path.read_text() == "b" else "-"
        return {"leaf": run.run_stage(second, inputs={"inp": out}, settings={"tag": f"{k}{late}"})}

    reports = [run_experiment(pipe, cache=Cache(kit.root / f"cache{i}"), **opts)
               for i, opts in enumerate([{}, {"cores": 3}, {"select": {"k": ["a", "b"]}}])]
    for report in reports:
        assert all(b.ok for b in report.branches), [b.error for b in report.branches]
        assert [b.decisions for b in report.branches] == [b.decisions for b in reports[0].branches]
    assert [[d["value_digest"] for d in b.decisions] for b in reports[0].branches] == [
        [value_digest("a")], [value_digest("b"), value_digest(1)], [value_digest("b"), value_digest(2)]]


# ------------------------------------------------------------------ concealed drift


def _drifting(kit: StageKit, what: str):
    """Options whose labels stay but something behind them changes after the first branch."""
    work = kit.stage("work")
    calls = {"n": 0}

    def pipe(run: RunContext) -> dict:
        calls["n"] += 1
        later = calls["n"] > 1
        if what == "selected value":
            opts = {"coarse": ("coarse.msh", 1e-4), "fine": ("fine.msh", 1e-7 if later else 1e-6)}
        elif what == "other value":
            opts = {"a": [1, 2], "b": [3], "c": {"n": 5 if later else 4}}
        elif what == "other label":
            opts = ["a", "b", "d" if later else "c"]
        else:  # opaque value: not checked
            opts = {"a": _Point(1), "b": _Point(2 if later else 1)}
        choice = compare("case", opts)
        return {"out": run.run_stage(work, settings={"tag": str(choice)[:20]})}

    return pipe


@pytest.mark.parametrize("what, message", [
    ("selected value", r"value behind its selected label 'fine' changed"),
    ("other value", r"value behind one of its other labels changed \(labels \['a', 'b', 'c'\]\)"),
    ("other label", r"ordered option labels changed \(now \['a', 'b', 'd'\]\)"),
])
def test_sequential_replay_catches_concealed_drift(kit: StageKit, what: str, message: str) -> None:
    with pytest.raises(RuntimeError, match=r"Non-deterministic compare\(\) replay at step 0: compare\('case'\) "
                                           r"has the same name and option count but (the |its )" + message):
        run_experiment(_drifting(kit, what), cache=Cache(kit.root / "cache"))


def test_drift_messages_hold_no_raw_values(kit: StageKit) -> None:
    with pytest.raises(RuntimeError) as err:
        run_experiment(_drifting(kit, "other value"), cache=Cache(kit.root / "cache"))
    assert "'n'" not in str(err.value) and "5" not in str(err.value).split("labels")[0]


def test_opaque_values_still_run_and_are_marked_unchecked(kit: StageKit) -> None:
    report = run_experiment(_drifting(kit, "opaque"), cache=Cache(kit.root / "cache"))
    assert [b.ok for b in report.branches] == [True, True]
    assert [d["value_digest"] for b in report.branches for d in b.decisions] == [None, None]
    assert [d["labels_digest"] for b in report.branches for d in b.decisions] == [labels_digest(["a", "b"])] * 2


@pytest.mark.parametrize("options", [{"cores": 2}, {"select": {"case": ["a", "b"]}}], ids=["parallel", "selected"])
def test_planned_runs_catch_values_that_differ_from_discovery(kit: StageKit, options: dict) -> None:
    work = kit.stage("work")

    def pipe(run: RunContext) -> dict:
        # Same labels, but the values seen by the dry-run discovery differ from the real run.
        choice = compare("case", {"a": 1, "b": 2 if run.dry_run else 3})
        return {"out": run.run_stage(work, settings={"tag": str(choice)})}

    with pytest.raises(RuntimeError, match=r"compare\('case'\) has the same name and option count but the value "
                                           r"behind (its selected label 'b'|one of its other labels) changed.*parallel run"
                       if "cores" in options else r"compare\('case'\).*changed"):
        run_experiment(pipe, cache=Cache(kit.root / "cache"), **options)


def test_values_derived_from_placeholders_after_a_stage_are_not_flagged(kit: StageKit) -> None:
    """Discovery sees placeholder outputs; values computed from them after a stage call are not
    recorded as evidence, so a planned run keeps working (their labels are still checked)."""
    work = kit.stage("work")

    def pipe(run: RunContext) -> dict:
        mesh = run.run_stage(work, settings={"tag": "mesh"})
        solver = compare("solver", {"direct": {"mesh": str(mesh.path), "id": mesh.content_id}, "iter": None})
        return {"out": run.run_stage(work, inputs={"inp": mesh}, settings={"tag": "s" + str(solver is None)})}

    sequential = run_experiment(pipe, cache=Cache(kit.root / "cache"))
    parallel = run_experiment(pipe, cache=Cache(kit.root / "cache"), cores=2)
    assert all(b.ok for b in parallel.branches), [b.error for b in parallel.branches]
    assert [b.decisions for b in parallel.branches] == [b.decisions for b in sequential.branches]
    assert parallel.branches[0].decisions[0]["value_digest"] is not None  # the real value's digest


def test_lazy_pending_options_are_not_forced(kit: StageKit) -> None:
    work = kit.stage("work")
    seen = []

    def pipe(run: RunContext) -> dict:
        mesh = run.run_stage(work, settings={"tag": "m", "sleep": 0.2})
        pick = compare("input", {"mesh": mesh, "none": None})
        seen.append(type(pick).__name__)
        return {"out": run.run_stage(work, inputs={"inp": mesh}, settings={"tag": "x" + str(pick is None)})}

    report = run_experiment(pipe, cache=Cache(kit.root / "cache"), lazy=True, cores=2)
    assert all(b.ok for b in report.branches), [b.error for b in report.branches]
    assert "PendingArtifact" in seen  # compare() did not wait for the pending output
    assert [b.decisions[0]["value_digest"] for b in report.branches] == [None, value_digest(None)]


# ------------------------------------------------------------------ pool path encoding


def _replay(pipe, path) -> None:
    config = _make_config(cache=Cache(Path.cwd() / "cache-replay"))
    _run_branch(pipe, takes_ctx=True, config=config, lease=_NullLease(), state=_ExperimentState(), index=0,
                path=path, todo_stack=[], planned=True, continue_on_error=False, parallel=True)


def test_pool_steps_carry_digests_and_old_encodings_stay_readable(kit: StageKit) -> None:
    step = _ChoiceStep("case", 1, "b", 2, labels_digest(["a", "b"]),
                       options_digest([value_digest(1), value_digest(2)]), value_digest(2))
    encoded = _path_json([step])
    assert encoded == [["case", 1, "b", 2, step.labels_digest, step.options_digest, step.value_digest]]
    decoded = _path_from_json(json.loads(json.dumps(encoded)))
    assert decoded == (step,)
    assert (decoded[0].labels_digest, decoded[0].options_digest, decoded[0].value_digest) == (
        step.labels_digest, step.options_digest, step.value_digest)

    old = _path_from_json([["case", 1, "b", 2]])  # a log written before digests existed
    assert old == (step,) and old[0].labels_digest is None and old[0].options_digest is None

    def drifted(run: RunContext):
        return run.compare("case", {"a": 1, "b": 99})

    _replay(drifted, old)  # nothing recorded, nothing checked
    with pytest.raises(RuntimeError, match="value behind its selected label 'b' changed"):
        _replay(drifted, decoded)


def test_pool_run_logs_digests_and_collects_decisions(kit: StageKit) -> None:
    from test_execution_pool import Pool

    pool = Pool(kit)
    try:
        assert pool.cli("--pool-plan", "r1", "--workers", "1").returncode == 0
        w = pool.worker("r1", 0)
        _, err = w.communicate(timeout=120)
        assert w.returncode == 0, err[-3000:]
        paths = [e["path"] for e in pool.events("r1") if e["ev"] == "branch_discovered"]
        assert paths and all(len(s) == 7 for p in paths for s in p)
        mesh_steps = [s for p in paths for s in p if s[0] == "mesh"]
        assert all(s[4] == labels_digest(["a", "b"]) and s[6] == value_digest(s[2]) for s in mesh_steps)
        # "solver" follows a stage call, so discovery recorded its labels but no value evidence.
        solver_steps = [s for p in paths for s in p if s[0] == "solver"]
        assert solver_steps and all(s[4] == labels_digest(["x", "y"]) and s[5] is None and s[6] is None
                                   for s in solver_steps)

        collect = pool.cli("--pool-collect", "r1", "--out", str(kit.root / "result"))
        assert collect.returncode == 0, collect.stderr
        saved = json.loads((kit.root / "result" / "report.json").read_text())
        assert [[(d["name"], d["label"]) for d in b["decisions"]] for b in saved["branches"]] == [
            [("mesh", "a"), ("solver", "x")], [("mesh", "a"), ("solver", "y")], [("mesh", "b"), ("solver", "x")],
            [("mesh", "b"), ("solver", "y"), ("late", "p")], [("mesh", "b"), ("solver", "y"), ("late", "q")]]
    finally:
        pool.close()


# ------------------------------------------------------------------ saved runs


def test_decisions_survive_save_load_and_resave(kit: StageKit) -> None:
    report = run_experiment(_sweep(kit), cache=Cache(kit.root / "cache"))
    report.save(kit.root / "run1")
    raw = json.loads((kit.root / "run1" / "report.json").read_text())
    assert raw["format_version"] == 2
    wire = raw["branches"][2]["decisions"]
    assert wire == [
        {"name": "mesh", "index": 1, "label": "fine", "options": 2,
         "labels_digest": labels_digest(["coarse", "fine"]), "value_digest": value_digest(("fine.msh", 1e-6))},
        {"name": "solver", "index": 0, "label": "cg", "options": 2,
         "labels_digest": labels_digest(["cg", "gmres"]), "value_digest": value_digest("cg")},
    ]
    saved = load_run(kit.root / "run1")
    assert [b.decisions for b in saved.branches] == [b.decisions for b in report.branches]
    saved.report.save(kit.root / "run2")
    again = json.loads((kit.root / "run2" / "report.json").read_text())
    assert [b["decisions"] for b in again["branches"]] == [b["decisions"] for b in raw["branches"]]


def test_older_reports_load_without_invented_evidence(kit: StageKit) -> None:
    report = run_experiment(_sweep(kit), cache=Cache(kit.root / "cache"))
    report.save(kit.root / "run")
    path = kit.root / "run" / "report.json"
    payload = json.loads(path.read_text())
    for b in payload["branches"]:
        del b["decisions"]  # as written before decisions were recorded
    path.write_text(json.dumps(payload))
    saved = load_run(kit.root / "run")
    assert [b.decisions for b in saved.branches] == [None] * 4
    assert [b.choice_labels for b in saved.branches] == [b.choice_labels for b in report.branches]
    saved.report.save(kit.root / "resaved")
    resaved = json.loads((kit.root / "resaved" / "report.json").read_text())
    assert all("decisions" not in b for b in resaved["branches"])


@pytest.mark.parametrize("corrupt, why", [
    (lambda d: d[0].update(label="coarse"), "do not match the branch's choices"),
    (lambda d: d[0].update(value_digest="x"), "value_digest must be 64"),
    (lambda d: d[0].update(index=2), "0 <= index < options"),
    (lambda d: d[0].pop("labels_digest"), "exactly the keys"),
    (lambda d: d.pop(), "do not match the branch's choices"),
])
def test_malformed_decisions_are_refused(kit: StageKit, corrupt, why: str) -> None:
    run_experiment(_sweep(kit), cache=Cache(kit.root / "cache")).save(kit.root / "run")
    path = kit.root / "run" / "report.json"
    payload = json.loads(path.read_text())
    corrupt(payload["branches"][2]["decisions"])
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match=f"branch 2: malformed decisions .*{why}"):
        load_run(kit.root / "run")


def test_evaluation_keeps_source_and_evaluation_decisions(kit: StageKit) -> None:
    run_experiment(_sweep(kit), cache=Cache(kit.root / "cache")).save(kit.root / "run")

    def analysis(run: RunContext, branch) -> dict:
        scale = compare("mesh", [1, 2])  # clashes with the saved choice: renamed eval.mesh
        return {"scaled": branch["tol"] * scale}

    evaluated = evaluate(load_run(kit.root / "run"), analysis, cache=Cache(kit.root / "cache"))
    first = evaluated.branches[0]
    assert [(d["name"], d["label"]) for d in first.decisions] == [
        ("mesh", "coarse"), ("solver", "cg"), ("source_branch", "0"), ("eval.mesh", "1")]
    assert first.decisions[2]["value_digest"] is None  # a saved branch is opaque
    evaluated.save(kit.root / "evaluated")
    assert [b.decisions for b in load_run(kit.root / "evaluated").branches] == [b.decisions for b in evaluated.branches]

    path = kit.root / "run" / "report.json"
    payload = json.loads(path.read_bytes())
    for row in payload["branches"]:
        del row["decisions"]
    path.write_text(json.dumps(payload))
    stripped = load_run(kit.root / "run")
    assert all(b.decisions is None for b in evaluate(stripped, analysis, cache=Cache(kit.root / "cache")).branches)

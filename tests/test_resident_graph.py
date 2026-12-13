"""Connected in-process stages, including an optional real CUDA round trip."""

import json
import runpy
from pathlib import Path

import pytest

from praxic.resident import (
    ResidentBudgetError,
    ResidentError,
    ResidentSession,
    StaleHandleError,
    WrongDeviceError,
)
from praxic.resident_graph import ResidentGraph


class Opaque:
    def __init__(self, device="cpu", nbytes=4):
        self.device = device
        self.nbytes = nbytes

    def refuse(self, *args, **kwargs):
        pytest.fail("payload inspected or converted")

    __repr__ = __hash__ = __eq__ = __reduce__ = __copy__ = __deepcopy__ = refuse
    __iter__ = __bytes__ = __array__ = refuse


def test_branch_join_and_last_use(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with ResidentSession({"cpu": 12}) as session:
        graph = ResidentGraph(session)
        calls = []

        def produce(*args):
            calls.append(args)
            return Opaque()

        graph.stage("join", produce, "left", "right", device="cpu", nbytes=4)
        graph.stage("root", produce, device="cpu", nbytes=4)
        graph.stage("left", produce, "root", "root", device="cpu", nbytes=4)
        graph.stage("right", produce, "root", device="cpu", nbytes=4)
        plan = graph.plan("join", "left")
        assert not calls and plan["peak_bytes"] == {"cpu": 12}
        assert [s["release"] for s in plan["stages"]] == [[], [], ["root"], ["right"]]
        with graph.run("join", "left") as run:
            assert calls[1][0] is calls[1][1] is calls[2][0]
            assert session.get(run.outputs["left"]) is calls[3][0]
            assert session.usage() == 8
            assert session.peak() == 12
            assert all(s["session_used_after"] == s["live_after"] for s in run.report["stages"])
        run.close()
        assert session.usage() == 0
        json.dumps(run.report)
        json.dumps(plan)
    assert not list(tmp_path.iterdir())


def test_explicit_transfers_and_reuse():
    with ResidentSession({"cpu": 6, "cuda:0": 8}, device_of=lambda x: x.device) as session:
        raw = Opaque()
        source = session.put(raw)
        graph = ResidentGraph(session)
        graph.input("raw", source)
        seen = []

        def upload(x):
            assert x is raw
            seen.append(Opaque("cuda:0"))
            return seen[-1]

        def transform(x):
            assert x is seen[-1]
            return Opaque("cuda:0")

        graph.transfer("gpu", upload, "raw", device="cuda:0", nbytes=4, key="upload")
        graph.stage("result", transform, "gpu", device="cuda:0", nbytes=4, key="transform")
        graph.transfer("host", lambda x: Opaque("cpu", 2), "result", device="cpu", nbytes=2)
        for hit in (False, True):
            with graph.run("host") as run:
                assert run.report["peak_bytes"] == {"cpu": 6, "cuda:0": 8}
                assert [s["cache_hit"] for s in run.report["stages"]] == [hit, hit, False]
                assert run.report["stages"][-1]["transfer"] == {
                    "source": "result",
                    "source_device": "cuda:0",
                    "source_bytes": 4,
                    "target_device": "cpu",
                    "target_bytes": 2,
                }
                assert session.get(run.outputs["host"], device="cpu").nbytes == 2
        assert len(seen) == 1
        assert session.get(source) is raw
        session.invalidate()
        assert session.usage("cuda:0") == 0


def test_pinned_transfer_target_refused_before_any_stage():
    with ResidentSession({"cpu": 4, "cuda:0": 7}) as session:
        with session.call(Opaque, "cuda:0", device="cuda:0", key="reserved", pin=True):
            pass
        graph = ResidentGraph(session)
        graph.stage("start", pytest.fail, device="cpu", nbytes=4)
        graph.transfer("upload", pytest.fail, "start", device="cuda:0", nbytes=4)
        before = session.summary()
        for action in (graph.plan, graph.run):
            with pytest.raises(ResidentBudgetError, match="8 live bytes on cuda:0"):
                action("upload")
            assert session.summary() == before


def test_plan_counts_held_roots_once_and_leaves_eviction_to_execution():
    with ResidentSession({"cpu": 10}) as session:
        graph = ResidentGraph(session)
        with session.put(Opaque()) as raw:
            graph.input("a", session.put(session.get(raw)))
            graph.input("b", session.put(session.get(raw)))
        other = session.put(Opaque(nbytes=2))
        with session.call(Opaque, key="released"):
            pass
        graph.stage("out", lambda a, b: Opaque(), "a", "b", device="cpu", nbytes=4)
        plan = graph.plan("out")
        assert plan["peak_bytes"] == {"cpu": 10}
        assert session.evictions == 0 and session.usage() == 10
        with graph.run("out") as run:
            step, = run.report["stages"]
            assert step["live_after"] == step["session_used_after"] == {"cpu": 10}
            assert session.evictions == 1
        assert other.alive and session.usage() == 6


def test_output_selection_keeps_disconnected_stages_and_releases_their_results():
    calls = []

    def observe():
        calls.append("observed")
        return Opaque()

    with ResidentSession({"cpu": 8}) as session:
        graph = ResidentGraph(session)
        graph.stage("wanted", Opaque, device="cpu", nbytes=4)
        graph.stage("observe", observe, device="cpu", nbytes=4)
        with graph.run("wanted") as run:
            assert calls == ["observed"] and list(run.outputs) == ["wanted"]
            assert session.usage() == 4 and session.peak() == 8
        assert session.usage() == 0


@pytest.mark.parametrize(
    "problem, error",
    [
        ("missing", ValueError),
        ("cycle", ValueError),
        ("placement", WrongDeviceError),
        ("unknown", WrongDeviceError),
        ("same", WrongDeviceError),
        ("budget", ResidentBudgetError),
    ],
)
def test_preflight_before_any_work(problem, error):
    with ResidentSession({"cpu": 7, "cuda:0": 10}) as session:
        graph = ResidentGraph(session)
        graph.stage("start", pytest.fail, device="cpu", nbytes=4)
        source = {"missing": "absent", "cycle": "end"}.get(problem, "start")
        device = {"placement": "cuda:0", "unknown": "gpu"}.get(problem, "cpu")
        add = graph.transfer if problem == "same" else graph.stage
        add("end", pytest.fail, source, device=device, nbytes=4)
        with pytest.raises(error):
            graph.run("end")
        assert session.summary()["uncached"] == 0


def test_input_validation_and_borrowed_alias():
    with ResidentSession({"cpu": 7}) as session, ResidentSession() as other:
        graph = ResidentGraph(session)
        raw = session.put(Opaque())
        alias = session.put(session.get(raw))
        assert alias.nbytes == 0
        with pytest.raises(StaleHandleError):
            graph.input("raw", other.put(Opaque()))
        graph.input("raw", alias)
        with pytest.raises(ValueError, match="duplicate"):
            graph.stage("raw", Opaque, device="cpu", nbytes=1)
        for size in (True, -1, 0.5, None):
            with pytest.raises(ValueError, match="nbytes"):
                graph.stage("out", Opaque, device="cpu", nbytes=size)
        graph.stage("out", pytest.fail, "raw", device="cpu", nbytes=4)
        for names in ((), ("raw",), ("out", "out")):
            with pytest.raises(ValueError):
                graph.plan(*names)
        with pytest.raises(ResidentBudgetError):
            graph.plan("out")
        session.release(alias)
        with pytest.raises(StaleHandleError):
            graph.run("out")


@pytest.mark.parametrize(
    "problem, error",
    [
        ("raise", KeyboardInterrupt),
        ("device", WrongDeviceError),
        ("size", ResidentError),
    ],
)
def test_failure_releases_outputs_and_intermediates(problem, error):
    def fail(value):
        if problem == "raise":
            raise KeyboardInterrupt
        return Opaque("cuda:0") if problem == "device" else Opaque(nbytes=5)

    with ResidentSession(device_of=lambda x: x.device) as session:
        raw = session.put(Opaque())
        graph = ResidentGraph(session)
        graph.input("raw", raw)
        graph.stage("early", lambda x: Opaque(), "raw", device="cpu", nbytes=4)
        graph.stage("middle", lambda x: Opaque(), "early", device="cpu", nbytes=4)
        graph.stage("late", fail, "middle", device="cpu", nbytes=4)
        with pytest.raises(error):
            graph.run("early", "late")
        assert raw.alive and session.usage() == 4
        assert session.summary()["values"] == 1


def test_cpu_example(capsys):
    runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "examples/resident_graph.py"), run_name="__main__"
    )
    assert "AC RMS = 2.236068" in capsys.readouterr().out


def test_cupy_round_trip():
    cp = pytest.importorskip("cupy")
    try:
        if not cp.cuda.runtime.getDeviceCount():
            pytest.skip("no CUDA device")
    except cp.cuda.runtime.CUDARuntimeError as exc:
        pytest.skip(f"CUDA unavailable: {exc}")
    import numpy as np

    device = f"cuda:{cp.cuda.Device().id}"

    def device_of(x):
        return f"cuda:{x.device.id}" if isinstance(x, cp.ndarray) else "cpu"

    x = np.arange(32, dtype=np.float64)
    size = x.nbytes
    with ResidentSession({"cpu": 2 * size, device: 2 * size}, device_of=device_of) as session:
        graph = ResidentGraph(session)
        graph.input("x", session.put(x))
        graph.transfer("gpu", cp.asarray, "x", device=device, nbytes=size)
        graph.stage("square", cp.square, "gpu", device=device, nbytes=size)
        graph.transfer("host", cp.asnumpy, "square", device="cpu", nbytes=size)
        with graph.run("host") as run:
            np.testing.assert_array_equal(session.get(run.outputs["host"]), x**2)
            assert session.peak(device) == 2 * size
            assert session.usage(device) == 0

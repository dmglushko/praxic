import json
import weakref
from array import array
from concurrent.futures import CancelledError

import pytest

from praxic import ResidentBudgetError, ResidentError, ResidentSession, ResidentStream, WrongDeviceError


class Opaque:
    def __init__(self, size, device="cuda:0"):
        self.nbytes = size
        self.device = device

    def forbidden(self, *args, **kwargs):
        pytest.fail("payload inspected or copied")

    __array__ = __iter__ = __hash__ = __eq__ = __reduce__ = __copy__ = __deepcopy__ = forbidden
    get = item = tolist = tobytes = forbidden


def stream(**changes):
    defaults = dict(
        device="cuda:0", items=11, block_items=4, item_bytes=2, accumulator_bytes=3,
        initialize=lambda: Opaque(3), generate=lambda a, b: Opaque(2 * (b - a)),
        update=lambda acc, block: None,
    )
    return ResidentStream(**(defaults | changes))


def test_opaque_lifetime_reuse_and_tail(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    previous = None
    windows = []

    def generate(start, stop):
        nonlocal previous
        assert previous is None or previous() is None
        windows.append((start, stop))
        block = Opaque((stop - start) * 2)
        previous = weakref.ref(block)
        return block

    def update(acc, block):
        assert block is previous()
        assert session.usage("cuda:0") == acc.nbytes + block.nbytes

    run = stream(generate=generate, update=update)
    with ResidentSession({"cpu": 1, "cuda:0": 11}, device_of=lambda x: x.device) as session:
        for _ in range(2):
            result, metrics = run(session)
            assert result.alive and result.device == "cuda:0"
            assert previous() is None and session.usage("cuda:0") == 3
            assert json.loads(json.dumps(metrics)) == dict(
                device="cuda:0", processed_bytes=22, blocks=3, peak_bytes=11
            )
            session.release(result)
            assert session.usage("cuda:0") == 0
        assert windows == [(0, 4), (4, 8), (8, 11)] * 2
        assert session.peak("cuda:0") == 11 and session.peak("cpu") == 0
    assert not list(tmp_path.iterdir())


def test_large_plan_is_passive_and_budget_checked_before_callbacks():
    def forbidden(*args):
        pytest.fail("callback ran")

    run = stream(items=2**60 + 1, initialize=forbidden, generate=forbidden, update=forbidden)
    with ResidentSession({"cuda:0": 11}, default_device="cuda:0") as session:
        assert json.loads(json.dumps(run.plan(session))) == dict(
            device="cuda:0", input_bytes=2**61 + 2, blocks=2**58 + 1, tail_bytes=2, peak_bytes=11
        )
        assert session.uncached == session.peak() == 0
    with ResidentSession({"cuda:0": 10}, default_device="cuda:0") as session:
        with pytest.raises(ResidentBudgetError):
            run(session)


@pytest.mark.parametrize("items", [0, 3, 4, 8, 10003])
def test_cpu_sum(items):
    def update(acc, block):
        acc[0] += sum(block)

    run = stream(
        device="cpu", items=items, item_bytes=8, accumulator_bytes=8,
        initialize=lambda: memoryview(array("q", [0])),
        generate=lambda a, b: memoryview(array("q", range(a, b))), update=update,
    )
    bound = 8 * (1 + min(items, 4))
    with ResidentSession({"cpu": bound}) as session:
        assert run.plan(session)["tail_bytes"] == items % 4 * 8
        result, metrics = run(session)
        with result:
            assert session.get(result)[0] == items * (items - 1) // 2
            assert metrics["peak_bytes"] == session.peak() == bound
            assert metrics["blocks"] == (items + 3) // 4
        assert session.usage() == 0


@pytest.mark.parametrize("field,value", [
    ("device", None), ("items", -1), ("items", True), ("item_bytes", 0),
    ("block_items", 0), ("block_items", 1.5), ("accumulator_bytes", -1),
])
def test_invalid_plan(field, value):
    with pytest.raises(ValueError):
        stream(**{field: value})


@pytest.mark.parametrize("size", [5, 7])
def test_wrong_tail_size(size):
    run = stream(generate=lambda a, b: Opaque(8 if a < 8 else size))
    with ResidentSession() as session:
        with pytest.raises(ResidentError):
            run(session)
        assert session.usage("cuda:0") == 0


@pytest.mark.parametrize("stage", ["initialize", "generate", "update"])
def test_callback_failure(stage):
    def fail(*args):
        raise RuntimeError("callback failed")

    with ResidentSession() as session:
        with pytest.raises(RuntimeError, match="callback failed"):
            stream(**{stage: fail})(session)
        assert session.usage("cuda:0") == 0


@pytest.mark.parametrize("stage", ["initialize", "generate"])
def test_alias_rejected_before_it_can_invalidate_an_existing_entry(stage):
    with ResidentSession(default_device="cuda:0") as session:
        with session.call(Opaque, 8, key="other", pin=True) as other:
            value = session.get(other)
            with pytest.raises(ResidentError, match="fresh"):
                stream(**{stage: lambda *args: value})(session)
            assert session.get(other) is value and session.usage() == 8
        assert session.usage() == 8 and session.invalidate("other") == 1


def test_cancellation_between_blocks_preserves_other_handles():
    with ResidentSession() as session:
        with session.put(Opaque(9), device="cuda:0") as other:
            polls = iter([False, False, True])
            with pytest.raises(CancelledError):
                stream()(session, cancelled=lambda: next(polls))
            assert session.uncached == 3
            assert other.alive and session.usage("cuda:0") == 9


def test_wrong_device_and_accumulator_resize():
    with ResidentSession(device_of=lambda x: x.device) as session:
        with pytest.raises(WrongDeviceError):
            stream(generate=lambda a, b: Opaque(8, "cpu"))(session)
        with pytest.raises(ResidentError):
            stream(update=lambda acc, block: setattr(acc, "nbytes", 4))(session)
        assert session.usage("cuda:0") == 0


def test_cupy_sum(monkeypatch):
    cp = pytest.importorskip("cupy")
    try:
        if not cp.cuda.runtime.getDeviceCount():
            pytest.skip("no CUDA device")
    except cp.cuda.runtime.CUDARuntimeError as exc:
        pytest.skip(str(exc))

    def refuse(*args, **kwargs):
        pytest.fail("intermediate copied to host")

    class DeviceOnly(cp.ndarray):
        get = item = tolist = __array__ = __iter__ = __int__ = refuse

    def update(acc, block):
        assert isinstance(block, DeviceOnly)
        assert acc.device == block.device == cp.cuda.Device(0)
        acc += block.sum()

    items = 100_003
    run = stream(
        items=items, block_items=1024, item_bytes=8, accumulator_bytes=8,
        initialize=lambda: cp.zeros((), dtype=cp.int64),
        generate=lambda a, b: cp.arange(a, b, dtype=cp.int64).view(DeviceOnly), update=update,
    )
    pool = cp.cuda.MemoryPool()
    with cp.cuda.Device(0), cp.cuda.using_allocator(pool.malloc), ResidentSession(
        {"cuda:0": 8200}, default_device="cuda:0", device_of=lambda x: f"cuda:{x.device.id}"
    ) as session:
        monkeypatch.setattr(cp, "asnumpy", refuse)
        with session.call(cp.zeros, 1, key="pinned", pin=True):
            pass
        with pytest.raises(ResidentBudgetError):
            run(session)
        assert session.uncached == 0
        session.invalidate("pinned")
        polls = iter([False, False, True])
        with pytest.raises(CancelledError):
            run(session, cancelled=lambda: next(polls))
        assert session.usage() == pool.used_bytes() == 0
        result, metrics = run(session)
        with result:
            assert session.usage() == 8 and metrics["blocks"] == 98
            assert session.get(result).item() == items * (items - 1) // 2
            assert metrics["peak_bytes"] == session.peak() == 8200
        assert session.usage() == pool.used_bytes() == 0


@pytest.mark.parametrize("pinned", [False, True])
def test_live_storage_refused_before_initialization(pinned):
    def forbidden(*args):
        pytest.fail("callback ran without room for the stream")

    with ResidentSession({"cuda:0": 11}, default_device="cuda:0") as session:
        other = session.call(Opaque, 1, key="other", pin=pinned)
        if pinned:
            session.release(other)
        run = stream(device=" CUDA:0 ", initialize=forbidden, generate=forbidden)
        before = session.summary()
        for action in (run.plan, run):
            with pytest.raises(ResidentBudgetError, match="12 live bytes on cuda:0"):
                action(session)
            assert session.summary() == before


def test_stream_plan_reclaims_cache_and_counts_aliases_once():
    with ResidentSession({"cpu": 9, "cuda:0": 13}) as session:
        with session.put(Opaque(9, "cpu")), session.put(Opaque(2), device="cuda:0") as original:
            alias = session.put(session.get(original), device="cuda:0")
            with session.call(Opaque, 11, device="cuda:0", key="released"):
                pass
            run = stream()
            assert run.plan(session)["peak_bytes"] == 13 and session.evictions == 0
            result, metrics = run(session)
            with result:
                assert session.evictions == 1 and metrics["peak_bytes"] == 11
                assert alias.alive and session.usage("cuda:0") == 5
            session.release(alias)


def test_stream_plan_collects_dropped_handles_and_refuses_closed_sessions():
    with ResidentSession({"cuda:0": 11}, default_device="cuda:0") as session:
        dropped = session.put(Opaque(1))
        del dropped
        assert stream().plan(session)["peak_bytes"] == 11
    with pytest.raises(ResidentError, match="closed"):
        stream().plan(session)


def test_logical_terabytes_with_opaque_blocks():
    width = 2**20
    count = 2**20 + 1
    run = stream(
        items=count, block_items=1024, item_bytes=width,
        generate=lambda a, b: Opaque((b - a) * width),
    )
    with ResidentSession({"cuda:0": 2**30 + 3}, default_device="cuda:0") as session:
        result, metrics = run(session)
        with result:
            assert metrics["processed_bytes"] == 2**40 + width
            assert metrics["blocks"] == 1025
            assert metrics["peak_bytes"] == session.peak() == 2**30 + 3

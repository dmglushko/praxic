"""Optional integration tests with real CuPy device arrays."""

from pathlib import Path

import pytest


@pytest.fixture
def gpu(monkeypatch):
    cp = pytest.importorskip("cupy")
    try:
        if not cp.cuda.runtime.getDeviceCount():
            pytest.skip("no CUDA device")
    except cp.cuda.runtime.CUDARuntimeError as exc:
        pytest.skip(f"CUDA unavailable: {exc}")

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples"))
    import resident_gpu

    return resident_gpu


def test_device_pipeline(gpu, monkeypatch, tmp_path):
    cp = gpu.cp
    monkeypatch.chdir(tmp_path)

    def refuse(*args, **kwargs):
        pytest.fail("intermediate copied to host")

    class DeviceOnly(cp.ndarray):
        get = item = tolist = __array__ = __iter__ = __float__ = refuse

    arange = cp.arange

    def guarded_grid(*args, **kwargs):
        return arange(*args, **kwargs).view(DeviceOnly)

    pointers = []

    def observe(array):
        if array.ndim:
            assert isinstance(array, DeviceOnly)
            pointers.append(array.data.ptr)
        else:
            assert array.dtype == cp.float64
        return device_of(array)

    device_of = gpu.device_of
    monkeypatch.setattr(gpu, "device_of", observe)
    monkeypatch.setattr(cp, "arange", guarded_grid)
    monkeypatch.setattr(cp, "asnumpy", refuse)
    pool = cp.cuda.MemoryPool()
    with cp.cuda.using_allocator(pool.malloc):
        with gpu.gpu_session() as session:
            result = gpu.variance(session)
            assert result == pytest.approx(gpu.EXPECTED, rel=1e-13)
            assert len(pointers) == 3 and len(set(pointers)) == 1
            assert session.peak() == gpu.BUDGET
            assert session.usage() == 0
        assert session.closed and pool.used_bytes() == 0
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("operation", ["arange", "mean"])
def test_budget_refuses_before_kernel(gpu, monkeypatch, operation):
    def unexpected(*args, **kwargs):
        pytest.fail(f"{operation} ran despite insufficient budget")

    monkeypatch.setattr(gpu.cp, operation, unexpected)
    budget = gpu.ARRAY_BYTES - 1 if operation == "arange" else gpu.BUDGET - 1
    with gpu.gpu_session(budget) as session:
        with pytest.raises(gpu.resident.ResidentBudgetError):
            gpu.variance(session)
        assert session.refusals == 1
        assert session.usage() == 0


def test_verification_rejects_wrong_result(gpu, monkeypatch):
    monkeypatch.setattr(gpu, "variance", lambda session: 0.0)
    with pytest.raises(ArithmeticError, match="variance"):
        gpu.main()

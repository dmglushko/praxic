import copy
import ctypes
import gc
import json
import os
import pickle
import subprocess
import sys
import weakref
from pathlib import Path

import pytest

from praxic.resident import (
    Handle,
    ResidentBudgetError,
    ResidentError,
    ResidentSession,
    StaleHandleError,
    WrongDeviceError,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class Buf:
    """A plain CPU value with `.nbytes`, weak-referenceable so lifetimes can be observed."""

    def __init__(self, data, device="cpu"):
        self.data = list(data)
        self.nbytes = 8 * len(self.data)
        self.device = device


class Opaque:
    """Stands in for a GPU array: any attempt to convert, serialize, compare, hash or print it fails."""

    def __init__(self, nbytes, device="cuda:0"):
        object.__setattr__(self, "_meta", {"nbytes": nbytes, "device": device})

    @property
    def nbytes(self):
        return self._meta["nbytes"]

    @property
    def device(self):
        return self._meta["device"]

    def _refuse(self, *args, **kwargs):
        raise AssertionError("the session touched the payload of an opaque device value")

    __array__ = __bytes__ = __iter__ = __len__ = __bool__ = __float__ = __int__ = __index__ = _refuse
    __eq__ = __ne__ = __lt__ = __hash__ = __repr__ = __str__ = __format__ = _refuse
    __reduce__ = __reduce_ex__ = __getstate__ = __copy__ = __deepcopy__ = __buffer__ = _refuse
    __dlpack__ = __cuda_array_interface__ = __array_interface__ = property(_refuse)


def opaque_device(value):
    return value.device


def add(a, b):
    return Buf(x + y for x, y in zip(a.data, b.data))


def scale(a, *, factor):
    return Buf(x * factor for x in a.data)


# -- identity and composition ------------------------------------------------------------------


def test_values_keep_their_identity_through_a_pipeline():
    with ResidentSession() as s:
        source = Buf([1, 2, 3])
        a = s.put(source)
        assert s.get(a) is source
        b = s.call(scale, a, settings={"factor": 2})
        c = s.call(add, a, b)
        seen = []
        d = s.call(lambda v: seen.append(v) or v, c)
        assert seen[0] is s.get(c) is s.get(d)
        assert s.get(c).data == [3, 6, 9]
        assert d.nbytes == 0  # the same object is charged once
        assert s.usage("cpu") == 3 * 24
        assert isinstance(a, Handle) and a.device == "cpu" and a.nbytes == 24 and a.key is None


def test_plain_positional_inputs_and_explicit_device_labels():
    with ResidentSession({"cpu": 1000, "CUDA:1": "1K"}) as s:
        assert s.budget("cuda:1") == 1024 and s.budget() == 1000
        h = s.call(lambda n: Opaque(n, "cuda:1"), 100, device="cuda:1")
        assert h.device == "cuda:1" and s.usage("cuda:1") == 100 and s.usage() == 0


# -- explicit-key reuse ------------------------------------------------------------------------


def test_keyed_reuse_needs_same_key_function_settings_and_inputs():
    runs = []

    def scaled(a, *, factor):
        runs.append(factor)
        return Buf(x * factor for x in a.data)

    with ResidentSession() as s:
        x = s.put(Buf([1, 2]))
        first = s.call(scaled, x, key="scale", settings={"factor": 2})
        again = s.call(scaled, x, key="scale", settings={"factor": 2})
        assert s.get(again) is s.get(first) and runs == [2] and (s.hits, s.misses) == (1, 1)

        # 2, 2.0, True, 0.0 and -0.0 are distinct settings, so none of them is a stale hit.
        for factor in (2.0, True, 0.0, -0.0):
            s.call(scaled, x, key="scale", settings={"factor": factor})
        assert runs == [2, 2.0, True, 0.0, -0.0]
        s.call(scaled, x, key="other", settings={"factor": 2})  # another key
        s.call(lambda a, *, factor: Buf(a.data), x, key="scale", settings={"factor": 2})  # another function
        twin = s.put(Buf([1, 2]))  # equal contents, distinct input
        s.call(scaled, twin, key="scale", settings={"factor": 2})
        assert runs == [2, 2.0, True, 0.0, -0.0, 2, 2] and s.hits == 1

        assert s.invalidate("scale") >= 6
        s.call(scaled, x, key="scale", settings={"factor": 2})
        assert runs[-1] == 2 and len(runs) == 8


def test_changing_an_input_in_place_stops_reuse():
    runs = []

    def total(a):
        runs.append(1)
        return Buf([sum(a.data)])

    def bump(a):
        a.data[0] += 10
        a.nbytes = 8 * len(a.data)
        return a  # in-place: the same object comes back

    with ResidentSession() as s:
        x = s.put(Buf([1, 2]))
        before = s.get(s.call(total, x, key="total"))
        # The dropped "total" handle left a cached value; bumping x makes it unreachable, so it goes.
        assert s.call(bump, x).nbytes == 0 and s.usage() == 16
        after = s.call(total, x, key="total")  # x changed: no stale hit
        assert s.get(after).data == [13] and before.data == [3] and len(runs) == 2

        s.get(x).data[1] = 100  # a change the session cannot see...
        assert s.invalidate(x) == 1  # ...so the caller says so
        assert s.get(s.call(total, x, key="total")).data == [111] and len(runs) == 3


def test_keyed_calls_refuse_unhashable_inputs_and_handles_in_settings():
    with ResidentSession() as s:
        x = s.put(Buf([1]))
        with pytest.raises(TypeError, match="plain settings"):
            s.call(scale, x, key="k", settings={"factor": object()})
        with pytest.raises(TypeError, match="positional inputs"):
            s.call(scale, x, settings={"factor": x})
        with pytest.raises(TypeError, match="plain settings"):
            s.call(add, x, Buf([2]), key="k")
        assert s.call(add, x, Buf([2])).nbytes == 8  # without a key anything goes


# -- memory accounting, budgets, eviction ------------------------------------------------------


def test_sizes_come_from_nbytes_or_a_declaration():
    with ResidentSession() as s:
        held = [s.put(Buf([1, 2])), s.put(Buf([1, 2]), nbytes=100), s.put(bytearray(7), nbytes=len)]
        assert [h.nbytes for h in held] == [16, 100, 7]
        with pytest.raises(ResidentError, match="size is unknown"):
            s.put(object())
        with pytest.raises(ResidentError, match="less than its .nbytes"):
            s.put(Buf([1, 2]), nbytes=8)
        assert s.usage() == s.peak() == 123
        assert s.summary()["refusals"] == 2


def test_budget_refuses_before_running_when_size_is_declared():
    calls = []
    with ResidentSession({"cpu": 100}) as s:
        with pytest.raises(ResidentBudgetError, match="more than the whole cpu budget"):
            s.call(lambda: calls.append(1), nbytes=101)
        held = s.put(Buf(range(10)))
        with pytest.raises(ResidentBudgetError, match="does not spill"):
            s.call(lambda: calls.append(1), nbytes=50)
        assert calls == [] and s.usage() == held.nbytes == 80 and s.refusals == 2
        del held
        assert s.usage() == 0  # a dropped handle is released at the next session operation


def test_refused_result_is_not_kept_alive():
    with ResidentSession({"cpu": 64}) as s:
        made = []

        def big():
            made.append(weakref.ref(value := Buf(range(9))))
            return value

        with pytest.raises(ResidentBudgetError) as info:
            s.call(big, key="big")
        assert isinstance(info.value, MemoryError)
        gc.collect()
        assert made[0]() is None and s.usage() == 0 and s.summary()["values"] == 0


def test_released_cached_values_are_evicted_oldest_first_but_never_held_or_pinned_ones():
    with ResidentSession({"cpu": 24}) as s:
        make = lambda tag: Buf([tag])
        refs = {}
        for tag in (1, 2):
            with s.call(make, tag, key="make") as h:
                refs[tag] = weakref.ref(s.get(h))
        assert s.usage() == 16 and s.summary()["cached"] == 2
        kept = s.call(make, 3, key="make", pin=True)
        s.release(kept)
        held = s.call(make, 4, key="make")  # evicts tag 1, the least recently used
        gc.collect()
        assert refs[1]() is None and refs[2]() is not None and s.evictions == 1
        again = s.call(make, 2, key="make")  # a hit holds 2 again
        with pytest.raises(ResidentBudgetError, match="held by live handles or pinned"):
            s.call(make, 5, key="make")  # 2 and 4 are held, 3 is pinned
        assert s.get(held).data == [4] and s.get(again).data == [2] and s.hits == 1
        assert s.invalidate("make") == 3 and s.usage() == 16  # 2 and 4 are still held


def test_max_cached_bounds_released_cached_values():
    with ResidentSession(max_cached=1) as s:
        for tag in range(3):
            s.release(s.call(lambda t: Buf([t]), tag, key="k"))
        assert s.summary()["cached"] == 1 and s.evictions == 2 and s.usage() == 8


# -- reference lifetimes -----------------------------------------------------------------------


def test_release_drop_and_close_free_values():
    s = ResidentSession()
    x = s.put(Buf([1]))
    x_ref = weakref.ref(s.get(x))
    y = s.call(scale, x, settings={"factor": 3})
    y_ref = weakref.ref(s.get(y))
    z = s.call(scale, x, key="z", settings={"factor": 4})
    z_ref = weakref.ref(s.get(z))

    s.release(y)
    gc.collect()
    assert y_ref() is None and not y.alive

    del z  # dropped without release: the cached value stays for reuse
    gc.collect()
    assert z_ref() is not None and s.usage() == 16
    assert s.summary()["values"] == 2

    w = s.call(scale, x, settings={"factor": 5})
    w_ref = weakref.ref(s.get(w))
    del w  # an uncached value goes as soon as its last handle does
    gc.collect()
    assert s.usage() == 16 and w_ref() is None

    s.close()
    gc.collect()
    assert x_ref() is None and z_ref() is None and not x.alive and s.closed
    assert s.usage() == 0 and s.peak() == 24
    s.close()  # idempotent


def test_freeing_an_input_drops_results_cached_from_it():
    with ResidentSession() as s:
        x = s.put(Buf([1]))
        derived = s.call(scale, x, key="d", settings={"factor": 2})
        d_ref = weakref.ref(s.get(derived))
        s.release(derived)
        s.release(x)  # nobody can name x again, so its cached result is unreachable
        gc.collect()
        assert d_ref() is None and s.usage() == 0 and s.summary()["cached"] == 0


def test_handles_and_sessions_cannot_be_pickled_or_copied():
    with ResidentSession() as s:
        h = s.put(Buf([1]))
        for attempt in (lambda: pickle.dumps(h), lambda: copy.copy(h), lambda: copy.deepcopy(h), lambda: pickle.dumps(s)):
            with pytest.raises(TypeError, match="cannot be"):
                attempt()
        assert repr(h) == "<Handle #1 cpu 8 bytes>"


# -- exceptions --------------------------------------------------------------------------------


def test_exceptions_propagate_and_leave_the_session_intact():
    class Boom(Exception):
        pass

    def fail(a):
        raise Boom("inside the step")

    with ResidentSession() as s:
        x = s.put(Buf([1]))
        with pytest.raises(Boom, match="inside the step"):
            s.call(fail, x, key="fail")
        assert s.errors == 1 and s.usage() == 8 and s.summary()["values"] == 1 and x.alive
        with pytest.raises(Boom):
            s.call(fail, x, key="fail")  # failures are never cached
        assert s.misses == 2 and s.hits == 0

    session = ResidentSession()
    with pytest.raises(Boom), session:
        h = session.put(Buf([1]))
        raise Boom
    assert session.closed and not h.alive


def test_errors_in_user_sizing_or_device_probes_propagate():
    def bad_size(value):
        raise KeyError("size")

    with ResidentSession() as s:
        with pytest.raises(KeyError):
            s.put(Buf([1]), nbytes=bad_size)
        assert s.usage() == 0


# -- devices -----------------------------------------------------------------------------------


def test_wrong_device_cases():
    with ResidentSession({"cpu": None, "cuda:0": "1M"}, device_of=opaque_device) as s:
        host = s.put(Buf([1, 2]))
        with pytest.raises(WrongDeviceError, match="never moves data"):
            s.call(lambda b: Opaque(16), host, device="cuda:0")
        moved = s.call(lambda b: Opaque(b.nbytes), host, device="cuda:0", cross_device=True)
        assert moved.device == "cuda:0" and s.usage("cuda:0") == 16
        with pytest.raises(WrongDeviceError, match="on cuda:0, but the call declared cpu"):
            s.call(lambda: Opaque(8))  # default device is cpu
        with pytest.raises(WrongDeviceError, match="no budget declared"):
            s.put(Opaque(8, "cuda:1"), device="cuda:1")
        with pytest.raises(WrongDeviceError, match="not cpu"):
            s.get(moved, device="cpu")
        with pytest.raises(ValueError, match="not a device label"):
            s.put(Buf([1]), device="cuda 0")
        with pytest.raises(WrongDeviceError, match="on cpu, but the call declared cuda:0"):
            s.put(s.get(host), device="cuda:0", nbytes=16)
        assert s.refusals == 2
    with ResidentSession() as s:
        host = s.put(Buf([1]))
        with pytest.raises(WrongDeviceError, match="already held on cpu"):
            s.put(s.get(host), device="gpu", nbytes=8)


def test_opaque_device_values_are_never_converted_or_serialized():
    with ResidentSession({"cuda:0": 1000}, default_device="cuda:0", device_of=opaque_device) as s:
        a = s.put(Opaque(400))
        b = s.call(lambda v: Opaque(v.nbytes), a, key="copy")
        combine = lambda u, v, *, mode: Opaque(200)
        c = s.call(combine, a, b, key="combine", settings={"mode": "sum"})
        assert s.get(s.call(combine, a, b, key="combine", settings={"mode": "sum"})) is s.get(c)
        s.release(c)
        s.call(lambda v: v, b)  # in place
        with pytest.raises(ResidentBudgetError):
            s.call(lambda: Opaque(600))
        s.invalidate(None)
        assert s.usage("cuda:0") == 800 and s.peak("cuda:0") == 1000
        assert json.dumps(s.summary())  # plain scalars only


# -- stale handles -----------------------------------------------------------------------------


def test_stale_handles_are_refused():
    s = ResidentSession()
    other = ResidentSession()
    h = s.put(Buf([1]))
    foreign = other.put(Buf([2]))
    with pytest.raises(StaleHandleError, match="another resident session"):
        s.get(foreign)
    with pytest.raises(StaleHandleError, match="another resident session"):
        s.call(scale, foreign, settings={"factor": 1})
    s.release(h)
    for attempt in (lambda: s.get(h), lambda: s.release(h), lambda: s.call(scale, h, settings={"factor": 1}), lambda: h.device):
        with pytest.raises(StaleHandleError, match="released"):
            attempt()
    assert repr(h) == "<Handle released>"
    kept = s.put(Buf([3]))
    s.close()
    with pytest.raises(StaleHandleError):
        s.get(kept)
    with pytest.raises(ResidentError, match="closed"):
        s.put(Buf([4]))
    other.close()


def test_bad_arguments():
    with pytest.raises(ValueError, match="bytes as an int or a size with a unit"):
        ResidentSession({"cpu": "100"})
    with pytest.raises(ValueError, match="non-negative"):
        ResidentSession({"cpu": -1})
    with pytest.raises(WrongDeviceError):
        ResidentSession({"cuda:0": 1})  # the default device needs a budget too
    with pytest.raises(ValueError, match="listed twice"):
        ResidentSession({"cpu": 1, "CPU": 2})
    with ResidentSession() as s:
        with pytest.raises(ValueError, match="pin=True needs a key"):
            s.call(Buf, [1], pin=True)
        with pytest.raises(TypeError, match="non-empty string"):
            s.call(Buf, [1], key="")
        with pytest.raises(TypeError, match="expected a Handle"):
            s.get("x")


# -- nothing touches the file system or the network --------------------------------------------

_AUDIT: list | None = None
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_WRITE_EVENTS = {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.truncate", "os.chmod", "os.link",
                 "os.symlink", "shutil.copyfile", "shutil.move", "shutil.rmtree", "tempfile.mkstemp",
                 "tempfile.mkdtemp", "socket.connect", "socket.bind", "subprocess.Popen", "os.system",
                 "pickle.find_class", "marshal.dumps"}


def _audit(event, args):
    if _AUDIT is None:
        return
    if event == "open":
        mode, flags = args[1], args[2]
        if (isinstance(mode, str) and set(mode) & set("wax+")) or (isinstance(flags, int) and flags & _WRITE_FLAGS):
            _AUDIT.append((event, args[0]))
    elif event in _WRITE_EVENTS:
        _AUDIT.append((event, args[:1]))


sys.addaudithook(_audit)


def test_a_full_session_writes_no_files(tmp_path, monkeypatch):
    global _AUDIT
    monkeypatch.chdir(tmp_path)
    sys.path.insert(0, str(EXAMPLES))
    try:
        import resident as example
    finally:
        sys.path.remove(str(EXAMPLES))
    _AUDIT = []
    try:
        result = example.analyze(2000, 1, [4, 16, 64, 256], 70_000)
        with ResidentSession({"cuda:0": 10_000}, default_device="cuda:0", device_of=opaque_device) as s:
            x = s.put(Opaque(1000))
            for step in range(5):
                x = s.call(lambda v, *, step: Opaque(1000), x, key="step", settings={"step": step})
            with pytest.raises(ResidentBudgetError):
                s.call(lambda: Opaque(9_500), nbytes=9_500)
        events = list(_AUDIT)
    finally:
        _AUDIT = None
    assert events == []
    assert list(tmp_path.iterdir()) == []
    assert result["evictions"] == 2 and result["hits"] == 2 and result["peak_bytes"] == 64_000


# -- the example inside a normal Praxic experiment ---------------------------------------------


def test_example_experiment_returns_only_scalars(tmp_path):
    out = tmp_path / "run"
    subprocess.run(
        [sys.executable, EXAMPLES / "resident.py", "--out", out],
        env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")},
        check=True,
        stdout=subprocess.DEVNULL,
    )
    report = json.loads((out / "report.json").read_text())
    assert report["branch_count"] == 2
    for branch in report["branches"]:
        outputs = branch["outputs"]
        assert all(isinstance(v, (bool, int, float)) for v in outputs.values())
        assert outputs["hits"] == 2 and outputs["misses"] == 5 and outputs["evictions"] == 2
        assert outputs["last_window_reused"] is True
        assert outputs["peak_bytes"] == 4 * outputs["array_bytes"] <= 700 * 1024
        rms = [outputs[f"rms_window_{w}"] for w in (4, 16, 64, 256)]
        assert rms == sorted(rms) and rms[0] > 0


# -- a real GPU through the CUDA driver API, when one is present -------------------------------


def _cuda_driver():
    try:
        lib = ctypes.CDLL("libcuda.so.1")
    except OSError:
        return None
    ptr, u64 = ctypes.c_uint64, ctypes.c_size_t
    lib.cuMemAlloc_v2.argtypes = [ctypes.POINTER(ptr), u64]
    lib.cuMemFree_v2.argtypes = [ptr]
    lib.cuMemsetD32_v2.argtypes = [ptr, ctypes.c_uint, u64]
    lib.cuMemcpyDtoD_v2.argtypes = [ptr, ptr, u64]
    lib.cuMemcpyDtoH_v2.argtypes = [ctypes.c_void_p, ptr, u64]  # host address as an int
    device, context = ctypes.c_int(), ctypes.c_void_p()
    if (lib.cuInit(0) or lib.cuDeviceGet(ctypes.byref(device), 0)
            or lib.cuDevicePrimaryCtxRetain(ctypes.byref(context), device) or lib.cuCtxSetCurrent(context)):
        return None
    return lib


CUDA = _cuda_driver()


@pytest.mark.skipif(CUDA is None, reason="no CUDA driver or GPU available")
def test_real_gpu_buffers_stay_on_the_device():
    freed = []

    class DeviceBuffer(Opaque):
        def __init__(self, nbytes):
            super().__init__(nbytes, "cuda:0")
            handle = ctypes.c_uint64()
            assert CUDA.cuMemAlloc_v2(ctypes.byref(handle), nbytes) == 0
            object.__setattr__(self, "ptr", handle.value)

        def __del__(self):
            assert CUDA.cuMemFree_v2(self.ptr) == 0
            freed.append(self.ptr)

    def fill(*, nbytes, word):
        out = DeviceBuffer(nbytes)
        assert CUDA.cuMemsetD32_v2(out.ptr, word, nbytes // 4) == 0
        return out

    def copy_of(src):
        out = DeviceBuffer(src.nbytes)
        assert CUDA.cuMemcpyDtoD_v2(out.ptr, src.ptr, src.nbytes) == 0
        return out

    def overwrite_head(buf, *, word):
        assert CUDA.cuMemsetD32_v2(buf.ptr, word, buf.nbytes // 8) == 0
        return buf  # in place

    def read_words(buf, offsets):  # test-side check only, after the pipeline
        out = []
        for offset in offsets:
            word = ctypes.c_uint32()
            assert CUDA.cuMemcpyDtoH_v2(ctypes.addressof(word), buf.ptr + 4 * offset, 4) == 0
            out.append(word.value)
        return out

    mib = 1 << 20
    with ResidentSession({"cuda:0": 96 * mib}, default_device="cuda:0", device_of=opaque_device) as s:
        a = s.call(fill, key="fill", settings={"nbytes": 32 * mib, "word": 7})
        b = s.call(copy_of, a, key="copy")
        s.call(overwrite_head, b, settings={"word": 9})
        assert s.get(s.call(fill, key="fill", settings={"nbytes": 32 * mib, "word": 7})) is s.get(a)
        c = s.call(copy_of, b, key="copy")
        with pytest.raises(ResidentBudgetError):
            s.call(fill, settings={"nbytes": 32 * mib, "word": 1}, nbytes=32 * mib)
        assert s.usage("cuda:0") == s.peak("cuda:0") == 96 * mib
        n = 8 * mib  # words per buffer
        assert read_words(s.get(a), [0, n - 1]) == [7, 7]
        assert read_words(s.get(b), [0, n // 2 - 1, n // 2, n - 1]) == [9, 9, 7, 7]
        assert read_words(s.get(c), [0, n - 1]) == [9, 7]
        c_ptr = s.get(c).ptr
        s.release(c)
        gc.collect()
        assert s.usage("cuda:0") == 96 * mib  # cached under "copy", not freed yet
        s.invalidate("copy")
        gc.collect()
        assert c_ptr in freed and s.usage("cuda:0") == 64 * mib
    gc.collect()
    assert len(freed) == 3


def test_keyword_order_is_visible_to_a_resident_step():
    def values(**kwargs):
        return list(kwargs.values())

    with ResidentSession() as session:
        first = session.call(values, settings={"a": 1, "b": 2}, key="order", nbytes=len)
        second = session.call(values, settings={"b": 2, "a": 1}, key="order", nbytes=len)
        assert session.get(first) == [1, 2]
        assert session.get(second) == [2, 1]


def test_in_place_growth_refused_even_with_a_single_handle():
    with ResidentSession({"cpu": 4}) as s:
        h = s.put(bytearray(1), nbytes=len)
        with pytest.raises(ResidentBudgetError):
            s.call(lambda b: (b.extend(bytes(10)), b)[1], h, nbytes=len)
        assert not h.alive
        assert s.usage() == s.summary()["values"] == 0
        assert s.peak() == s.refusals == 1


def test_resize_updates_one_charge_and_evicts_only_as_needed():
    def resize(b, size):
        b[:] = bytes(size)
        return b

    with ResidentSession({"cpu": 10}) as s:
        root = s.put(bytearray(2), nbytes=len)
        alias = s.put(s.get(root))
        s.release(s.call(bytearray, 3, nbytes=len, key="other"))
        grown = s.call(resize, alias, 6)
        assert s.usage() == s.peak() == 9 and s.evictions == 0
        larger = s.call(resize, grown, 10, nbytes=len)
        assert s.usage() == s.peak() == root.nbytes == 10 and s.evictions == 1
        smaller = s.call(resize, larger, 0, nbytes=0)
        assert s.usage() == root.nbytes == 0 and s.peak() == 10
        assert all(h.nbytes == 0 for h in (alias, grown, larger, smaller))
        resized = s.call(resize, smaller, 3, nbytes=3)
        s.release(root)
        assert s.usage() == 3 and len(s.get(resized)) == 3
        for handle in (alias, grown, larger, smaller, resized):
            s.release(handle)
        assert s.usage() == 0


def test_reported_resize_reclaims_stale_dependencies_before_budget_check():
    def resize(b, size):
        b.nbytes = size
        return b

    with ResidentSession({"cpu": 24}) as s:
        root = s.call(Buf, [1], key="make")
        s.release(s.call(add, root, root, key="double", pin=True))
        alias = s.call(resize, root, 24)
        assert s.summary()["cached"] == s.evictions == 0
        assert s.usage() == root.nbytes == s.peak() == 24
        s.release(s.call(resize, alias, 8))
        assert s.usage() == root.nbytes == 8
        s.call(add, alias, root, key="double")
        assert s.misses == 3 and s.hits == 0


def test_refused_resize_stales_all_aliases_but_preserves_unrelated_cache():
    with ResidentSession({"cpu": 12}) as s:
        root = s.call(bytearray, 1, key="source", nbytes=len)
        hit = s.call(bytearray, 1, key="source")
        alias = s.put(s.get(root))
        pending = s.put(s.get(root))
        old = s.call(bytearray, alias, key="copy", nbytes=len)
        s.release(s.call(bytearray, root, key="released", nbytes=len, pin=True))
        other = s.call(bytearray, 2, key="other", nbytes=len)
        saved = s.get(other)
        s.release(other)
        live = s.put(bytearray(3), nbytes=len)
        del pending
        with pytest.raises(ResidentBudgetError):
            s.call(lambda b: (b.extend(bytes(9)), b)[1], alias)
        for h in (root, hit, alias):
            assert not h.alive
            with pytest.raises(StaleHandleError):
                s.get(h)
        assert len(s.get(old)) == 1 and len(s.get(live)) == 3
        assert s.summary()["cached"] == 1 and s.summary()["values"] == 3
        assert s.refusals == 1 and s.evictions == 0 and s.usage() == 6
        assert s.get(s.call(bytearray, 2, key="other")) is saved
        assert len(s.get(s.call(bytearray, 1, key="source", nbytes=len))) == 1


def test_invalid_in_place_size_cannot_leave_a_stale_charge():
    with ResidentSession() as s:
        root = s.put(Buf([1]))
        ref = weakref.ref(s.get(root))
        s.release(s.call(add, root, root, key="add"))
        with pytest.raises(ResidentError, match="less than") as error:
            s.call(lambda b: (setattr(b, "nbytes", 16), b)[1], root, nbytes=8)
        gc.collect()
        assert error.value and ref() is None
        assert not root.alive and s.summary()["cached"] == s.usage() == 0


@pytest.mark.parametrize("cleanup", ["release", "invalidate", "evict"])
def test_deep_cached_chain_cleanup(cleanup):
    depth = 3000
    with ResidentSession({"cpu": depth + 1}) as s:
        root = previous = s.call(bytearray, 1, key="root", nbytes=len)
        for _ in range(depth):
            current = s.call(bytearray, previous, key="step", nbytes=len)
            if previous is not root or cleanup == "evict":
                s.release(previous)
            previous = current
        s.release(previous)
        if cleanup == "release":
            assert s.invalidate("root") == 1
            s.release(root)
        elif cleanup == "invalidate":
            s.release(root)
            assert s.invalidate() == depth + 1
        else:
            s.release(s.put(bytearray(depth + 1), nbytes=len))
        assert s.usage() == s.summary()["values"] == s.summary()["cached"] == 0
        assert s.peak() == s.misses == depth + 1
        assert s.evictions == (1 if cleanup == "evict" else 0)


def test_sizing_failure_after_mutation_drops_aliases_and_propagates():
    def failed_size(value):
        raise KeyError("size")

    with ResidentSession() as s:
        root = s.put(bytearray(1), nbytes=len)
        alias = s.put(s.get(root))
        with pytest.raises(KeyError, match="size"):
            s.call(lambda b: (b.extend(bytes(3)), b)[1], alias, nbytes=failed_size)
        assert not root.alive and not alias.alive
        assert s.usage() == s.summary()["values"] == 0


def test_reput_resized_object_retains_live_intermediate_and_its_cache():
    with ResidentSession({"cpu": 8}) as s:
        value = bytearray(1)
        root = s.put(value, nbytes=len)
        intermediate = s.call(bytearray, root, key="copy", nbytes=len)
        s.release(s.call(bytearray, intermediate, key="next", nbytes=len))
        value.extend(bytes(3))
        alias = s.put(value)
        assert root.nbytes == 4 and alias.nbytes == 0 and s.usage() == 6
        assert s.summary()["cached"] == 1
        s.release(s.call(bytearray, intermediate, key="next", nbytes=len))
        assert s.hits == 1
        s.release(intermediate)
        assert s.usage() == 4 and s.summary()["cached"] == 0

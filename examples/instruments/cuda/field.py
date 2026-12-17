"""Square one stored Poisson P2 nodal vector on one CUDA device and check every bit."""

import ctypes as C
import hashlib
import json
import math
import os
import struct
import sys
from contextlib import ExitStack
from pathlib import Path

# The experiment snapshots the driver binding alongside this script.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from praxic_evidence.instruments.cuda import _GPU, _Driver

_PTX = b"""
.version 6.0
.target sm_70
.address_size 64

.visible .entry square(.param .u64 src, .param .u64 dst, .param .u32 length)
{
    .reg .pred %outside;
    .reg .u32 %block, %width, %i, %n;
    .reg .u64 %in, %out, %offset;
    .reg .f64 %x;

    mov.u32 %block, %ctaid.x;
    mov.u32 %width, %ntid.x;
    mov.u32 %i, %tid.x;
    mad.lo.u32 %i, %block, %width, %i;
    ld.param.u32 %n, [length];
    setp.ge.u32 %outside, %i, %n;
    @%outside ret;
    mul.wide.u32 %offset, %i, 8;
    ld.param.u64 %in, [src];
    ld.param.u64 %out, [dst];
    add.u64 %in, %in, %offset;
    add.u64 %out, %out, %offset;
    ld.global.f64 %x, [%in];
    mul.rn.f64 %x, %x, %x;
    st.global.f64 [%out], %x;
    ret;
}
"""


def read_field(path):
    import h5py

    with h5py.File(path, "r") as solution:
        attrs = solution.attrs
        if attrs["schema"] != b"Solution" or attrs["schema_version"] != 3 or attrs["degree"] != 2:
            raise ValueError("Expected a Poisson Solution v3 of degree 2")
        if not isinstance(solution.get("u", getlink=True), h5py.HardLink):
            raise TypeError("Expected the field inside the stored solution")
        u = solution["u"]
        if (
            not isinstance(u, h5py.Dataset)
            or u.ndim != 1
            or not 0 < len(u) <= 65536
            or u.dtype.kind != "f"
            or u.dtype.itemsize != 8
            or u.is_virtual
            or u.external
            or u.id.get_create_plist().get_nfilters()
        ):
            raise ValueError("Expected a small, nonempty binary64 nodal vector")
        values = u[:].tolist()
    if not all(math.isfinite(x * x) for x in values):
        raise ValueError("Expected finite values and squares")
    return values


def square(driver, requested, values):
    """Create a private context and copy the kernel's output back before teardown."""
    inventory = driver.inventory()
    if inventory["visible_uuids"] != [requested]:
        raise RuntimeError("The requested UUID must be the only visible CUDA device")
    ptr, device_ptr, size, uint = C.c_void_p, C.c_uint64, C.c_size_t, C.c_uint
    bind = driver.bind
    data = struct.pack(f"<{len(values)}d", *values)
    result = C.create_string_buffer(len(data))
    with ExitStack() as cleanup:
        context, current = ptr(), C.c_int()
        destroy = bind("cuCtxDestroy_v2", ptr)
        bind("cuCtxCreate_v2", C.POINTER(ptr), uint, C.c_int)(C.byref(context), 0, driver.device(0))
        cleanup.callback(destroy, context)
        bind("cuCtxGetDevice", C.POINTER(C.c_int))(C.byref(current))
        actual = driver.uuid(current.value)
        if actual != requested:
            raise RuntimeError("CUDA context device differs from the requested UUID")

        module, kernel = ptr(), ptr()
        bind("cuModuleLoadData", C.POINTER(ptr), ptr)(C.byref(module), _PTX)
        cleanup.callback(bind("cuModuleUnload", ptr), module)
        bind("cuModuleGetFunction", C.POINTER(ptr), ptr, C.c_char_p)(
            C.byref(kernel), module, b"square"
        )
        src, dst, count = device_ptr(), device_ptr(), uint(len(values))
        for buffer in (src, dst):
            bind("cuMemAlloc_v2", C.POINTER(device_ptr), size)(C.byref(buffer), len(data))
            cleanup.callback(bind("cuMemFree_v2", device_ptr), buffer)
        bind("cuMemcpyHtoD_v2", device_ptr, ptr, size)(src, data, len(data))
        # A missing write leaves a NaN, even for an expected zero.
        bind("cuMemsetD8_v2", device_ptr, C.c_ubyte, size)(dst, 255, len(data))
        args = (ptr * 3)(C.addressof(src), C.addressof(dst), C.addressof(count))
        launch = bind("cuLaunchKernel", ptr, *([uint] * 7), ptr, C.POINTER(ptr), ptr)
        launch(kernel, (count.value + 127) // 128, 1, 1, 128, 1, 1, 0, None, args, None)
        bind("cuCtxSynchronize")()
        bind("cuMemcpyDtoH_v2", ptr, device_ptr, size)(result, dst, len(data))
    return result.raw, actual, inventory


def check(values, gpu):
    cpu = b"".join(struct.pack("<d", x * x) for x in values)
    if gpu != cpu:
        raise ValueError("CUDA and CPU squares differ")
    return {
        "count": len(values),
        "nonzero_squares": sum(x != 0 for (x,) in struct.iter_unpack("<d", gpu)),
        "gpu_sha256": hashlib.sha256(gpu).hexdigest(),
        "cpu_sha256": hashlib.sha256(cpu).hexdigest(),
    }


def main(requested):
    # A plain CPU policy clears the environment, including any inherited GPU mask.
    if "CUDA_VISIBLE_DEVICES" not in os.environ:
        raise ValueError("This stage requires CUDA placement or recording")
    if not _GPU.fullmatch(requested):
        raise ValueError("Supply one full GPU UUID by argument or CUDA_VISIBLE_DEVICES")
    os.environ["CUDA_CACHE_DISABLE"] = "1"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    path = Path("solution.h5")
    values = read_field(path)
    gpu, actual, inventory = square(_Driver(), requested, values)
    record = {
        "case_id": hashlib.sha256(path.read_bytes()).hexdigest(),
        "mask": os.environ["CUDA_VISIBLE_DEVICES"],
        "requested_uuid": requested,
        "context_uuid": actual,
        "cuda": inventory,
        **check(values, gpu),
    }
    Path("squares.f64").write_bytes(gpu)
    Path("check.json").write_text(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit("usage: field.py [GPU-uuid]")
    main(sys.argv[1] if len(sys.argv) == 2 else os.environ.get("CUDA_VISIBLE_DEVICES", ""))

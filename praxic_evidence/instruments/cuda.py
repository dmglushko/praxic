"""Optional CUDA Driver API inventory. No context, allocation or kernel is created."""

import ctypes as C
import json
import os
import re
import subprocess
import sys
from uuid import UUID

__all__ = ["collect", "select"]

_GPU = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_NO_DEVICE = 100
_COMPUTE_CAPABILITY_MAJOR = 75
_COMPUTE_CAPABILITY_MINOR = 76


def _check(status, function, args):
    if status:
        raise RuntimeError(f"{function.__name__} returned CUDA error {status}")
    return status


class _Driver:
    """Small ctypes binding also staged with the field example."""

    def bind(self, name, *args):
        function = getattr(self.lib, name)
        function.argtypes = args
        function.restype = C.c_int
        function.errcheck = _check
        return function

    def __init__(self):
        if "MIG-" in os.environ.get("CUDA_VISIBLE_DEVICES", ""):
            raise RuntimeError("CUDA inventory supports whole GPUs only")
        self.lib = C.CDLL("libcuda.so.1")
        integer = C.POINTER(C.c_int)
        version, count = C.c_int(), C.c_int()
        self.bind("cuDriverGetVersion", integer)(C.byref(version))
        self.version = version.value
        init = self.lib.cuInit
        init.argtypes = [C.c_uint]
        init.restype = C.c_int
        status = init(0)
        if status != _NO_DEVICE:
            _check(status, init, ())
            self.bind("cuDeviceGetCount", integer)(C.byref(count))
        if version.value <= 0 or count.value < 0:
            raise RuntimeError("Invalid CUDA driver version or device count")
        self.count = count.value

    def device(self, ordinal):
        device = C.c_int()
        self.bind("cuDeviceGet", C.POINTER(C.c_int), C.c_int)(C.byref(device), ordinal)
        return device.value

    def uuid(self, device):
        raw, physical = (C.c_ubyte * 16)(), (C.c_ubyte * 16)()
        self.bind("cuDeviceGetUuid_v2", C.c_void_p, C.c_int)(raw, device)
        self.bind("cuDeviceGetUuid", C.c_void_p, C.c_int)(physical, device)
        # A MIG compute instance must never be selected as its enclosing GPU.
        if bytes(raw) != bytes(physical) or not any(raw):
            raise RuntimeError("Expected a nonzero, whole-device CUDA UUID")
        return "GPU-" + str(UUID(bytes=bytes(raw)))

    def describe(self, device):
        name, memory = C.create_string_buffer(256), C.c_size_t()
        self.bind("cuDeviceGetName", C.c_char_p, C.c_int, C.c_int)(name, len(name), device)
        self.bind("cuDeviceTotalMem_v2", C.POINTER(C.c_size_t), C.c_int)(C.byref(memory), device)
        attribute = self.bind("cuDeviceGetAttribute", C.POINTER(C.c_int), C.c_int, C.c_int)
        major, minor = C.c_int(), C.c_int()
        attribute(C.byref(major), _COMPUTE_CAPABILITY_MAJOR, device)
        attribute(C.byref(minor), _COMPUTE_CAPABILITY_MINOR, device)
        if not name.value or not memory.value or major.value < 1 or minor.value < 0:
            raise RuntimeError("Incomplete CUDA device properties")
        return {
            "uuid": self.uuid(device),
            "model": name.value.decode("utf-8"),
            "memory_bytes": memory.value,
            "compute_capability": [major.value, minor.value],
        }

    def inventory(self):
        devices = [self.describe(self.device(i)) for i in range(self.count)]
        uuids = [d["uuid"] for d in devices]
        if len(set(uuids)) != len(uuids):
            raise RuntimeError("Duplicate visible CUDA UUID")
        return {"driver_version": self.version, "visible_uuids": uuids, "devices": devices}


def collect() -> dict:
    """Probe the inherited allocation in a fresh interpreter, in CUDA ordinal order.

    CUDA can retain a previous mask after initialization. Let a new driver process
    interpret the current mask, including numeric ordinals, UUIDs and empty masks.
    """
    from ..store import Error, parse

    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", __file__],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Error("cuda_failed", f"Cannot run CUDA probe: {exc}") from exc
    if result.returncode:
        code = "cuda_unavailable" if result.returncode == 2 else "cuda_failed"
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise Error(code, f"CUDA probe exited {result.returncode}: {detail}")
    return parse(result.stdout)


def select(uuid: str) -> str:
    """Validate a full device UUID for a child process. Never change the caller's mask."""
    from ..store import Error

    if not isinstance(uuid, str) or not _GPU.fullmatch(uuid):
        raise Error("cuda_placement", "Expected a full canonical GPU UUID")
    if uuid not in collect()["visible_uuids"]:
        raise Error("cuda_placement", f"CUDA device {uuid} is not visible in this allocation")
    return uuid


if __name__ == "__main__":
    try:
        print(json.dumps(_Driver().inventory(), allow_nan=False))
    except (OSError, AttributeError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
    except (RuntimeError, ValueError) as exc:
        sys.exit(str(exc))

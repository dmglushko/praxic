"""Which machine and process this is, and what it can know about another one.

Two machines can have the same host name, and so can two containers. So a process
is described by the boot of its kernel and by its process namespace too. Only
processes under one kernel can take turns without the filesystem, and only within one
process namespace does a missing process mean that it ended.

What we do not know proves nothing. Then a person has to say that a process ended.
"""

import os
import platform
import re
import secrets
from functools import lru_cache
from pathlib import Path

# Filesystems that a single kernel mounts at a time. After a restart, whoever wrote there is gone.
_LOCAL = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "bcachefs", "zfs", "tmpfs"}


def _boot():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_bytes().decode().strip()
    except OSError:
        return "unknown-" + secrets.token_hex(16)  # Then nobody can recognize us, not even another process here.


def _space():
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return "unknown-" + secrets.token_hex(16)


BOOT, SPACE = _boot(), _space()


@lru_cache
def local_disk(place):
    """Whether this path is on a disk or in the memory of this machine, as far as we can tell."""
    path, best = os.path.realpath(place), ("", "")
    try:
        lines = os.fsdecode(Path("/proc/self/mountinfo").read_bytes()).splitlines()
    except OSError:
        return False
    for line in lines:
        fields, _, source = line.partition(" - ")
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields.split()[4])
        if len(mount) >= len(best[0]) and (path + "/").startswith(mount.rstrip("/") + "/"):
            best = mount, source.split()[0]
    return best[1] in _LOCAL


def process(pid):
    """(state, start time) from Linux proc(5), fields 3 and 22.

    The command in parentheses can contain spaces and closing parentheses.
    Start time is in ticks since boot.
    """
    fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
    return fields[0], int(fields[19])


def identity(place, pid=None):
    """This process, or one it started, as others see it who find this in ``place``."""
    pid = pid or os.getpid()
    return {"host": platform.node(), "pid": pid, "start_ticks": process(pid)[1], "boot": BOOT, "space": SPACE,
            **({"local_disk": True} if place and local_disk(str(place)) else {})}


def restarted(info, place):
    """Whether this process ended with an earlier start of the machine that owns the disk of ``place``."""
    boot = info.get("boot")
    return bool(boot and boot != BOOT and not any(b.startswith("unknown") for b in (boot, BOOT))
                and info.get("local_disk") and local_disk(str(place)))


def here(info, place):
    """Whether we can tell if this process still runs."""
    if info.get("host") != platform.node():
        return False
    if info.get("boot") is None:
        # Older versions of Praxic only wrote the host name. On a local disk that is enough.
        return local_disk(str(place))
    if info["boot"] == BOOT:
        return info.get("space") == SPACE
    return restarted(info, place)


def running(info):
    """True, False, or None if we may not look. Only for a process that is ``here``."""
    if info.get("boot") not in (None, BOOT):
        return False
    try:
        state, started = process(info["pid"])
    except (FileNotFoundError, ProcessLookupError):
        # Some systems hide the processes of other users in /proc.
        try:
            os.kill(info["pid"], 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return None
    except PermissionError:
        return None
    return state not in (b"Z", b"X") and started == info["start_ticks"]


def look_again(directory):
    """Ask the server of a network filesystem about this directory, instead of trusting what we remember.

    Nothing may depend on this. It only makes changes from elsewhere show up sooner.
    """
    if local_disk(str(directory)):
        return
    import ctypes

    try:
        statx = ctypes.CDLL(None).statx
    except (AttributeError, OSError):
        return
    now, force, basic = -100, 0x2000, 0x7FF  # AT_FDCWD, AT_STATX_FORCE_SYNC, STATX_BASIC_STATS
    statx(now, os.fsencode(directory), force, basic, ctypes.create_string_buffer(256))

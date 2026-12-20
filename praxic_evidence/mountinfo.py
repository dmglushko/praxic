"""Read mount paths from Linux procfs without interpreting literal Unicode as escapes."""

import os
import re
from pathlib import Path


def _path(field):
    raw = re.sub(rb"\\([0-3][0-7]{2})", lambda m: bytes([int(m[1], 8)]), field)
    return os.fsdecode(raw)


def mounts(proc="/proc"):
    """Yield the root, mount point, filesystem type and superblock options."""
    try:
        lines = (Path(proc) / "self" / "mountinfo").read_bytes().splitlines()
    except OSError:
        return
    for line in lines:
        fields, _, tail = line.partition(b" - ")
        fields, tail = fields.split(), tail.split()
        if len(fields) >= 5 and len(tail) >= 3:
            yield _path(fields[3]), _path(fields[4]), os.fsdecode(tail[0]), os.fsdecode(tail[2])

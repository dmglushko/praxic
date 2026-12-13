"""Shared saved-report constants and small, platform-independent helpers."""

import re
from typing import Any

REPORT_FORMAT_VERSION = 2
_OBJECT_NAME_RE = re.compile(r"^[0-9a-f]{64}\.[A-Za-z0-9._-]{1,32}$")  # <content_id><ext>


def _validate_hex64(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def format_bytes(num: int) -> str:
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    value = float(num)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.2f} {unit}" if unit != "B" else f"{num} B"
        value /= 1024.0
    return f"{num} B"

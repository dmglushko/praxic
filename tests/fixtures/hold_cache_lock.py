"""Take a cache's cross-process lock and hold it until killed.

usage: hold_cache_lock.py CACHE_DIR LOCK_MODE READY_FILE

Creates READY_FILE once the lock is held. The tests SIGKILL this process to leave an abandoned
lock behind (a lockfile whose owner is dead) and check that the next process recovers it.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from praxic import Cache


def main() -> int:
    root, mode, ready = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    cache = Cache(root, lock_mode=mode)
    with cache._locked():
        ready.write_text("locked")
        time.sleep(600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

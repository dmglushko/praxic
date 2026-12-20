"""One authoritative order for claims, completions and changes of ownership.

Workers compete to link a complete file at the next sequence number. The
winner commits one transition. A loser must read the winner and reconsider
its proposal. In particular no process starts on a losing claim. This needs
atomic, coherent hard links within one filesystem. It takes no distributed
advisory locks and has no process that has to stay alive to release one.
"""

from __future__ import annotations

import errno
import os
import random
import re
import stat
import tempfile
import time
from pathlib import Path

from ..records import require
from ..store import BlobStreams, Error, canonical, digest, parse


def read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), f"Invalid pool file {path}", "corrupt")
        return stream.read()


def _sync_directory(path):
    folder = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def commit(path: Path, data: bytes) -> bool:
    """Return whether we published. Never overwrite another writer's bytes."""
    directory = path.parent
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".staging-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            # A network filesystem may commit a link, lose the reply
            # and return EEXIST on retransmission. Only our private
            # inode proves we won, even for byte-identical proposals.
            if not os.path.samefile(tmp, path):
                return False
        _sync_directory(directory)
        return True
    finally:
        os.unlink(tmp)


class Spool(BlobStreams):
    """The entire worker-side storage interface. Only the publisher needs a Store."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()

    def _dir(self, name):
        return os.open(self.directory / name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def _staging_dir(self):
        return self._dir("blobs")

    def create(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in ("blobs", "events", "results", "logs", "leases"):
            (self.directory / name).mkdir(mode=0o700, exist_ok=True)

    def put_blob(self, data):
        key = digest(data)
        path = self.directory / "blobs" / key
        if path.exists() or not commit(path, data):
            require(self.blob(key) == data, "Pool blob changed", "corrupt")
        return key

    def blob(self, key):
        require(isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key), "Invalid blob ID")
        try:
            data = read(self.directory / "blobs" / key)
        except FileNotFoundError:
            raise Error("corrupt", f"Missing pool blob {key}") from None
        require(digest(data) == key, f"Corrupt pool blob {key}", "corrupt")
        return data

    def result(self, token):
        require(re.fullmatch("[0-9a-f]{32}", token), "Invalid attempt token")
        return self.directory / "results" / token


class Lease:
    """One replaceable marker per worker, outside the scientific history.

    Renewal and expiry rename the same generation. Exactly one wins, even
    when a new heartbeat arrives during recovery. Once expired, any peer
    can finish publishing the loss if the first recovery process dies.
    """

    def __init__(self, spool, worker):
        self.directory = spool.directory / "leases" / worker

    def start(self):
        # Directory rename can only replace an absent or empty destination.
        # A stale empty listing must never let a retry add "0" beside an
        # advanced generation or an expiry that already won.
        parent = self.directory.parent
        with tempfile.TemporaryDirectory(dir=parent, prefix=".starting-") as tmp:
            (Path(tmp) / "0").touch(exist_ok=False)
            try:
                os.rename(tmp, self.directory)
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
                self.generation()  # retry of a prior join, validate the existing marker
        _sync_directory(self.directory)
        _sync_directory(parent)

    _UNAVAILABLE = object()

    def _read(self):
        # A concurrent rename can cross the directory iterator's cursor.
        # A newly joined worker's directory can also take time to appear.
        try:
            names = os.listdir(self.directory)
            if len(names) == 1:
                if names[0] == "expired":
                    # The observer that renamed it may have died before fsync.
                    _sync_directory(self.directory)
                    return None
                if re.fullmatch(r"0|[1-9][0-9]*", names[0]):
                    return int(names[0])
        except (FileNotFoundError, NotADirectoryError):
            pass
        return self._UNAVAILABLE

    def generation(self):
        """One-shot reads can wait for visibility but cannot infer a loss."""
        for delay in (0, 0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.28):
            if delay:
                time.sleep(delay)
            marker = self._read()
            if marker is not self._UNAVAILABLE:
                return marker
        raise Error("corrupt", f"Missing or invalid worker lease {self.directory.name}")

    def expire_if_stale(self, seen, seconds):
        """Observe once per sweep without sleeping in the worker's heartbeat loop."""
        if seen is None:
            # A previous observer may have expired the lease but died
            # before publishing the loss. A one-shot reader can finish it.
            return self.generation() is None
        marker = self._read()
        if marker is None:
            return True
        now = time.monotonic()
        worker = self.directory.name
        previous, since = seen.get(worker, (None, None))
        if previous != marker:
            # A gap in visibility breaks the observation period. Start a
            # full new lease even if the same generation reappears.
            seen[worker] = marker, now
            return False
        if now - since < seconds:
            return False
        if marker is self._UNAVAILABLE:
            raise Error("corrupt", f"Missing or invalid worker lease {worker}")
        return self.advance(marker, expire=True)

    def advance(self, generation, *, expire=False):
        target = self.directory / ("expired" if expire else str(generation + 1))
        try:
            os.rename(self.directory / str(generation), target)
        except FileNotFoundError:
            # The rename may have completed before a network retransmission.
            if not target.exists():
                return False
        if expire:
            _sync_directory(self.directory)
        return True


class Journal:
    """Incrementally fold new transitions. A reader never repairs a gap."""

    def __init__(self, spool, state):
        self.spool = spool
        self.events = spool.directory / "events"
        self.state = state
        self.state.observation_blobs = spool
        self.head = digest(canonical(state.manifest))
        self.length = 0
        self._collisions = 0

    @property
    def next(self):
        return self.events / f"{self.length:012d}"

    def _apply(self, data):
        row = parse(data)
        require(
            isinstance(row, dict)
            and row.keys() == {"previous", "event"}
            and row["previous"] == self.head
            and canonical(row) == data,
            f"Broken pool journal at event {self.length}",
            "corrupt",
        )
        self.state.apply(row["event"])
        self.length += 1
        self.head = digest(data)

    def refresh(self, *, check=False):
        while True:
            try:
                data = read(self.next)
            except FileNotFoundError:
                break
            self._apply(data)
        if check:
            # An interrupted link can leave a private staging file. A later
            # committed number behind a missing one is never a clean prefix.
            names = [p.name for p in self.events.iterdir() if not p.name.startswith(".")]
            require(all(re.fullmatch(r"[0-9]{12}", n) for n in names), "Bad journal file")
            high = max((int(n) for n in names), default=-1)
            while self.length <= high:
                try:
                    self._apply(read(self.next))
                except FileNotFoundError:
                    raise Error("corrupt", f"Gap in pool journal at {self.length}") from None
        return self.state

    def _retry(self):
        self._collisions = min(self._collisions + 1, 6)
        time.sleep(random.uniform(0, 0.0005 * 2**self._collisions))
        self.refresh()
        return False

    def append(self, event):
        data = canonical({"previous": self.head, "event": event})
        try:
            accept = self.state.transition(parse(data)["event"])
        except Error:
            if self.next.exists():
                return self._retry()
            raise
        if event["op"] == "join":
            Lease(self.spool, event["worker"]).start()
        if not commit(self.next, data):
            return self._retry()
        self._collisions = 0
        accept()
        self.length += 1
        self.head = digest(data)
        return True

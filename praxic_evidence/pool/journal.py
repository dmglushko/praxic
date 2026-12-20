"""One authoritative order for claims, completions and changes of ownership.

Workers compete to link a complete file at the next sequence number. The
winner commits one transition. A loser must read the winner and reconsider
its proposal. In particular no process starts on a losing claim. This needs
atomic, coherent hard links within one filesystem. It takes no distributed
advisory locks and has no process that has to stay alive to release one.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from pathlib import Path

from ..records import require
from ..store import BlobStreams, Error, canonical, digest, parse


def read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), f"Invalid pool file {path}", "corrupt")
        return stream.read()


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
        folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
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
        for name in ("blobs", "events", "results", "logs"):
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


class Journal:
    """Incrementally fold new transitions. A reader never repairs a gap."""

    def __init__(self, spool, state):
        self.spool = spool
        self.events = spool.directory / "events"
        self.state = state
        self.state.observation_blobs = spool
        self.head = digest(canonical(state.manifest))
        self.length = 0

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

    def append(self, event):
        data = canonical({"previous": self.head, "event": event})
        try:
            accept = self.state.transition(parse(data)["event"])
        except Error:
            if self.next.exists():
                self.refresh()
                return False
            raise
        if not commit(self.next, data):
            self.refresh()
            return False
        accept()
        self.length += 1
        self.head = digest(data)
        return True

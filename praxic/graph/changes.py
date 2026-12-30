"""The files that hold the records of a study, safe for writers on several machines.

``.praxic/changes`` has one file per change, called 1, 2, 3 and so on, and now and
then a full copy such as ``64.db``. A file never changes once it has its name. The
study is the newest copy plus the changes after it.

A change gets the next number with a hard link, which fails if the name exists. That
is all we need from the filesystem: **of several machines that link the same name,
one succeeds.** Whoever loses has worked on an older state, so its change is refused.
This also holds for a machine that was suspended or lost for a while. File locks
only make processes of one machine wait for each other instead of losing.

Details that matter:

- A file is complete and flushed before it gets its name.
- Seeing an old state is harmless. A reader reports it, and a writer loses.
- Old files go away in ascending order, and never the newest copy. So if the number
  before ours is gone, or a later copy exists, we were too late. Whether it is gone
  is also asked with a hard link, because only the server can answer that. A look
  at the file could come from the memory of a machine that was suspended.
- Each change names the one before it. If a filesystem breaks its promise and two
  machines get the same number, the next change does not fit and everyone stops.
"""

import errno
import fcntl
import json
import os
import secrets
import sqlite3
import struct
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from .. import machine
from ..store import Error

LOCK_TIMEOUT = 30  # seconds to wait for other processes on this machine
COURTESY = 10  # seconds to let another machine finish a change that is hard to repeat
_NO_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EMLINK}


class Changes:
    def __init__(self, home):
        self.directory = home / "changes"
        self.locks = home / "locks"
        self.old = home / "study.db"  # where earlier versions kept everything

    # Read -------------------------------------------------------------------

    def newest(self):
        """The number of the newest full copy, or None."""
        machine.look_again(self.directory)
        try:
            names = os.listdir(self.directory)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise Error(f"Cannot read this study: {exc}") from None
        return max((int(n[:-3]) for n in names if n.endswith(".db") and n[:-3].isdigit()), default=None)

    def copy(self, number):
        return self.directory / f"{number}.db"

    def read(self, number):
        """This change, or None if nobody can see it yet."""
        try:
            data = (self.directory / str(number)).read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.ESTALE:
                return None
            raise Error(f"Cannot read change {number} of this study: {exc}") from None
        try:
            change = json.loads(data)
        except ValueError:
            change = None
        if not isinstance(change, dict) or not change.keys() >= {"id", "after", "graph", "rows", "sql"}:
            raise Error(f"Change {number} in {self.directory} is damaged. Restore this file from a backup")
        return change

    def has(self, number):
        """Whether this state is still kept. If not, there is a much newer one."""
        return (self.directory / str(number)).exists() or self.copy(number).exists()

    def _surely_has(self, number):
        """The same, but answered by the server and not by what this machine remembers."""
        temp = self.directory / f".new-{secrets.token_hex(8)}"
        for path in (self.directory / str(number), self.copy(number)):
            try:
                os.link(path, temp)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ESTALE):
                    raise
            else:
                temp.unlink(missing_ok=True)
                return True
        return False

    # Write ------------------------------------------------------------------

    def _publish(self, path, data, *, flush=True):
        """Give these bytes a name that is still free. False if it was taken.

        Without ``flush`` a power failure can undo this. A later flush covers it too.
        """
        self.directory.mkdir(parents=True, exist_ok=True)
        temp = self.directory / f".new-{secrets.token_hex(8)}"
        try:
            with temp.open("xb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.link(temp, path)
            if flush:
                _flush(path.parent)
            return True
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno in _NO_LINKS:
                raise Error("The filesystem of this study has no hard links, so Praxic cannot tell which of two "
                            f"writers was first ({exc}). Nothing was changed. Move the study to another filesystem"
                            ) from None
            raise
        finally:
            temp.unlink(missing_ok=True)

    def add(self, number, change, *, flush=True):
        """Whether this became change ``number``. If not, someone else was faster."""
        problem = None
        try:
            taken = self._publish(self.directory / str(number), json.dumps(change).encode(), flush=flush)
        except OSError as exc:
            # The reply can get lost after the server did it. The file itself tells.
            taken, problem = False, exc
        for _ in range(50):
            if winner := self.read(number):
                break
            if problem and not taken:
                raise Error(f"Cannot save a change: {problem}. If it still shows up later, it was saved after all")
            if (self.newest() or 0) > number:  # deleted while this process was suspended
                raise _unclear(number)
            time.sleep(0.02)
        else:
            raise _unclear(number)
        if winner["id"] != change["id"]:
            if taken:
                raise Error(f"Two machines got the same change number {number}, so this filesystem does not keep "
                            "hard links exclusive. Make all changes from one machine from now on")
            return False
        if self._surely_has(number - 1) and (self.newest() or 0) <= number:
            return True
        # We were late. Either others continued from our change, or this was an old number that was
        # free again. Files go away in ascending order, so ours cannot be there without the next one.
        if self._surely_has(number + 1) and (following := self.read(number + 1)):
            if following["after"] == change["id"]:
                return True
        elif not self._surely_has(number):
            raise _unclear(number)
        (self.directory / str(number)).unlink(missing_ok=True)
        return False

    def add_copy(self, number, data):
        return self._publish(self.copy(number), data)

    def add_marker(self, data):
        """Tell earlier versions that there is a study."""
        self._publish(self.old, data)

    def keep_old(self, version, data):
        self._publish(self.old.with_name(f"study-format-{version}.db"), data)

    def forget(self, before):
        """Delete what came before this full copy, lowest number first."""
        numbers = []
        for path in self.directory.iterdir():
            if path.name.isdigit():
                numbers.append(int(path.name))
            elif path.suffix == ".db" and path.stem.isdigit() and int(path.stem) < before:
                path.unlink(missing_ok=True)
            elif path.name.startswith(".new-") and (stamp := _stamp(path)) and time.time() - stamp[2] / 1e9 > 86400:
                path.unlink(missing_ok=True)  # Deleting one in use only makes its writer fail.
        for number in range(min(numbers, default=before), before):
            (self.directory / str(number)).unlink(missing_ok=True)

    # Wait for each other ------------------------------------------------------

    @contextmanager
    def lock(self, what, *, timeout=LOCK_TIMEOUT, wait=False):
        """Exclude other processes under this kernel. It says nothing about other machines."""
        try:
            self.locks.mkdir(parents=True, exist_ok=True)
            lock = (self.locks / f"{machine.BOOT}.{what}").open("a")
        except OSError as exc:
            raise Error(f"Cannot change this study: {exc}") from None
        with lock:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        doing = "updating batches in" if what == "batches" else "changing"
                        raise Error(f"Busy: another process is {doing} this study. Try again") from None
                    time.sleep(0.005)
                except OSError as exc:
                    raise Error(f"Cannot lock files next to this study: {exc}. Nothing was changed") from None
            yield

    @contextmanager
    def turn(self, *, ask=False):
        """Change the study while no other process here does. ``ask`` other machines to wait too.

        Asking is a courtesy that saves work. Nobody waits long for it, and nothing relies on it.
        """
        place = self.directory if self.directory.exists() else self.old.parent
        if not os.access(place, os.W_OK):
            raise Error(f"Cannot change this study, because {place} is not writable")
        with self.lock("graph"):
            note, mine = self.directory / ".next", None
            seen, since = None, time.monotonic()
            while text := _text(note):
                if text.startswith(machine.BOOT):  # from a process here that died, or it would have the lock
                    note.unlink(missing_ok=True)
                elif text != seen:
                    seen, since = text, time.monotonic()
                elif time.monotonic() - since > COURTESY:
                    note.unlink(missing_ok=True)
                time.sleep(0.02)
                machine.look_again(self.directory)
            if ask and self.directory.exists():
                mine = f"{machine.BOOT} {secrets.token_hex(8)}"
                with suppress(Error, OSError):
                    self._publish(note, mine.encode(), flush=False)
            try:
                yield
            finally:
                if mine and _text(note) == mine:
                    note.unlink(missing_ok=True)

    # Earlier formats ----------------------------------------------------------

    def old_version(self):
        """The format in ``study.db``, read without SQLite. None if there is no such file."""
        try:
            with self.old.open("rb") as source:
                header = source.read(64)
        except FileNotFoundError:
            return None
        return struct.unpack(">I", header[60:64])[0] if len(header) == 64 else 0

    def old_stamp(self):
        return tuple(_stamp(path) for path in (self.old, _journal(self.old)))

    def read_old(self, target):
        """Load ``study.db`` without touching it. Finishes an interrupted write in a private copy.

        SQLite would roll back a journal in place. If its writer is alive on
        another machine, that destroys the study.
        """
        for _ in range(100):
            stamp = self.old_stamp()
            files = [_bytes(path) for path in (self.old, _journal(self.old))]
            if stamp == self.old_stamp() and files[0] is not None:
                break
            time.sleep(0.02)
        else:
            raise Error("An older version of Praxic is changing this study. Try again")
        with tempfile.TemporaryDirectory(prefix="praxic-") as folder:
            copy = Path(folder) / "study.db"
            for path, data in zip((copy, _journal(copy)), files):
                if data is not None:
                    path.write_bytes(data)
            source = sqlite3.connect(copy)
            try:
                source.backup(target)
            except sqlite3.Error as exc:
                raise Error(f"Cannot read {self.old}: {exc}. Another machine may be changing it with an older "
                            "version of Praxic. Stop that, or restore the file from a backup") from None
            finally:
                source.close()
        return stamp

    @contextmanager
    def without_older_versions(self):
        """Hold the locks that SQLite takes on ``study.db``, so an older Praxic here cannot be half way."""
        try:
            file = self.old.open("r+b")
        except OSError as exc:
            raise Error(f"Cannot bring this study to the current format: {exc}") from None
        with file:
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.lockf(file, fcntl.LOCK_EX | fcntl.LOCK_NB, 512, 0x40000000)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN) or time.monotonic() >= deadline:
                        raise Error(f"An older version of Praxic is using this study ({exc}). Try again") from None
                    time.sleep(0.02)
            yield file

    def retire(self, file, marker):
        """Leave a file that makes older versions stop, also those that have it open.

        Every machine writes the same bytes, and no current version reads them.
        """
        _journal(self.old).unlink(missing_ok=True)
        file.seek(0)
        file.write(marker)
        file.truncate()
        file.flush()
        os.fsync(file.fileno())


def _unclear(number):
    return Error(f"Cannot tell whether this change was saved as number {number}. Other machines have replaced that "
                 "file since, or this machine cannot see it yet. Look at the study before you try again")


def _flush(directory):
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    finally:
        os.close(handle)


def _journal(path):
    return path.with_name(path.name + "-journal")


def _bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _text(path):
    try:
        return path.read_text()
    except OSError:
        return None


def _stamp(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

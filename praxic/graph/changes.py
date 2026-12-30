"""The files that hold the records of a study, safe for writers on several machines.

``.praxic/changes`` has one file per change. ``0`` is the database that the study
started with, and 1, 2, 3 and so on are the changes since. A file is complete before
it gets its name, never changes afterwards, and is never deleted or replaced.

A change gets the next number with a hard link, which fails if the name exists. That
is all we need from the filesystem: **of several machines that link the same name,
one succeeds.** As no number ever becomes free again, this also decides about a
machine that slept for a day in the middle of a change. File locks and clocks
decide nothing.

``.praxic/copies`` only saves time. A full copy such as ``64-ID.db`` spares readers the
changes up to 64. Without any, they start from ``0``.

We keep every change, because there is no safe way to thin them out. Deleting one
makes its number free. Replacing one with a small file does so for a moment on NFS,
where the client moves a file that someone has open out of the way first.
"""

import errno
import fcntl
import json
import os
import secrets
import socket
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
SINCE = 12  # the first format with these files. Earlier ones kept everything in study.db
_NO_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EMLINK}
_REFUSED = {errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EROFS, errno.ENAMETOOLONG}
_NO_LOCKS = {errno.ENOLCK, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL}


class Changes:
    def __init__(self, home):
        self.home = home
        self.directory = home / "changes"
        self.copies = home / "copies"
        self.old = home / "study.db"  # where earlier formats kept everything
        self._seen = None  # what a file looked like when we last checked its id

    # Read -------------------------------------------------------------------

    def path(self, number):
        return self.directory / str(number)

    def base(self):
        """What the study started with, or None."""
        return _bytes(self.path(0))

    def read(self, number):
        """This change, or None if nobody can see it yet."""
        try:
            data = _bytes(self.path(number))
        except OSError as exc:
            raise Error(f"Cannot read change {number} of this study: {exc}") from None
        if data is None:
            return None
        try:
            change = json.loads(data)
        except ValueError:
            change = None
        if not isinstance(change, dict) or not change.keys() >= {"id", "after", "format", "graph", "rows", "sql"}:
            raise Error(f"Change {number} in {self.directory} is damaged. Restore this file from a backup")
        return change

    def still(self, number, key):
        """Whether this is still the study in which that change got this number."""
        try:
            now = number, *_stamp(self.path(number))
        except (OSError, TypeError):
            return False
        if now != self._seen:
            found = _study_id(self.base()) if number == 0 else (self.read(number) or {}).get("id")
            if found != key:
                return False
            self._seen = now
        return True

    def gaps(self):
        """Numbers that are missing although there are later ones."""
        there = {int(name) for name in os.listdir(self.directory) if name.isdigit()}
        return sorted(set(range(max(there, default=0))) - there)

    # Full copies --------------------------------------------------------------

    def newest_copies(self):
        """[(number, id of that change, path)], the newest first."""
        machine.look_again(self.copies)
        try:
            names = os.listdir(self.copies)
        except OSError:
            return []
        found = []
        for name in names:
            number, _, key = name.removesuffix(".db").partition("-")
            if name.endswith(".db") and number.isdigit() and key:
                found.append((int(number), key, self.copies / name))
        return sorted(found, reverse=True)

    def save_copy(self, number, key, data):
        """Keep the newest two, for whoever is just reading the last but one."""
        self.copies.mkdir(exist_ok=True)
        temp = _complete(self.copies, data)
        try:
            os.replace(temp, self.copies / f"{number}-{key}.db")
        finally:
            temp.unlink(missing_ok=True)
        for _, _, path in self.newest_copies()[2:]:
            path.unlink(missing_ok=True)

    # Write ------------------------------------------------------------------

    def add(self, number, change, *, flush=True):
        """(whether this became change ``number``, why the disk could not confirm that or None)

        If not, someone else was faster. An ``Error`` means that nothing was saved,
        unless it says that this is unclear.
        """
        if self.path(number + 1).exists():
            for _ in range(250):
                if self.read(number):
                    return False, None
                machine.look_again(self.directory)
                time.sleep(0.02)
            raise Error(f"Change {number + 1} of this study is there, but not change {number}. Either this is an "
                        "incomplete copy, or this machine cannot see that file yet. Nothing was changed")
        return self._add(number, json.dumps(change).encode(), change["id"], lambda: self.read(number), flush)

    def add_base(self, data, key):
        """Start the study. If two machines do that at once, one of them wins."""
        saved, problem = self._add(0, data, key, self._base_as_change, True)
        if problem:
            raise _unflushed(problem)
        return saved

    def _base_as_change(self):
        data = self.base()
        return data and {"id": _study_id(data)}

    def _add(self, number, data, key, look, flush):
        path = self.path(number)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temp = _complete(self.directory, data)
        except OSError as exc:
            raise Error(f"Cannot save a change: {exc}. Nothing was changed") from None
        try:
            if not self._link(temp, path, key, look):
                return False, None
        finally:
            with suppress(OSError):  # It has its name, so this cannot matter any more.
                temp.unlink(missing_ok=True)
        try:
            if flush:
                _flush(path.parent)
        except OSError as exc:
            return True, exc
        return True, None

    def _link(self, temp, path, key, look):
        """Whether we got this name. Asking twice does no harm, as the second link then finds our file."""
        for _ in range(3):
            try:
                os.link(temp, path, follow_symlinks=False)
            except FileExistsError as exc:
                problem = exc
            except OSError as exc:
                problem = exc
            else:
                winner = None
                with suppress(Error, OSError):  # We have it. This only checks the filesystem.
                    winner = look()
                if winner and winner["id"] != key:
                    raise Error(f"Two machines got the same change number {path.name}, so this filesystem does not "
                                "keep hard links exclusive. Make all changes from one machine from now on")
                return True
            # Even after an error the server may have done it, and only the reply got lost.
            for _ in range(250 if isinstance(problem, FileExistsError) else 1):
                machine.look_again(path.parent)
                if winner := look():
                    return winner["id"] == key
                time.sleep(0.02)
        if problem.errno in _NO_LINKS:
            raise Error(f"This filesystem refuses hard links ({problem}), so Praxic cannot tell which of two "
                        "writers was first. Nothing was changed. Move the study to another filesystem")
        if problem.errno in _REFUSED:
            raise Error(f"Cannot save a change: {problem}. Nothing was changed")
        raise Error(f"Cannot tell whether this change was saved: {problem}. "
                    "Look at the study before you try again")

    # Wait for each other ------------------------------------------------------

    @contextmanager
    def lock(self, what, *, timeout=LOCK_TIMEOUT, wait=False):
        """Let processes on this machine take turns, so they do not overtake each other.

        This is only a courtesy. The name exists in this kernel and not in the shared
        folder, so it needs no locks from the filesystem, and it ends with the process.
        """
        try:
            info = self.home.stat()
        except OSError as exc:
            raise Error(f"Cannot change this study: {exc}") from None
        name = f"\0praxic {machine.BOOT} {info.st_dev} {info.st_ino} {what}"
        deadline = time.monotonic() + timeout
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as turn:
            while True:
                try:
                    turn.bind(name)
                    break
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE:
                        break  # Nobody can take turns here. Then the faster one wins.
                if not wait and time.monotonic() >= deadline:
                    doing = "updating batches in" if what == "batches" else "changing"
                    raise Error(f"Busy: another process is {doing} this study. Try again")
                time.sleep(0.005)
            yield

    @contextmanager
    def turn(self, *, ask=False):
        """Change the study while no other process here does. ``ask`` other machines to wait too.

        Asking is a courtesy that saves work. Nobody waits long for it, and nothing relies on it.
        """
        place = self.directory if self.directory.exists() else self.home
        if not os.access(place, os.W_OK):
            raise Error(f"Cannot change this study, because {place} is not writable")
        with self.lock("graph"):
            note, mine = self.directory / ".next", None
            deadline = time.monotonic() + COURTESY
            while text := _text(note):
                # One from this machine is left over, or its process would have the lock.
                if text.startswith(machine.BOOT) or time.monotonic() > deadline:
                    with suppress(OSError):
                        note.unlink(missing_ok=True)
                    break
                time.sleep(0.02)
                machine.look_again(self.directory)
            if ask:
                mine = f"{machine.BOOT} {secrets.token_hex(8)}"
                with suppress(OSError), note.open("x") as target:
                    target.write(mine)
            try:
                yield
            finally:
                if mine and _text(note) == mine:
                    with suppress(OSError):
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
                    if exc.errno in _NO_LOCKS:
                        break  # Without these locks SQLite cannot write here either.
                    if exc.errno not in (errno.EACCES, errno.EAGAIN) or time.monotonic() >= deadline:
                        raise Error(f"An older version of Praxic is using this study ({exc}). Try again") from None
                    time.sleep(0.02)
            yield file

    def keep_old(self, version, data):
        """Leave the study as it was under another name. A second machine would write the same."""
        kept = self.old.with_name(f"study-format-{version}.db")
        if not kept.exists():
            os.replace(_complete(self.home, data), kept)

    def retire(self, marker, file=None):
        """Leave a file that makes older versions stop, also those that have it open.

        Every machine writes the same bytes, and no current version reads them.
        """
        if file is None:
            os.replace(_complete(self.home, marker), self.old)
            return
        _journal(self.old).unlink(missing_ok=True)
        file.seek(0)
        file.write(marker)
        file.truncate()
        file.flush()
        os.fsync(file.fileno())


def _study_id(data):
    source = sqlite3.connect(":memory:")
    try:
        source.deserialize(data)
        return source.execute("SELECT id FROM study").fetchone()[0]
    except (sqlite3.Error, TypeError):
        return None
    finally:
        source.close()


def _unflushed(problem):
    return Error(f"This change was saved, but the disk did not confirm it ({problem}). A power failure could "
                 "still undo it. Check the disk before you continue")


def _complete(folder, data):
    """A new file with all of these bytes on disk, under a name that nobody uses."""
    temp = folder / f".new-{secrets.token_hex(8)}"
    try:
        with temp.open("xb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        with suppress(OSError):
            temp.unlink(missing_ok=True)
        raise
    return temp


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
    """None if there is no such file, or if another machine just replaced it."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ESTALE:
            return None
        raise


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

"""The files that hold the records of a study, safe for writers on several machines.

``.praxic/changes`` has one file per change. ``0`` is the database that the study
started with, and 1, 2, 3 and so on are the changes since, a thousand per folder. A file is
complete before it gets its name, never changes afterwards, and is never deleted or replaced.

A change gets the next number with a hard link, which fails if the name exists. That
is all we need from the filesystem: **of several machines that link the same name,
one succeeds.** As no number ever becomes free again, this also decides about a
machine that slept for a day in the middle of a change. File locks and clocks
decide nothing.

Each change starts with its own checksum, which is also its id, and names the id of the
change before. So a damaged, missing or foreign file is noticed.

``.praxic/copies`` only saves time. A full copy such as ``64-ID-SHA256.db`` spares readers the
changes up to 64. Without any, they start from ``0``.

We keep every change, because there is no safe way to thin them out. Deleting one
makes its number free. Replacing one with a small file does so for a moment on NFS,
where the client moves a file that someone has open out of the way first.
"""

import errno
import fcntl
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import struct
import tempfile
import time
from contextlib import closing, suppress
from pathlib import Path

from .. import machine
from ..store import Error, Unclear, block

LOCK_TIMEOUT = 30  # seconds to wait for other processes on this machine
COURTESY = 10  # seconds to let another machine finish a change that is hard to repeat
SPAN = 1000  # changes in one folder
PATIENCE = 5  # seconds to wait for a file that must be there but does not show up yet
SINCE = 16  # the first format with these files. Earlier ones kept everything in study.db
_NO_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EMLINK}
_REFUSED = {errno.ENOSPC, errno.EDQUOT, errno.EACCES, errno.EROFS, errno.ENAMETOOLONG}
_NO_LOCKS = {errno.ENOLCK, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL}


class DamagedChange(Error):
    """The contents still disagree with the checksum or header after repeated reads."""

    def __init__(self, path):
        self.path = path
        super().__init__(f"Change {path.name} is damaged. Restore {path} from a backup")


class Changes:
    def __init__(self, home):
        self.home = home
        self.directory = home / "changes"
        self.copies = home / "copies"
        self.old = home / "study.db"  # where earlier formats kept everything
        self._seen = None  # what a file looked like when we last checked its id
        self._bad = set()  # names of damaged full copies
        self._turns = []  # what ``lock`` holds, and maybe did not get to close

    # Read -------------------------------------------------------------------

    def path(self, number):
        """Its folder has the number of the first change in it."""
        return self.directory / str(number - number % SPAN) / str(number)

    def look_again(self, number):
        """Ask the server whether this change is there by now."""
        machine.look_again(self.directory)
        machine.look_again(self.path(number).parent)

    def _checked(self, path):
        """Return the id and contents. A short read can look like damage or even another id."""
        for attempt in range(3):
            data = _bytes(path)
            if data is None:
                return None, None
            if path.name == "0":
                # The base has no checksum. Its SQLite header gives the length in pages.
                page = int.from_bytes(data[16:18], "big")
                pages = int.from_bytes(data[28:32], "big")
                if data.startswith(b"SQLite format 3\0") and len(data) == (65536 if page == 1 else page) * pages:
                    return _id(data), data
            else:
                key, separator, body = data.partition(b"\n")
                if separator and key == _id(body).encode():
                    return key.decode(), body
            if attempt < 2:
                machine.look_again(path.parent)
                time.sleep(0.02)
        raise DamagedChange(path)

    def _read(self, number, *, expected=False):
        """A missing file is normal beyond the last change. Empty bytes never are."""
        path = self.path(number)

        def read():
            key, data = self._checked(path)
            if data is None and not expected and _stamp(path) is None:
                return None
            if data is None:
                raise OSError("the file is not visible")
            return data, key

        return self._patient(number, read)

    def _patient(self, number, read):
        """BeeGFS can briefly fail even on a change we just read."""
        deadline = time.monotonic() + PATIENCE
        while True:
            try:
                return read()
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise Error(f"Cannot see change {number} at {self.path(number)}: {exc}. "
                                "Open it again when the files are visible. If it stays missing, "
                                "check the study for an incomplete copy") from None
                self.look_again(number)
                time.sleep(0.02)

    def exists(self, number):
        """A missing name is normal. An error from stat calls for another look."""
        return self._patient(number, lambda: _stamp(self.path(number))) is not None

    def base(self, *, expected=False):
        """(what the study started with, its id), or None."""
        return self._read(0, expected=expected)

    def read(self, number, *, expected=False):
        """This change, or None if nobody can see it yet."""
        if (result := self._read(number, expected=expected)) is None:
            return None
        body, key = result
        return {**json.loads(body), "id": key}

    def still(self, number, key):
        """A different id proves a replacement. A missing answer never does."""
        path = self.path(number)

        def check():
            stamp = _stamp(path)
            if not stamp:
                raise OSError("the file is not visible")
            if (number, stamp) != self._seen:
                found = self._who(path)
                if not found:
                    raise OSError("cannot read its id")
                if found != key:
                    return False
                self._seen = number, stamp
            return True

        return self._patient(number, check)

    def _who(self, path):
        """The id of the change with this name, or None if we cannot tell yet."""
        try:
            return self._checked(path)[0]
        except OSError:
            return None

    def _listing(self, folder):
        deadline = time.monotonic() + PATIENCE
        while True:
            try:
                return os.listdir(folder)
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise Error(f"Cannot list changes in {folder}: {exc}. Try again") from None
                machine.look_again(folder)
                time.sleep(0.02)

    def folders(self):
        """Those that exist, in the order of their numbers."""
        machine.look_again(self.directory)
        names = [name for name in self._listing(self.directory) if _numbered(name)]
        return [self.directory / name for name in sorted(names, key=int)]

    def missing(self, *, patience=None, covered=-1):
        """Numbers that are not there although there are later ones, at most 1000 in a row.

        A listing can miss a file that was created while it was made, so we ask for each one again.
        """
        found, following = [], 0
        deadline = time.monotonic() + (PATIENCE if patience is None else patience)
        for number in sorted(int(name) for folder in self.folders() for name in self._listing(folder) if _numbered(name)):
            enough = len(found) + 1000
            for gap in range(following, number):
                if len(found) == enough:
                    break
                self.look_again(gap)
                while True:
                    try:
                        if _stamp(self.path(gap)) is not None:
                            break
                        # A full copy already has this change. Only verification and
                        # the next writer need to wait for the missing file.
                        if gap <= covered or time.monotonic() >= deadline:
                            found.append(gap)
                            break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise Error(f"Cannot check change {gap}: {exc}. Try again") from None
                    time.sleep(0.02)
                    self.look_again(gap)
            following = number + 1
        return found

    def damaged(self, last, missing=()):
        """The first change up to ``last`` that cannot be read, or that does not follow the one before. Or None."""
        try:
            before = None if 0 in missing else self.base(expected=True)[1]
        except DamagedChange:
            return 0
        for number in range(1, last + 1):
            if number in missing:
                before = None
                continue
            try:
                change = self.read(number, expected=True)
            except DamagedChange:
                return number
            if before and change["after"] != before:
                return number
            before = change["id"]
        return None

    # Full copies --------------------------------------------------------------

    def newest_copies(self):
        """[(number, id of that change, path)], the newest first, without those known to be damaged."""
        machine.look_again(self.copies)
        try:
            names = os.listdir(self.copies)
        except OSError:
            return []
        found = []
        for name in names:
            number, _, rest = name.removesuffix(".db").partition("-")
            key, _, checksum = rest.partition("-")
            if name.endswith(".db") and _numbered(number) and checksum and name not in self._bad:
                found.append((int(number), key, self.copies / name))
        return sorted(found, reverse=True)

    def read_copy(self, number, key, path):
        """Its bytes, or None if they are not those that were saved for this change."""
        for attempt in range(2):  # A copy can also disappear for good. Then start from an earlier one.
            try:
                data = path.read_bytes()
            except OSError:
                data = None
            if data:
                if path.name == _copy_name(number, key, data):
                    return data
                if attempt:
                    self.ignore_copy(path)
            machine.look_again(self.copies)
        return None

    def ignore_copy(self, path):
        self._bad.add(path.name)

    def save_copy(self, number, key, data):
        """Keep the newest two, for whoever is just reading the last but one."""
        self.copies.mkdir(exist_ok=True)
        temp = _complete(self.copies, data)
        try:
            os.replace(temp, self.copies / _copy_name(number, key, data))
        finally:
            temp.unlink(missing_ok=True)
        for path in [*(path for _, _, path in self.newest_copies()[2:]), *(self.copies / name for name in self._bad)]:
            path.unlink(missing_ok=True)

    # Write ------------------------------------------------------------------

    def add(self, number, change, *, flush=True):
        """(its id if this became change ``number`` or else None, why the disk could not confirm that or None)

        If not, someone else was faster. An ``Error`` means that nothing was saved, but ``Unclear``
        means that it may have been.
        """
        if self.exists(number + 1):
            deadline = time.monotonic() + PATIENCE
            while time.monotonic() < deadline:
                if self.exists(number):
                    return None, None
                self.look_again(number)
                time.sleep(0.02)
            raise incomplete([number])
        body = json.dumps({**change, "nonce": secrets.token_hex(8)}).encode()
        key = _id(body)
        return self._add(number, b"%s\n%s" % (key.encode(), body), key, flush)

    def add_base(self, data):
        """Start the study. If two machines do that at once, one of them wins. Returns the same as ``add``."""
        return self._add(0, data, _id(data), True)

    def _add(self, number, data, key, flush):
        path = self.path(number)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = _complete(path.parent, data)
        except OSError as exc:
            raise Error(f"Cannot save a change: {exc}. Nothing was changed") from None
        try:
            if not self._link(temp, path, key):
                return None, None
        finally:
            with suppress(OSError):  # It has its name, so this cannot matter any more.
                temp.unlink(missing_ok=True)
        try:
            if flush:
                # The folder too, as whoever created it may have died before that was on disk.
                _flush(path.parent)
                _flush(self.directory)
        except OSError as exc:
            return key, exc
        return key, None

    def _link(self, temp, path, key):
        """Whether we got this name. Asking twice does no harm, as the second link then finds our file."""
        doubt = None  # an error after which the server may have done it all the same
        for _ in range(3):
            taken = False
            try:
                os.link(temp, path, follow_symlinks=False)
            except OSError as exc:
                problem, taken = exc, isinstance(exc, FileExistsError)
                if not taken and exc.errno not in _NO_LINKS | _REFUSED:
                    doubt = exc
            else:
                try:
                    found = self._who(path)
                except DamagedChange as exc:
                    raise Unclear(f"The link succeeded but its contents could not be confirmed. {exc}") from None
                if found and found != key:
                    raise Error(f"Two machines got the same change number {path.name}, so this filesystem does not "
                                "keep hard links exclusive. Make all changes from one machine from now on")
                return True
            deadline = time.monotonic() + PATIENCE * taken
            while True:
                machine.look_again(path.parent)
                try:
                    if winner := self._who(path):
                        return winner == key
                except DamagedChange:
                    if doubt or not taken:
                        raise Unclear(f"Cannot confirm the contents of {path}. Check the study before you try again") from None
                    # Another writer got the name. Wait for its contents to become visible.
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            if taken:  # by us, if a reply got lost and the client asked again
                doubt = problem
        if doubt:
            raise Unclear(f"Cannot tell whether this change was saved: {doubt}. Look at the study before you "
                          "try again") from doubt
        if problem.errno in _NO_LINKS:
            raise Error(f"This filesystem refuses hard links ({problem}), so Praxic cannot tell which of two "
                        "writers was first. Nothing was changed. Move the study to another filesystem")
        raise Error(f"Cannot save a change: {problem}. Nothing was changed")

    # Wait for each other ------------------------------------------------------

    @block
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
            self._turns = [turn, *(t for t in self._turns if t.fileno() >= 0)]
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

    def let_go(self):
        """Hold up nobody here any more, after an interrupt."""
        for turn in self._turns:
            turn.close()

    @block
    def turn(self, *, ask=False):
        """Change the study while no other process here does. ``ask`` other machines to wait too.

        Asking is a courtesy that saves work. Nobody waits long for it, and nothing relies on it.
        """
        place = self.directory if self._patient(0, lambda: _stamp(self.directory)) else self.home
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
                return _version(source.read(64))
        except FileNotFoundError:
            return None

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
        self._recover(target, *files)
        return stamp

    def _recover(self, target, data, journal):
        with tempfile.TemporaryDirectory(prefix="praxic-") as folder:
            copy = Path(folder) / "study.db"
            for path, content in ((copy, data), (_journal(copy), journal)):
                if content is not None:
                    path.write_bytes(content)
            source = sqlite3.connect(copy)
            try:
                source.backup(target)
            except sqlite3.Error as exc:
                raise Error(f"Cannot read {self.old}: {exc}. Another machine may be changing it with an older "
                            "version of Praxic. Stop that, or restore the file from a backup") from None
            finally:
                source.close()

    @block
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

    def keep_old(self, version, data, more=""):
        """Leave the study as it was under another name, for people and older versions."""
        kept = self.old.with_name(f"study-format-{version}{more}.db")
        os.replace(_complete(self.home, data), kept)
        return kept

    def written_since(self, file):
        """What an older version changed in ``study.db`` after ``changes/0`` was made from it, or None.

        ``file`` is open and locked. Opening it again and closing that would end the lock.
        """
        def read():
            file.seek(0)
            data = file.read()
            return None if _version(data) >= SINCE else data  # Another machine may just have called ``retire``.

        if (data := read()) is None:
            return None
        with closing(sqlite3.connect(":memory:")) as old, closing(sqlite3.connect(":memory:")) as start:
            start.deserialize(self.base(expected=True)[0])
            try:
                self._recover(old, data, _bytes(_journal(self.old)))
                queries = [f"SELECT {columns} FROM {table} ORDER BY {columns}" for table, columns in old.execute(
                    "SELECT m.name, group_concat(c.name) FROM sqlite_master m, pragma_table_info(m.name) c "
                    "WHERE m.type = 'table' GROUP BY m.name")]
                if all(old.execute(query).fetchall() == start.execute(query).fetchall() for query in queries):
                    return None
                changed = old.serialize()
            except (Error, sqlite3.Error):
                time.sleep(0.2)
                if read() is None:
                    return None
                raise
        time.sleep(0.2)
        return read() and changed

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


def _numbered(name):
    return name.isascii() and name.isdigit()


def _id(data):
    return hashlib.sha256(data).hexdigest()[:32]


def _version(database):
    """The format of a study, from the first bytes of its SQLite file."""
    return struct.unpack(">I", database[60:64])[0] if len(database) >= 64 else 0


def _copy_name(number, key, data):
    """The checksum covers the change too, so a copy cannot pass for the one of another change or study."""
    return f"{number}-{key}-{hashlib.sha256(f'{number} {key} '.encode() + data).hexdigest()}.db"


def incomplete(numbers, more=""):
    listed = ", ".join(map(str, numbers[:5])) + (" and more" if len(numbers) > 5 else "")
    return Error(f"This study lacks the files of these changes, although there are later ones: {listed}. Either this "
                 f"is an incomplete copy, or this machine cannot see them yet. Nothing was changed{more}")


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

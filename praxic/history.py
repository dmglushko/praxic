"""Collected commands, including those with no result. Only the graph can authorise reuse.

A file is either a borrowed output of a cached run (digest), a private file
(token), or a record of what is gone. Tokens are never assigned twice. A
collector commits the disposal before unlinking, so even a late unlink from
another host cannot touch anything that has since become useful. Equal
private files may share an inode, never a token. Their content hash is
only a hint for linking and has no place in the graph.
"""

import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
import time
from contextlib import suppress
from pathlib import Path

from .store import Error, hash_file
from .workflow import failures

DEFAULT = 15 << 30


def limit(records):
    if records.has("retention") and (row := records.db.execute("SELECT budget FROM retention").fetchone()):
        return row[0]
    return DEFAULT


def stamp(path):
    info = path.lstat()
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _private(home, token):
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise Error("Invalid history file name")
    return home / "kept" / token


def _snapshot(path, target, file):
    """Hash while copying. A writer may still have the scratch inode open."""
    sha = hashlib.sha256()
    left = file["bytes"]
    with path.open("rb") as source, target.open("xb") as out:
        while left and (chunk := source.read(min(left, 1 << 20))):
            sha.update(chunk)
            if chunk.count(0) == len(chunk):
                out.seek(len(chunk), 1)  # Keep holes in sparse checkpoints.
            else:
                out.write(chunk)
            left -= len(chunk)
        out.truncate()
    file["bytes"] -= left
    file["content"] = sha.hexdigest()


def _keep(home, path, *, move=False, link=False, token=None, snapshot=None):
    token = token or secrets.token_hex(16)
    target = _private(home, token)
    target.parent.mkdir(exist_ok=True)
    if link:
        try:
            os.link(path, target)
            return token
        except PermissionError:
            pass  # Another user's read-only blob.
    if move:
        try:
            path.rename(target)
        except OSError as exc:
            if exc.errno not in (errno.EXDEV, errno.EBUSY, errno.EACCES, errno.EPERM, errno.EROFS):
                raise
        else:
            return token
    try:
        if snapshot is None:
            shutil.copyfile(path, target)
        else:
            _snapshot(path, target, snapshot)
        target.chmod(0o444)
    except OSError:
        target.unlink(missing_ok=True)
        raise
    return token


def _lost(file, why):
    file.update(reason=why, dropped=time.time())


class _Copies:
    """Hints only. A collector may remove any candidate before link succeeds."""

    def __init__(self):
        self.paths = {}
        self.checked = set()

    def index(self, records):
        for _, entry in _entries(records, "WHERE bytes >= 0"):
            for file in entry["files"].values():
                if "token" in file and "content" in file:
                    self.paths[file["content"]] = _private(records.home, file["token"])

    def remember(self, home, file):
        path = _private(home, file["token"])
        self.paths[file["content"]] = path
        self.checked.add(path)

    def link(self, home, key, token, current=None):
        """Link under a fresh name. Verify an existing copy before trusting it."""
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            return False
        target = _private(home, token)
        source = self.paths.get(key, home / "blobs" / key)
        try:
            if current and source.samefile(_private(home, current)):
                return False
            os.link(source, target)
        except OSError:
            return False
        with suppress(OSError):
            if source in self.checked or hash_file(target) == key:
                return True
        with suppress(OSError):
            target.unlink(missing_ok=True)
        return False


class Allowance:
    """Bound even a batch that nobody collects while this worker keeps failing."""

    def __init__(self, budget):
        self.copies = _Copies()
        self.left = budget
        self.lock = threading.Lock()

    def keep(self, home, path, info, file):
        with self.lock:
            if info.st_size > self.left:
                _lost(file, "limit")
                return
            self.left -= info.st_size
        try:
            # Never change an outside file through a hard link.
            if info.st_nlink == 1:
                path.chmod(0o444)
            if not info.st_size:
                file["token"] = _keep(home, path, move=info.st_nlink == 1)
                return
            try:
                file["token"] = _keep(home, path, snapshot=file)
            except OSError as exc:
                if info.st_nlink != 1 or exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                    raise
                # A rename may still fit. Never share this potentially open inode.
                file.pop("content", None)
                file["token"] = _keep(home, path, move=True)
                return
            with self.lock:
                token = secrets.token_hex(16)
                if self.copies.link(home, file["content"], token):
                    with suppress(OSError):
                        _private(home, file["token"]).unlink()
                    file["token"] = token
                self.copies.remember(home, file)
        except OSError:
            with self.lock:
                self.left += info.st_size
            raise


def _walk(folder):
    # os.walk recurses on Python 3.11. A deep tree must not hide its siblings.
    pending = [folder]
    while pending:
        root = pending.pop()
        with suppress(OSError):
            with os.scandir(root) as entries:
                names = []
                for item in entries:
                    if item.is_dir(follow_symlinks=False):
                        pending.append(item.path)
                    else:
                        names.append(item.name)
            yield Path(root), sorted(names)


def preserve(home, folder, staged, task, result, allowance):
    """Before scratch cleanup. Only recheck staged bytes if the metadata changed."""
    files = {}
    outputs = set(task["outputs"].values()) if result.get("status") == "ran" else set()
    for root, names in _walk(folder):
        for name in names:
            path = root / name
            raw = str(path.relative_to(folder))
            if raw in outputs:
                continue
            key = raw.encode(errors="backslashreplace").decode()
            while key in files or key in outputs:
                key += "#"
            file = {}
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                if raw in staged:
                    before, original = staged[raw]
                    if stamp(path) == before:
                        continue
                    if info.st_size == before[1]:
                        if not info.st_mode & stat.S_IRUSR and info.st_nlink == 1:
                            path.chmod(info.st_mode | stat.S_IRUSR)
                        if hash_file(path) == original:
                            continue
                file["bytes"] = info.st_size
                allowance.keep(home, path, info, file)
            except OSError as exc:
                _lost(file, str(exc))
            files[key] = file
    return files


def _entries(records, where="", args=()):
    if records.has("attempt"):
        for row in records.db.execute(f"SELECT * FROM attempt {where} ORDER BY id", args):
            yield row, json.loads(row["entry"])


def _save(records, origin, run, entry):
    # -1 excludes runs without private files from the index. Even an empty file can grow.
    sizes = [f["bytes"] for f in entry["files"].values() if "token" in f]
    size = sum(sizes) if sizes else -1
    records.db.execute(
        "INSERT INTO attempt(origin, run, entry, bytes) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(origin) DO UPDATE SET run=excluded.run, entry=excluded.entry, bytes=excluded.bytes",
        (origin, run, json.dumps(entry), size))


def bind(records, run, operation, port, name):
    """Reuse without a batch can give just one output of a run another name."""
    for row, entry in _entries(records, "WHERE run = ?", (run,)):
        aliases = entry["names"].setdefault(operation, {})
        if aliases.get(name) != port:
            aliases[name] = port
            _save(records, row["origin"], run, entry)


def _files(saved):
    # A damaged receipt must never name a blob or stop collection.
    if not isinstance(saved, dict):
        return {}
    files = {}
    for name, file in saved.items():
        if not isinstance(file, dict):
            continue
        if isinstance(file.get("token"), str) and re.fullmatch("[0-9a-f]{32}", file["token"]):
            if type(file.get("bytes")) is int and 0 <= file["bytes"] < 2**63:
                files[name] = {"token": file["token"], "bytes": file["bytes"]}
                if isinstance(key := file.get("content"), str) and re.fullmatch("[0-9a-f]{64}", key):
                    files[name]["content"] = key
        elif isinstance(file.get("dropped"), (float, int)) and isinstance(file.get("reason"), str):
            files[name] = {k: file[k] for k in ("bytes", "dropped", "reason") if k in file}
    return files


def collect(records, batch, manifest, results, pending, *, final):
    """In the change which accepts results. The same publication can be polled repeatedly."""
    tasks = manifest["tasks"]
    names = {name: {name: task.get("results", {})} for name, task in tasks.items()}
    for name, twin in manifest["twins"].items():
        names[twin["of"]][name] = twin.get("results", {})

    copies = _Copies()

    def remember(name, result, log):
        origin = f"{batch.name}/{log or name}"
        if records.db.execute("SELECT 1 FROM attempt WHERE origin = ?", (origin,)).fetchone():
            return
        task = tasks[name]
        run = records.run_named(f"{batch.name}/{name}") if result.get("status") == "ran" else None
        files = {}
        if log:
            with suppress(OSError, ValueError):
                saved = json.loads((batch / "work" / Path(log).name).read_bytes()) if not result else result.get("files", {})
                files = _files(saved)
        for file in files.values():
            if "content" in file:
                if not copies.paths:
                    copies.index(records)
                token = secrets.token_hex(16)
                if copies.link(records.home, file["content"], token, file["token"]):
                    _discard(records, file)
                    file["token"] = token
                copies.remember(records.home, file)
        if run:
            for port, key in result["outputs"].items():
                files[task["outputs"][port]] = {"digest": key}
        entry = dict(batch=batch.name, names=names[name], recipe=task["recipe"],
                     inputs=result.get("inputs") or failures.inputs(task, results),
                     sources=task.get("sources", {}), outputs=task["outputs"], files=files,
                     facts=result.get("facts", {}), state=result.get("status", "interrupted"),
                     finished=result.get("finished"), log=log)
        if "error" in result:
            entry["error"] = result["error"]
        if not result:
            with suppress(OSError):
                entry["log_modified"] = (batch / log).stat().st_mtime
        _save(records, origin, run, entry)

    for name in pending:
        result = results.get(name, {})
        if name in tasks and result.get("status") in ("failed", "ran"):
            remember(name, result, result.get("facts", {}).get("log_file"))
    if final:
        # A stopped worker may have left only its own log, even if a spare succeeded.
        ordered = list(tasks)
        with suppress(OSError):
            for log in (batch / "logs").glob("[0-9]*-*"):
                match = re.fullmatch(r"([0-9]{1,10})-[0-9a-f]{16}", log.name)
                if match and int(match[1]) < len(ordered):
                    remember(ordered[int(match[1])], {}, f"logs/{log.name}")


def _discard(records, file):
    records.db.execute("INSERT OR IGNORE INTO disposal VALUES (?)", (file.pop("token"),))


def _measure(records, entry):
    total = 0
    for file in entry["files"].values():
        if "token" in file:
            # A detached writer can still hold the file open after the rename.
            # During transfer the copy may not exist yet. Use its source size then.
            with suppress(OSError):
                file["bytes"] = _private(records.home, file["token"]).stat().st_size
            total += file["bytes"]
    return total


def trim(records):
    """Drop oversized files first, then oldest collected, independent of host clocks."""
    budget = limit(records)
    entries = list(_entries(records, "WHERE bytes >= 0"))
    total = sum(_measure(records, entry) for _, entry in entries)
    if total <= budget:
        return
    for oversized in (True, False):
        for row, entry in entries:
            changed = False
            for file in entry["files"].values():
                if "token" in file and file["bytes"] and (file["bytes"] > budget or not oversized and total > budget):
                    _discard(records, file)
                    _lost(file, "limit")
                    total -= file["bytes"]
                    changed = True
            if changed:
                _save(records, row["origin"], row["run"], entry)
            if total <= budget:
                return


def dispose(records, home):
    """Retry after interruption. Never turn a collection into a failure."""
    with suppress(OSError, Error):
        removed = []
        for token, in records.db.execute("SELECT token FROM disposal"):
            try:
                _private(home, token).unlink(missing_ok=True)
                removed.append((token,))
            except OSError:
                continue
        if removed:
            records.repeat(lambda: records.db.executemany("DELETE FROM disposal WHERE token = ?", removed),
                           records.edit)


def release(study):
    """Before clean releases successful runs from reuse. A hard link costs no data copy."""
    records = study.records
    logs = set()
    budget = limit(records)
    study.batches.still_ours()
    live = set()
    for row, entry in list(_entries(records)):
        live.update(file["token"] for file in entry["files"].values() if "token" in file)
        logs.add(entry.get("log_copy"))
        if row["run"] is None or records.db.execute("SELECT 1 FROM data WHERE run = ?", (row["run"],)).fetchone():
            continue
        for file in entry["files"].values():
            if "digest" in file and "dropped" not in file and "token" not in file:
                source = study.blobs.path(file["digest"])
                try:
                    file["bytes"] = source.stat().st_size
                    if file["bytes"] > budget:
                        _lost(file, "limit")
                    else:
                        file["token"] = _keep(study.home, source, link=True)
                        file["content"] = file["digest"]
                        live.add(file["token"])
                except FileNotFoundError:
                    _lost(file, "missing")
        _save(records, row["origin"], None, entry)
    # No workers and no other importer can be active when this change commits.
    # A killed worker or a lost import may have written a file without a receipt.
    for path in (study.home / "kept").glob("*"):
        if path.name not in live and re.fullmatch("[0-9a-f]{32}", path.name):
            _discard(records, {"token": path.name})
    trim(records)
    return logs


def dropped(records, keys):
    for row, entry in list(_entries(records, "WHERE run IS NOT NULL")):
        changed = False
        for file in entry["files"].values():
            if file.get("digest") in keys and "dropped" not in file and "token" not in file:
                _lost(file, "drop")
                changed = True
        if changed:
            _save(records, row["origin"], row["run"], entry)


def change(study, budget, remove):
    records = study.records
    if budget is not None:
        if type(budget) is not int or not 0 <= budget < 2**63:
            raise Error("Expected a nonnegative byte limit below 2^63")
        records.db.execute("INSERT OR REPLACE INTO retention VALUES (1, ?)", (budget,))
        trim(records)
    if remove is not None:
        if type(remove) is not int or not 0 < remove < 2**63:
            raise Error("Use a positive run number from history")
        study.batches.state.deleting()
        found = next(_entries(records, "WHERE id = ?", (remove,)), None)
        if not found:
            raise Error(f"No run {remove} in history")
        row, entry = found
        if row["run"] is not None:
            if records.db.execute("SELECT 1 FROM data WHERE run = ?", (row["run"],)).fetchone():
                raise Error("A result still refers to this run. Replace or remove that result first")
            records.db.execute("DELETE FROM operation WHERE id = ?", (row["run"],))
            records._runs.pop(row["run"], None)
        for file in entry["files"].values():
            if "token" in file:
                _discard(records, file)
        records.db.execute("DELETE FROM attempt WHERE id = ?", (remove,))


def _log(study, entry):
    if key := entry.get("log_copy"):
        path = study.logs.path(key)
        return path if path.is_file() else None
    if log := entry["log"]:
        return failures.log(study.home, failures.place(study.home, entry["batch"]), log)


def _path(study, file):
    if "dropped" in file:
        return None
    return _private(study.home, file["token"]) if "token" in file else study.blobs.path(file["digest"])


def matches(entry, name):
    return name in entry["names"] or any(name in outputs for outputs in entry["names"].values())


def report(study, name):
    runs, used = [], 0
    bound = {}
    for data, item in study.records.data.items():
        if item["run"]:
            bound.setdefault(item["run"], []).append(data)
    for row, entry in _entries(study.records):
        if name is not None and not matches(entry, name):
            used += _measure(study.records, entry)
            continue
        for file in entry["files"].values():
            if path := _path(study, file):
                with suppress(OSError):
                    info = path.stat()
                    if stat.S_ISREG(info.st_mode):
                        file.update(path=str(path), bytes=info.st_size)
            file.pop("content", None)
            if file.pop("token", None):
                used += file["bytes"]
        log = _log(study, entry)
        entry.pop("log_copy", None)
        runs.append({**entry, "id": row["id"], "bound": bound.get(row["run"], []),
                     "log": str(log) if log else None})
    return {"runs": runs, "limit": limit(study.records), "used": used}


def transfer(there, here, ids, renamed, copy_log, *, selected, copied):
    """Carry history without putting an extra run or file into the reuse cache.

    Only the usual part/import rules can bring a cached result across. A
    later import can add a binding for the same execution under another name.
    """
    records = here.records
    budget = limit(records)
    pending = {}
    contents = {}
    copies = _Copies()
    copies.index(records)
    for row, entry in _entries(there.records):
        names = {renamed(op): {renamed(name): port for name, port in outputs.items()}
                 for op, outputs in entry["names"].items()
                 if selected is None or op in selected or selected.intersection(outputs)}
        run = ids.get(row["run"])
        if not names and run is None:
            continue
        origin = row["origin"]
        old = next(_entries(records, "WHERE origin = ?", (origin,)), None)
        if old:
            previous, saved = old
            for op, outputs in names.items():
                saved["names"].setdefault(op, {}).update(outputs)
            entry = saved
            if run and not previous["run"]:
                # An earlier part brought the execution only as history.
                for file in entry["files"].values():
                    with suppress(OSError):
                        if "digest" in file and here.blobs.has(file["digest"], sure=True):
                            if "token" in file:
                                _discard(records, file)
                            file.pop("reason", None)
                            file.pop("dropped", None)
            run = previous["run"] or run
        else:
            entry["names"] = names
            entry["sources"] = {p: renamed(name) for p, name in entry["sources"].items()}
            for filename, file in entry["files"].items():
                path = _path(there, file)
                if path is None:
                    continue
                file.pop("token", None)
                if run and "digest" in file:
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        raise OSError("Not a regular file")
                    file["bytes"] = info.st_size
                    if file["bytes"] > budget:
                        _lost(file, "limit")
                    else:
                        key = origin, filename
                        file["token"] = copied.get(key) or secrets.token_hex(16)
                        if "digest" in file:
                            file["content"] = file["digest"]
                        if key not in copied:
                            pending[file["token"]] = key, path
                            if "content" in file:
                                contents[file["token"]] = file["content"]
                except OSError as exc:
                    _lost(file, "missing at transfer" if isinstance(exc, FileNotFoundError) else str(exc))
        if not old or _log(here, entry) is None:
            entry["log_copy"] = copy_log(row, json.loads(row["entry"]))
            entry["log"] = None
        _save(records, origin, run, entry)
    trim(records)
    # A study can have terabytes in reuse that a part takes only as history.
    # Decide what fits before copying a single private file.
    for token, (key, path) in pending.items():
        if not records.db.execute("SELECT 1 FROM disposal WHERE token = ?", (token,)).fetchone():
            try:
                content = contents.get(token)
                if content and copies.link(here.home, content, token):
                    copies.checked.add(_private(here.home, token))
                else:
                    _keep(here.home, path, token=token)
                if content:
                    copies.paths[content] = _private(here.home, token)
                copied[key] = token
            except OSError as exc:
                origin, filename = key
                row, entry = next(_entries(records, "WHERE origin = ?", (origin,)))
                file = entry["files"][filename]
                file.pop("token")
                _lost(file, str(exc))
                _save(records, origin, row["run"], entry)

"""The workflow manager: workers that share a pool of batches.

A batch is a graph of commands. Any number of workers, started here or by
a machine adapter, take commands whose inputs are ready and that fit
their free cores, memory and GPUs. They coordinate only through files, using
the atomic creation of a hard link. No worker opens the study database.

A command runs in a fresh directory that holds only its declared inputs, so it
can run twice without harm. That is what makes recovery simple: if a worker
disappears, another one takes its commands again.
"""

import argparse
import json
import math
import os
import platform
import re
import secrets
import select
import shutil
import signal
import sys
import tempfile
import threading
import time
from collections import defaultdict, deque
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from pathlib import Path

from .. import history, machine
from ..graph.records import exact
from ..store import Blobs, Error, argument, digest, dumps, hash_file
from . import runner

HOLE = re.compile(r"\{([^{}\s]+)\}")  # {input:path}, {input:value}, {output}, ... in a command
BATCH_FORMAT = 14
LEASE = 60  # seconds without a heartbeat before others take over
POLL = 0.5  # seconds between checks for other workers' results and claims
DEAD = ("failed", "blocked", "unfinished")  # an input with this outcome will not come
ATTEMPTS = 3  # starts of one command before a vanishing worker counts as a failure
LOG_TAIL = 4000
_DIGESTS = {}  # realpath -> ((ino, size, mtime_ns, ctime_ns), digest)
_DIGESTS_LOCK = threading.Lock()
THREAD_VARIABLES = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS",
    "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS", "RAYON_NUM_THREADS", "JULIA_NUM_THREADS",
)


def fill(part, words):
    """Replace every ``{name}`` or ``{name:way}`` that has a word."""
    return HOLE.sub(lambda m: words.get(m[1].partition(":")[0], m[0]), part)


def reuse_key(recipe, inputs, ignored):
    """Two commands with the same key produce interchangeable outputs."""
    return digest(dumps([recipe, {p: d for p, d in inputs.items() if p not in ignored}]))


def environment(names):
    """Capture only the toolchain settings the caller explicitly chose."""
    settings = {}
    source = names if isinstance(names, Mapping) else os.environ
    for key in [names] if isinstance(names, str) else names:
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", key):
            raise Error(f"Invalid environment variable name {key!r}")
        if (key in THREAD_VARIABLES or key.startswith("SLURM_")
                or key in {"CUDA_VISIBLE_DEVICES", "PATH", "HOME", "TMPDIR", "LC_ALL"}):
            raise Error(f"The worker or Slurm controls {key}")
        if key not in source:
            raise Error(f"Environment variable {key} is not set")
        value = source[key]
        if not isinstance(value, str) or "\0" in value:
            raise Error(f"Expected a string without null bytes for {key}")
        settings[key] = value
    return settings


def per_node(resources):
    """Each rank needs its own cores. GPU and memory requests already cover the node."""
    return {**resources, "cores": resources["cores"] * resources["ranks"]}


DIMENSIONS = ("cores", "memory", "gpus", "nodes")


def missing(need, capacity):
    return next((k for k in DIMENSIONS if need[k] > capacity[k]), None)


def check_fit(tasks, capacities):
    for task in tasks:
        need = per_node(task["resources"])
        reasons, unavailable = [], []
        for capacity in capacities:
            shortages = []
            for key in DIMENSIONS:
                if need[key] > capacity[key]:
                    unit = "MiB memory" if key == "memory" else key
                    shortages.append(f"needs {need[key]} {unit}, worker has {capacity[key]}")
            if shortages:
                reasons.append(f"kind {capacity.get('kind', 1)} " + ", ".join(shortages))
            elif capacity.get("eligible", True):
                break
            else:
                kind = "GPU" if capacity["gpus"] else "CPU"
                if capacity["job"]:
                    unavailable.append(f"{kind} job {capacity['job']} has left ({capacity['state']})")
                else:
                    unavailable.append(f"{kind} kind {capacity['kind']} is {capacity['state']}")
        else:
            why = ". ".join(dict.fromkeys(unavailable or reasons))
            if unavailable:
                why += (f". Needs {need['nodes']} nodes with {need['cores']} cores, "
                        f"{need['gpus']} gpus and {need['memory']} MiB memory per node")
            raise Error(f"{task['name']} cannot run. {why}. Use praxic submit with suitable workers")


# Batches ----------------------------------------------------------------------


def new_pool(home):
    name = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    return Path(home) / "batches" / name


def create(home, tasks, reuse, *, folder=None, addition=False, capacities=None, awaits=None, on_created=lambda _: None, **extra):
    """Write a new batch. ``tasks`` are in an order that respects dependencies.
    ``awaits`` says for each data item that they need from another batch where that batch makes it.

    The first batch of a pool names its workers. Submitted workers have ``capacities``,
    known in full before the first job. A local run has an ``owner``.
    """
    folder = folder or new_pool(home)
    folder.mkdir(parents=True)
    # A separate try line can itself be interrupted before ownership is recorded.
    try: on_created(folder)  # noqa: E701
    except BaseException:
        # A Ctrl-C can arrive before the launcher learns which folder to clean up.
        with suppress(OSError):
            folder.rmdir()
        raise
    if capacities is not None:
        extra["capacities"] = capacities
        extra.setdefault("machine", {"name": "slurm"})
        extra.setdefault("slurm_steps", True)
    elif not addition:
        extra["owner"] = _identity(home)
    if not addition:
        (folder / "entries").mkdir()
        extra["additions"] = "by attempt"
    for part in ("claims", "results", "workers", "logs", "work", *(["supplies"] if awaits else [])):
        (folder / part).mkdir()
    # A list, because the order matters and JSON objects are written sorted.
    # Raise the format with any new setting, so a worker that would ignore it stops.
    manifest = {"format": BATCH_FORMAT, "commands": tasks, "reuse": reuse, "awaits": awaits or {}, **extra}
    _publish(folder / "manifest.json", manifest)
    return folder


def addition(pool, number, attempt=None):
    """A client that was lost may come back and still clear its folder. So each attempt to add has its own."""
    return pool / "additions" / (attempt or "") / f"{pool.name}.{number}"


def entry(pool, number):
    return pool / "entries" / str(number)


def close_slot(pool, number, record=None):
    """Compete with an addition at exactly the position we saw empty."""
    try:
        return _publish(entry(pool, number), record or {})
    except FileNotFoundError:
        # A conflicting link can be visible on the server while samefile
        # still sees a cached negative lookup. Never leave on that reply.
        return False


def read_slot(pool, number):
    """An empty object closes admission. None means the slot is still open."""
    try:
        record = json.loads(entry(pool, number).read_bytes())
        if not isinstance(record, dict) or ("departed" in record and (
                len(record) != 1 or type(record["departed"]) is not int or record["departed"] < 0)):
            raise Error(f"Invalid entry {number} in pool {pool.name}")
        return record
    except FileNotFoundError:
        return None


def load(batch):
    manifest = json.loads((Path(batch) / "manifest.json").read_text())
    return _manifest(batch, manifest)


class BatchFormatError(Error):
    """An incompatible active batch requires its original reader."""


def _manifest(batch, manifest):
    if not isinstance(manifest, dict):
        raise Error(f"Invalid manifest for {Path(batch).name}")
    if manifest.get("format") != BATCH_FORMAT:
        raise BatchFormatError(f"Praxic reads batches of format {BATCH_FORMAT}, but {Path(batch).name} has "
                    f"{manifest.get('format', 'none')}. Collect it with the version that submitted it")
    from . import supplies

    if "capacities" in manifest:
        machine = manifest.get("machine")
        if (not isinstance(machine, dict) or not isinstance(machine.get("name"), str)
                or (machine["name"] != "slurm" and not isinstance(machine.get("sha256"), str))
                or type(manifest.get("slurm_steps")) is not bool):
            raise Error(f"Invalid machine for {Path(batch).name}")
    try:
        tasks = {t["name"]: t for t in manifest.pop("commands")}
        supplies.check(manifest["awaits"], tasks)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Error(f"Invalid manifest for {Path(batch).name}: {exc!r}") from None
    return {**manifest, "tasks": tasks}


def _result(path, task, reusable):
    """Treat a damaged publication as a problem with this operation only."""
    try:
        result = json.loads(path.read_bytes())
        status = result["status"]
        if "facts" in result:
            facts = result["facts"]
            if not (isinstance(facts, dict) and isinstance(facts["host"], str)
                    and type(facts["returncode"]) is int
                    and isinstance(facts["log_file"], str)
                    and re.fullmatch(r"logs/[0-9]+-[0-9a-f]{16}", facts["log_file"])
                    and all(type(facts[k]) in (int, float) and math.isfinite(facts[k])
                            for k in ("started", "seconds"))
                    and facts["seconds"] >= 0):
                raise ValueError("invalid execution facts")
        if status == "failed":
            if isinstance(result["error"], str) and result["error"] and isinstance(result.get("log", ""), str):
                return result
            raise ValueError("invalid failure")
        outputs = result["outputs"]
        if not (isinstance(outputs, dict) and outputs.keys() == task["outputs"].keys()
                and all(isinstance(d, str) and re.fullmatch("[0-9a-f]{64}", d) for d in outputs.values())):
            raise ValueError("invalid outputs")
        if status == "reused" and reusable.get(result["run"]) == outputs:
            return result
        if status == "ran":
            inputs = result["inputs"]
            if (isinstance(result["facts"], dict) and isinstance(result["finished"], (float, int))
                    and isinstance(inputs, dict) and inputs.keys() == task["inputs"].keys()
                    and all(isinstance(d, str) and re.fullmatch("[0-9a-f]{64}", d.partition("/")[0])
                            for d in inputs.values())):
                return result
        raise ValueError("invalid result fields")
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        return {"status": "failed", "error": f"Damaged results/{path.name}: {exc}"}


def damaged(result):
    return result["status"] == "failed" and result["error"].startswith("Damaged results/")


def match(task, reuse, results):
    """An earlier run that makes this command unnecessary, now that all its inputs are known."""
    if reuse and not task["fresh"]:
        inputs = {port: exact(_key(ref, results), ref["name"]) for port, ref in task["inputs"].items()}
        if known := reuse.get(reuse_key(task["recipe"], inputs, task["ignored"])):
            return {"status": "reused", **known}
    return None


def _key(ref, results):
    """The digest of a stored copy, or of what another command made or a wait got. None if there is none."""
    if "blob" in ref:
        return ref["blob"]
    made = results.get(ref["task"], {})
    return made.get("outputs", {}).get(ref["output"]) if "output" in ref else made.get("digest")


def _confirm_absent(path):
    """Probe only after all possible publishers have ended. Cached misses can lie.

    Exclusive creation must reach the server. A previous probe may have
    died before removing its directory, or two spares may check at once.
    """
    try:
        path.mkdir()
    except FileExistsError:
        if not path.is_dir():
            raise Error(f"Stale listing for {path.parent.name}/{path.name}. Collect again when it is visible") from None
    try:
        path.rmdir()
    except NotADirectoryError:
        raise Error(f"A publication arrived at {path}. Collect again") from None
    except FileNotFoundError:
        pass


def reach(start, links):
    """All that can be reached from ``start``, which counts too. ``links`` gives the next ones."""
    seen, todo = set(start), list(start)
    while todo:
        more = set(links(todo.pop()) or ()) - seen
        seen |= more
        todo += more
    return seen


def results(batch, manifest=None, *, final=False, used=()):
    """{task: result}. A command behind a failed one is reported as blocked.

    Includes what the batch got for its waits, once that is known. Others have ``used`` the
    results of these commands, so they must be there. An error says that they are not visible yet.
    """
    from . import supplies

    manifest = manifest or load(batch)
    tasks = manifest["tasks"]
    reusable = {r["run"]: r["outputs"] for r in manifest["reuse"].values()}
    directory = Path(batch) / "results"
    published = set(os.listdir(directory))
    log = supplies.Log(batch, manifest).read()  # After the listing, because each result came after its inputs.
    used = reach(used, lambda name: _parents(tasks[name]) if name in tasks else ())
    if final or not used.isdisjoint(log.open):
        log.confirm()
    found = dict(log.made)
    unseen = set() if final else set(log.open)
    for index, (name, task) in enumerate(tasks.items()):
        if unseen and not unseen.isdisjoint(_parents(task)):
            # If there is a result, our client hides the entry that it depends on. Take in both later.
            unseen.add(name)
        elif str(index) in published:
            try:
                found[name] = _result(directory / str(index), task, reusable)
                continue
            except (IsADirectoryError, FileNotFoundError):
                pass  # a collector's probe
        if final or name in used:
            try:
                _confirm_absent(directory / str(index))
            except Error:
                if name not in used or not (directory / str(index)).is_file():
                    raise
                found[name] = _result(directory / str(index), task, reusable)  # The question made it visible.
                continue
        for parent in sorted(_parents(task)):
            cause = found.get(parent, {})
            if cause.get("status") in DEAD:
                found[name] = {"status": "blocked", "blocked_by": cause.get("blocked_by", parent)}
                break
    return found


def cancel(batch):
    (Path(batch) / "cancel").touch()


_process = machine.process


def _identity(place=None, pid=None):
    return machine.identity(place, pid)


def _claim_owner(path):
    """Coordination files can be empty after a crash. Results are validated separately."""
    try:
        owner = json.loads(path.read_bytes())
        if isinstance(owner, dict) and isinstance(owner.get("id"), str):
            return owner
    except (FileNotFoundError, ValueError):
        pass
    return {}


def _heartbeat(batch, claim, *, snapshot=False):
    owner = _claim_owner(claim)
    if owner:
        try:
            path = batch / "workers" / owner["id"]
            info = json.loads(path.read_bytes())
            if isinstance(info, dict) and "host" in info and ("beat" in info or "pid" in info):
                # Only a progress hint. Neither failover nor archival can
                # rely on another machine's clock or a cached timestamp.
                if snapshot and not machine.here(info, batch) and (
                    "beat" not in info or time.time() - path.stat().st_mtime >= LEASE
                ):
                    return {}
                return info
        except (FileNotFoundError, ValueError):
            pass
    return {}


def _wait_for_cleanup(pid):
    # Usually the orphaned runner is already exiting. Give it a chance to
    # finish during collection without waiting through a slow MPI shutdown.
    try:
        fd = os.pidfd_open(pid)
    except (AttributeError, OSError):
        return
    try:
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        poll.poll(250)
    finally:
        os.close(fd)


def seen_alive(batch):
    """Say which worker still shows signs of life, or None. An unreadable file must not hide the others."""
    try:
        names = [n for n in os.listdir(batch / "workers") if not n.startswith(".")]
    except OSError:
        names = []
    registered = set()
    for name in names:
        path = batch / "workers" / name
        try:
            info = json.loads(path.read_bytes())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            info = None
        if isinstance(info, dict) and type(info.get("slot")) is int:
            registered.add(f"started-{info['slot']}")
        if not isinstance(info, dict):
            if _fresh(path):
                return f"Cannot read {name}, a worker file from the last {LEASE} s"
        elif info.get("left"):
            continue
        elif not machine.here(info, batch):
            if "beat" in info and _fresh(path):
                return (f"A worker on {info.get('host')} reported within the last {LEASE} s. "
                        f"After a kill, wait {LEASE} seconds")
        elif pid := _seen_here(info):
            return f"Worker or command runner PID {pid} on {info['host']} is still active"
    for marker in batch.glob("started-*"):
        if marker.name not in registered and marker.is_dir() and _fresh(marker):
            return f"A worker claimed {marker.name} within the last {LEASE} s and has not registered yet"
    return None


def _seen_here(worker):
    try:
        if _running(worker):
            return worker["pid"]
        runner = worker.get("runner")
        if runner and _running(runner):
            _wait_for_cleanup(runner["pid"])
            if _running(runner):
                return runner["pid"]
    except (OSError, KeyError, TypeError, ValueError, IndexError):
        pass  # Damaged facts show nothing, so the confirmation counts.
    return None


def _fresh(path):
    """Changed within a lease, by the clock of the shared storage."""
    try:
        changed = path.stat().st_mtime
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        with tempfile.TemporaryFile(prefix=".", dir=path.parent) as probe:
            now = os.fstat(probe.fileno()).st_mtime
    except OSError:
        now = time.time()  # A full disk must not prevent the release.
    return now - changed < LEASE


def _registrations(batch):
    for path in (batch / "workers").iterdir():
        if path.name.startswith("."):
            continue
        try:
            worker = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        except ValueError:
            # Heartbeats are atomically replaced, so an incomplete file
            # is crash debris, never a writer in the middle of an update.
            continue
        if isinstance(worker, dict):
            yield path, worker


def _alive_here(worker, place):
    if not machine.here(worker, place) or worker.get("left"):
        return False
    return _running(worker) is not False or ("runner" in worker and _running(worker["runner"]) is not False)


def _running(worker):
    return machine.running(worker)


def _parents(task):
    return {ref["task"] for ref in task["inputs"].values() if "task" in ref}


def save(path, value):
    temp = path.with_name(f".{path.name}-{secrets.token_hex(4)}")
    with temp.open("w") as target:
        target.write(dumps(value))
        target.flush()
        os.fsync(target.fileno())
    os.replace(temp, path)


def _publish(path, value, *, durable=True):
    """Create a complete file, or return False if somebody else already did."""
    temp = path.parent / f".{secrets.token_hex(8)}"
    try:
        with temp.open("w") as target:
            target.write(dumps(value))
            if durable:
                target.flush()
                os.fsync(target.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            # A network filesystem can lose the reply to a link that succeeded.
            return os.path.samefile(temp, path)
        return True
    finally:
        temp.unlink(missing_ok=True)


# Workers ----------------------------------------------------------------------


class _Stopped(Exception):
    """The worker has to end, which says nothing about the command."""


class _Queue:
    """One immutable plan, with its own dependency and claim namespace."""

    def __init__(self, worker, batch, manifest):
        from . import supplies

        self.worker = worker
        self.batch = batch
        self.reuse = manifest["reuse"]
        self.allowance = history.Allowance(manifest.get("history_limit", history.DEFAULT))
        self.reusable = {r["run"]: r["outputs"] for r in self.reuse.values()}
        self.path = manifest.get("path") or os.defpath
        self.names = list(manifest["tasks"])
        self.tasks = manifest["tasks"]
        self.reservations = {name: per_node(task["resources"]) for name, task in self.tasks.items()}
        self.index = {n: i for i, n in enumerate(self.names)}
        self.results = {}
        self.blocked = set()
        self.ready = defaultdict(deque)
        self.elsewhere = {}  # task -> claim file held by another worker
        self.beats = {}  # other worker -> (heartbeat, when we first saw it)
        self.children = defaultdict(list)
        self.open_parents = {}
        for name, task in self.tasks.items():
            parents = _parents(task)
            self.open_parents[name] = len(parents)
            for parent in parents:
                self.children[parent].append(name)
            if not parents:
                self._enqueue(name)
        # Operations of other batches. Their outcome arrives like the result of a command here.
        self.supplies = supplies.Log(batch, manifest)
        self.waits = set(self.supplies.at)
        self.supplied = 0
        self.digests = {}
        self.lock = threading.Lock()

    @property
    def unfinished(self):
        return len(self.results) - self.supplied + len(self.blocked) < len(self.tasks)

    def _enqueue(self, name):
        # If one request cannot fit now, neither can the rest of its queue.
        need = self.reservations[name]
        key = (need["seconds"], need["nodes"], need["gpus"], need["cores"], need["memory"])
        self.ready[key].append(name)
        self.worker._wake.set()  # A synchronous result can open a new queue during dispatch.

    # Shared state

    def _refresh(self):
        """Take in results that other workers published."""
        for entry in os.scandir(self.batch / "results"):
            if entry.name.isdigit() and self.names[int(entry.name)] not in self.results:
                task = self.tasks[self.names[int(entry.name)]]
                try:
                    result = _result(Path(entry.path), task, self.reusable)
                except (IsADirectoryError, FileNotFoundError):
                    continue  # another worker probing a lost supplier
                self._accept(self.names[int(entry.name)], result)
        if self.waits:
            from .supplies import settle

            try:
                settle(self.supplies, self.worker.suppliers)
            except (OSError, ValueError, KeyError, TypeError):
                pass  # delayed files or a full disk
            for name in self.waits & self.supplies.made.keys():
                self.waits.remove(name)
                self.supplied += 1
                self._accept(name, self.supplies.made[name])

    def _accept(self, name, result):
        if name in self.results:
            return
        self.results[name] = result
        self.elsewhere.pop(name, None)
        if result["status"] in DEAD:
            todo = [name]
            while todo:
                for child in self.children[todo.pop()]:
                    if child not in self.blocked:
                        self.blocked.add(child)
                        todo.append(child)
            return
        for child in self.children[name]:
            self.open_parents[child] -= 1
            if not self.open_parents[child] and child not in self.blocked:
                self._enqueue(child)

    def _finish(self, name, result):
        """The first result of a command counts, whoever ran it."""
        path = self.batch / "results" / str(self.index[name])
        result = {**result, "finished": time.time()}
        while True:
            try:
                if _publish(path, result):
                    return result
                return _result(path, self.tasks[name], self.reusable)
            except IsADirectoryError:
                # A probe raced publication or died. Only empty probe
                # directories can occupy this name. Never unlink a file.
                try:
                    path.rmdir()
                except (FileNotFoundError, NotADirectoryError):
                    pass
            except FileNotFoundError:
                if not path.parent.is_dir():
                    raise

    def _attempt(self, name):
        """Next claim number, or None while a peer owns the command."""
        number = self.index[name]
        attempt = 0
        while (self.batch / "claims" / f"{number}.{attempt}").exists():
            attempt += 1
        if attempt:
            last = self.batch / "claims" / f"{number}.{attempt - 1}"
            if self._claimed(last):
                self.elsewhere[name] = last
                return None
        return attempt

    def _claim(self, name):
        """Take a command. False if another live worker has it."""
        number = self.index[name]
        attempt = self._attempt(name)
        if attempt is None:
            return False
        path = self.batch / "claims" / f"{number}.{attempt}"
        if attempt:
            # Its owner may have published and left since our last scan.
            result = self.batch / "results" / str(number)
            try:
                self._accept(name, _result(result, self.tasks[name], self.reusable))
                return False
            except (IsADirectoryError, FileNotFoundError):
                pass  # an absence probe is not a result
            lost = sum(not self._released(path.with_name(f"{number}.{i}")) for i in range(attempt))
            if lost >= ATTEMPTS:
                error = f"Its worker disappeared {lost} times, perhaps for lack of memory"
                self._accept(name, self._finish(name, {"status": "failed", "error": error}))
                return False
        # A claim is transient like the heartbeat. Results still get fsync.
        if _publish(path, self.worker.me, durable=False):
            return True
        self.elsewhere[name] = path
        return False

    def _released(self, path):
        return _heartbeat(self.worker.batch, path).get("left", False)

    def _claimed(self, path):
        """Give an unreadable claim or heartbeat a full lease to recover."""
        info = _heartbeat(self.worker.batch, path)
        if info.get("left"):
            return False
        if machine.here(info, self.worker.batch):
            return _alive_here(info, self.worker.batch)
        worker = info.get("id", path)
        beat, since = self.beats.get(worker, (None, None))
        if since is None or beat != info.get("beat"):
            self.beats[worker] = info.get("beat"), time.monotonic()
            return True
        return time.monotonic() - since < LEASE

    def _dispatch(self, pool, running, cpus, gpus, memory, *, gpu_pass=None):
        """Start ready work and return the resources still free on this worker."""
        # Try long and large requests first. Never hold a free slot for them.
        groups = sorted(self.ready.items(), reverse=True)
        if self.worker.mixed and gpus:
            groups.sort(key=lambda group: -group[0][2])
        for key, queue in groups:
            if gpu_pass is not None and bool(key[2]) != gpu_pass:
                continue
            if not cpus or self.worker.stop:
                break
            while queue and cpus and not self.worker.stop:
                name = queue[0]
                if name in self.results:
                    queue.popleft()
                    continue
                need = self.reservations[name]
                if problem := self.worker._unfit(need):
                    # A match consumes no execution resources.
                    match = self._match(name)
                    if not match and self.worker.slot is not None:
                        queue.popleft()
                        continue
                    result = match or {"status": "failed", "error": problem}
                    self._accept(name, self._finish(name, result))
                    queue.popleft()
                    continue
                if not need["gpus"] and any(not missing(need, peer) for peer in self.worker.cpu_alternatives):
                    break
                whole = need["nodes"] > 1
                if (
                    need["cores"] > len(cpus)
                    or need["gpus"] > len(gpus)
                    or need["memory"] > memory
                    or (whole and running)
                ):
                    if self.worker.mixed and 0 < need["gpus"] <= len(gpus):
                        if match := self._match(name):
                            queue.popleft()
                            self._accept(name, self._finish(name, match))
                            continue
                        if self._attempt(name) is None:
                            queue.popleft()
                            continue
                        # Drain only CPU work another live kind can take.
                        self.worker.cpu_alternatives = [
                            self.worker.capacities[i] for i in self.worker._present()
                            if self.worker.capacities[i]["kind"] != self.worker.capacity["kind"]
                        ]
                    break
                with ExitStack() as held:
                    devices, locks = runner.reserve(gpus, need["gpus"], self.worker.slurm, held)
                    if len(devices) < need["gpus"]:
                        # A cached result needs no device, even while all are busy.
                        if match := self._match(name):
                            queue.popleft()
                            self._accept(name, self._finish(name, match))
                            continue
                        break
                    queue.popleft()
                    if not self._claim(name):
                        continue
                    count = len(cpus) if whole else need["cores"]
                    used, cpus = cpus[:count], cpus[count:]
                    gpus = [d for d in gpus if d not in devices]
                    memory -= need["memory"]
                    future = pool.submit(self._run, name, used, devices, locks)
                    owned = held.pop_all()
                    future.add_done_callback(lambda _, owned=owned: owned.close())
                    future.add_done_callback(lambda _: self.worker._wake.set())
                running[future] = self, name, used, devices, need["memory"]
            if not queue:
                del self.ready[key]
        return cpus, gpus, memory

    def _abandoned(self, name):
        return not self._claimed(self.elsewhere[name])

    # One command

    def _inputs(self, task):
        return {
            port: exact(_key(ref, self.results), ref["name"]) for port, ref in task["inputs"].items()
        }

    def _match(self, name):
        return match(self.tasks[name], self.reuse, self.results)

    def _run(self, name, cpus, devices, locks):
        task = self.tasks[name]
        if match := self._match(name):
            return self._finish(name, match)
        inputs = self._inputs(task)
        # Ranks on other nodes need the directory too.
        shared = self.batch / "work" if task["resources"]["nodes"] > 1 else None
        folder = None
        try:
            folder = Path(tempfile.mkdtemp(prefix="praxic-", dir=shared))
            staged = {}
            result = {}
            try:
                result = self._execute(name, task, inputs, folder, cpus, devices, locks, staged)
            finally:
                # The worker may stop without publishing, or lose to a spare.
                # Leave a receipt with its own log in that case too.
                with suppress(OSError, Error):
                    files = history.preserve(self.worker.home, folder, staged, task, result, self.allowance)
                    if files:
                        result["files"] = files
                        save(self.batch / "work" / f"{self.index[name]}-{self.worker.id}", files)
            if result["status"] == "failed":
                return result  # The scheduler gives a concurrent stop time to arrive.
            return self._finish(name, result)
        except (OSError, Error) as exc:
            return self._finish(name, {"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if folder is not None:
                runner.cleanup(folder)

    def _key(self, ref):
        """The digest of an input whose stored copy is there. Shared storage can show it later than the result."""
        key, until = _key(ref, self.results), time.monotonic() + LEASE / 4
        while not self.worker.blobs.has(key) and time.monotonic() < until:
            if self.worker.stop:
                raise _Stopped
            time.sleep(min(POLL, LEASE / 4))
        return key

    def _execute(self, name, task, inputs, folder, cpus, devices, locks, staged):
        for target, ref in task["stage"].items():
            key = self._key(ref)
            path = folder / target
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.worker.blobs.path(key), path)
            if target == task["program"]:
                path.chmod(0o755)
            staged[target] = history.stamp(path), key
            if hash_file(path) != key:
                raise Error(f"The stored copy of {target} is damaged")
        for target in task["outputs"].values():
            (folder / target).parent.mkdir(parents=True, exist_ok=True)
        # Only now are all values known. Some are the results of other commands.
        words = {p: argument(self.worker.blobs.read(self._key(ref)), ref["name"])
                 for p, ref in task["values"].items()}
        program = task["program"]
        argv = [fill(part, {**task["names"], **words}) for part in task["argv"]]
        if program in task["stage"]:
            program = str(folder / program)
        argv[0] = program
        checksum = self._program_digest(program)
        need = task["resources"]
        cores = need["cores"]
        environment = {
            **task.get("env", {}),
            "PATH": self._path(program),
            "HOME": os.environ.get("HOME", "/"),
            "TMPDIR": str(folder),
            "LC_ALL": "C.UTF-8",
            "CUDA_VISIBLE_DEVICES": ",".join(devices) or "-1",
            **dict.fromkeys(THREAD_VARIABLES, str(cores)),
        }
        if need["ranks"] > 1 and not self.worker.slurm and self.worker.nodes == 1:
            # MPI launchers can reset affinity. Reapply the reservation inside each rank.
            # Open MPI counts physical cores by default, even when the
            # operation can use more logical CPUs inside its reservation.
            environment.setdefault("PRTE_MCA_rmaps_default_mapping_policy", ":oversubscribe")
            environment.setdefault("OMPI_MCA_rmaps_base_oversubscribe", "1")
            argv = ["mpiexec", "-n", str(need["ranks"]), "taskset", "-c",
                    ",".join(map(str, cpus)), *argv]
        elif need["nodes"] > 1 or need["ranks"] > 1:
            environment |= {k: v for k, v in os.environ.items() if k.startswith("SLURM_")}
            argv = [
                shutil.which("srun") or "srun", f"--nodes={need['nodes']}", f"--ntasks={need['nodes'] * need['ranks']}",
                f"--ntasks-per-node={need['ranks']}", f"--cpus-per-task={cores}", *argv,
            ]
        log = self.batch / "logs" / f"{self.index[name]}-{self.worker.id}"
        outcome = runner.execute(
            self.worker.control, argv=argv, folder=str(folder), env=environment,
            locks=locks,
            cpus=cpus, log=str(log), seconds=need["seconds"], launcher=argv[0] != program,
        )
        if outcome.get("stopped"):
            raise _Stopped
        code = outcome["returncode"]
        problem = None
        if outcome.get("late"):
            problem = f"Still running after its limit of {need['seconds']} seconds"
        elif code < 0:
            problem = f"Killed by signal {-code}"
            if code == -signal.SIGKILL:
                problem += ", often for lack of memory"
        elif code:
            problem = f"Exit status {code}"
        else:
            for port, target in task["outputs"].items():
                if not (folder / target).is_file():
                    problem = f"Missing output {port!r}. Expected file {target!r}"
                    break
        if problem and self.worker.stop:
            raise _Stopped
        if self.worker.slurm or not self.worker.machine:
            partition = os.environ.get("SLURM_JOB_PARTITION")
            job_id = os.environ.get("SLURM_JOB_ID")
        else:
            partition = os.environ.get("PRAXIC_JOB_PARTITION")
            job_id = None
        facts = {
            **({"env": {k: environment[k] for k in task["env"]}} if task.get("env") else {}),
            "host": platform.node(),
            **({"machine": self.worker.machine, "pool": self.worker.batch.name, "slot": self.worker.slot}
               if self.worker.machine else {}),
            "returncode": code,
            "log_file": str(log.relative_to(self.batch)),
            "ranks": need["ranks"],
            "cpu": _cpu_model(),
            "cores": cores,
            "program": {"path": task["program"], "digest": checksum},
            "system": f"{platform.system()} {platform.release()}",
            "started": outcome["started"],
            "seconds": outcome["seconds"],
            "cpus": cpus,
            # A launcher cannot report the peak memory of all ranks.
            **({"max_process_rss_mib": outcome["peak"]} if argv[0] == program else {}),
            **({"gpus": devices} if devices else {}),
            **({"partition": partition} if partition else {}),
            **({"job_id": job_id} if job_id else {}),
            **({"nodes": need["nodes"]} if need["nodes"] > 1 else {}),
        }
        if not problem:
            try:
                made = {p: self.worker.blobs.put_file(folder / f) for p, f in task["outputs"].items()}
            except (OSError, Error) as exc:
                problem = f"{type(exc).__name__}: {exc}"
        if problem:
            with log.open("rb") as source:
                source.seek(max(0, log.stat().st_size - LOG_TAIL))
                tail = source.read().decode(errors="replace")
            return {"status": "failed", "error": problem, "log": tail, "facts": {**facts, "argv": argv}}
        # Record the final arguments, including staged paths, values and any MPI launcher.
        return {"status": "ran", "inputs": inputs, "outputs": made, "facts": {**facts, "argv": argv}}

    def _path(self, program):
        """The search path of whoever started the batch, so ``sh`` finds the same programs."""
        folder = os.path.dirname(program)
        return self.path if folder in self.path.split(":") else f"{folder}:{self.path}"

    def _program_digest(self, path):
        real = os.path.realpath(path)
        with self.lock:
            if real in self.digests:
                return self.digests[real]
        try:
            stat = os.stat(real)
        except OSError:
            stat = None
        stamp = stat and (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if stamp is not None:
            with _DIGESTS_LOCK:
                cached = _DIGESTS.get(real)
                if cached and cached[0] == stamp:
                    with self.lock:
                        self.digests[real] = cached[1]
                    return cached[1]
        now = time.time()
        value = hash_file(real)
        if stat is not None and now - stat.st_mtime > 2 and now - stat.st_ctime > 2:
            with _DIGESTS_LOCK:
                _DIGESTS[real] = (stamp, value)
        with self.lock:
            self.digests[real] = value
        return value


def check_launcher(cores, memory):
    """Check the limits before a local run reserves anything, and again where a worker starts."""
    allowed = sorted(os.sched_getaffinity(0))
    if cores is not None and (type(cores) is not int or not 1 <= cores <= len(allowed)):
        raise Error(f"Asked for {cores} cores. Choose a whole number from 1 to {len(allowed)}")
    if memory is not None and (type(memory) is not int or memory < 0):
        raise Error("Worker memory must be a nonnegative whole number of MiB")
    return allowed


class Worker(_Queue):
    def __init__(self, batch, *, cores=None, memory=None, gpus=None, nodes=1, walltime=None, slot=None):
        from . import machines, supplies

        self.batch = Path(batch)
        self.home = self.batch.parent.parent
        self.blobs = Blobs(self.home / "blobs")
        manifest = load(batch)
        allowed = check_launcher(cores, memory)
        step = cores or 1
        shift = (os.getpid() * step) % len(allowed)
        ordered = allowed[shift:] + allowed[:shift]
        self.cpus = ordered[:cores]
        self._cpu_order = {c: i for i, c in enumerate(self.cpus)}
        self.memory = memory or _physical_memory()
        visible = []
        for device in os.environ.get("CUDA_VISIBLE_DEVICES", "").split(","):
            device = device.strip()
            if not device or device == "-1" or device in visible:
                break
            visible.append(device)
        self.machine = manifest.get("machine")
        self.slurm = manifest.get("slurm_steps", "SLURM_JOB_ID" in os.environ)
        self.local_gpus = gpus is None
        if gpus is not None and "CUDA_VISIBLE_DEVICES" not in os.environ:
            visible = [str(i) for i in range(gpus)]
        self.gpus = visible[:gpus]
        self.nodes = nodes
        self.total = {"cores": len(self.cpus), "memory": self.memory, "gpus": len(self.gpus)}
        self.deadline = None if walltime is None else time.monotonic() + walltime
        self.id = secrets.token_hex(8)
        self.me = {"id": self.id, **_identity(self.batch)}
        self.gone = set()  # only ordered departures are irrevocable
        self.observed = {}
        self.cpu_alternatives = ()
        self.slot = slot
        if slot is not None:
            self.capacities = manifest["capacities"]
            self.capacity = self.capacities[slot]
            self.me["slot"] = slot
            if len(self.gpus) < self.capacity["gpus"]:
                raise Error(f"Expected {self.capacity['gpus']} GPUs, saw {len(self.gpus)}")
            self.gpus = self.gpus[:self.capacity["gpus"]]
            self.total["gpus"] = len(self.gpus)
            if key := missing(self.capacity, {**self.total, "nodes": nodes}):
                raise Error(f"Worker has fewer {key} than requested")
        self.mixed = slot is not None and self.capacities[-1]["kind"] > 1
        self.crew = supplies.Crew(self.batch.name, departed=self.gone, slot=slot)
        self.suppliers = supplies.Suppliers(self.home, ask=machines.poll, own=self.crew)
        self.stop = False
        self._wake = threading.Event()
        self._stop_pipe = None
        super().__init__(self, self.batch, manifest)
        self.idle_seconds = manifest.get("idle_seconds", 0)
        self.closed = False
        self.next_slot = 1
        self.queues = [self]

    def _receive(self):
        while not self.closed:
            record = read_slot(self.batch, self.next_slot)
            if record is None:
                return
            if not record:
                self.closed = True
                return
            if "departed" in record:
                self.gone.add(record["departed"])
                self.next_slot += 1
                continue
            folder = addition(self.batch, self.next_slot, record.get("attempt"))
            # A network client may see the link before the directory.
            if not (folder / "results").is_dir():
                return
            self.queues.append(_Queue(self, folder, _manifest(folder, record)))
            self.next_slot += 1

    def _present(self):
        now = time.monotonic()
        active = set()
        for _, info in _registrations(self.batch):
            slot = info.get("slot")
            if slot is None or info.get("left") or slot in self.gone:
                continue
            if machine.here(info, self.batch):
                if _alive_here(info, self.batch):
                    active.add(slot)
                continue
            identity = info["id"]
            if identity not in self.observed or self.observed[identity][0] != info.get("beat"):
                self.observed[identity] = info.get("beat"), now
            if now - self.observed[identity][1] < 3 * LEASE:
                active.add(slot)
        return active

    def _suppliers(self):
        """The sizes of all workers here that can still take work. A missing one can still start."""
        self.suppliers.look({self.batch.name: self.batch})
        return self.capacities if self.crew.sizes is None else self.crew.sizes

    def _cpu_covered(self):
        """Yield an expensive GPU job only to registered CPU workers."""
        if not self.mixed or self.idle_seconds or not self.gpus:
            return False
        remaining = []
        for queue in self.queues:
            for name, need in queue.reservations.items():
                if name in queue.results or name in queue.blocked:
                    continue
                if need["gpus"]:
                    return False
                remaining.append(need)
        if not remaining:
            return False
        cpus = [self.capacities[i] for i in self._present() if not self.capacities[i]["gpus"]]
        return all(any(not missing(need, cpu) for cpu in cpus) for need in remaining)

    def _needed(self):
        """Keep spares and downstream workers, including behind a queued parent."""
        if not self.mixed:
            return bool(self.queues)
        suppliers = None
        for queue in self.queues:
            if not self.idle_seconds and not any(n not in queue.results and n not in queue.blocked and
                       not missing(need, self.capacity) for n, need in queue.reservations.items()):
                # A synchronous reuse may have unlocked another ready match.
                if queue.ready:
                    return True
                continue
            stalled = set()
            for name, need in queue.reservations.items():  # parents first
                if name in queue.results or name in queue.blocked:
                    continue
                if stalled and stalled.intersection(_parents(queue.tasks[name])):
                    stalled.add(name)
                    continue
                if not missing(need, self.capacity):
                    return True
                if queue.open_parents[name]:
                    continue
                if queue._match(name):
                    return True  # a synchronous reuse just unlocked this command
                if suppliers is None:
                    suppliers = self._suppliers()
                if any(not missing(need, size) for size in suppliers):
                    if self.idle_seconds and not self.closed:
                        return True
                    continue
                try:
                    _confirm_absent(queue.batch / "results" / str(queue.index[name]))
                except Error:
                    return True  # a publication is still on its way
                stalled.add(name)
        return False

    def _beat(self, count, **extra):
        path = self.batch / "workers" / self.id
        temp = path.with_name(f".{self.id}")
        temp.write_text(dumps({**self.me, "beat": count, **extra}))
        os.replace(temp, path)

    # The main loop

    def halt(self):
        self.stop = True
        if pipe := self._stop_pipe:
            try:
                os.write(pipe[1], b"x")
            except OSError:
                pass

    def work(self, *, start_until=None):
        beat, last_poll = 1, 0.0
        poll = min(POLL, LEASE / 4)
        idle_until = None
        lost = False
        failures = deque()
        running = {}  # future -> (queue, name, cpus, gpus, memory)
        cpus, gpus, memory = list(self.cpus), list(self.gpus), self.memory
        r_fd, w_fd = os.pipe()
        os.set_blocking(r_fd, False)
        os.set_blocking(w_fd, False)
        self._stop_pipe = (r_fd, w_fd)
        if self.stop:
            try:
                os.write(w_fd, b"x")
            except OSError:
                pass
        try:
            with (runner.start(r_fd, len(cpus)) as (self.control, pid),
                  ThreadPoolExecutor(max_workers=len(cpus)) as pool):
                self.me["runner"] = _identity(self.batch, pid)
                _at_start(start_until, self._beat, beat)
                last_beat = time.monotonic()

                def heartbeat(now):
                    nonlocal beat, last_beat
                    if now - last_beat > LEASE / 4:
                        beat, last_beat = beat + 1, now
                        self._beat(beat)

                def ask(*args, poll_machine=self.suppliers.ask, **options):
                    # A waiting worker can poll several supplier machines in succession.
                    heartbeat(time.monotonic())
                    return poll_machine(*args, **options)

                self.suppliers.ask = ask
                try:
                    while True:
                        now = time.monotonic()
                        heartbeat(now)
                        if self.deadline and now > self.deadline or (self.batch / "cancel").exists():
                            self.halt()
                        if now - last_poll > poll:
                            last_poll = now
                            self._receive()
                            for queue in self.queues:
                                queue._refresh()
                                for name in [n for n in queue.elsewhere if queue._abandoned(n)]:
                                    del queue.elsewhere[name]
                                    queue._enqueue(name)
                        for future in [f for f in running if f.done()]:
                            queue, name, used, devices, amount = running.pop(future)
                            cpus = sorted(cpus + used, key=self._cpu_order.__getitem__)
                            gpus = gpus + devices
                            memory += amount
                            try:
                                result = future.result()
                                if "finished" in result:
                                    queue._accept(name, result)
                                else:
                                    # A job signal may reach the command before Python
                                    # handles it here. Release resources while waiting.
                                    failures.append((time.monotonic() + 0.1, queue, name, result))
                            except runner.Lost:
                                self.halt()
                                if not lost:
                                    lost = True
                                    print(f"Lost command runner {pid} on {self.me['host']}. "
                                          "Stopping worker and releasing unfinished work.", file=sys.stderr)
                            except _Stopped:
                                pass  # Keep the attempt. The final heartbeat releases it.
                        while failures and failures[0][0] <= time.monotonic() and not self.stop:
                            _, queue, name, result = failures.popleft()
                            queue._accept(name, queue._finish(name, result))
                        if self.stop:
                            if not running:
                                return
                        else:
                            # Rotate after the last batch to take resources,
                            # including when memory or GPUs fill before CPUs.
                            turn = 0
                            self.cpu_alternatives = ()
                            covered = self._cpu_covered()
                            passes = (True, False) if self.mixed and gpus else (None,)
                            for gpu_pass in passes:
                                if covered:
                                    break
                                for i, queue in enumerate(self.queues):
                                    if not cpus:
                                        break
                                    before = len(running)
                                    cpus, gpus, memory = queue._dispatch(
                                        pool, running, cpus, gpus, memory, gpu_pass=gpu_pass)
                                    if len(running) > before:
                                        turn = i + 1
                            if 0 < turn < len(self.queues):
                                self.queues = self.queues[turn:] + self.queues[:turn]
                            self.queues = [q for q in self.queues if q.unfinished]
                            if running or failures or (not covered and self._needed()):
                                idle_until = None
                            elif self.closed:
                                return
                            else:
                                if idle_until is None:
                                    idle_until = time.monotonic() + self.idle_seconds
                                if time.monotonic() >= idle_until:
                                    if self.mixed and not self.idle_seconds and len(self.gone) < len(self.capacities) - 1:
                                        if close_slot(self.batch, self.next_slot, {"departed": self.slot}):
                                            return
                                    elif close_slot(self.batch, self.next_slot):
                                        return
                                    # An addition or close won. Poll again even
                                    # if our client still caches a missing entry.
                                    self._receive()
                                    if self.closed or self.queues:
                                        last_poll = 0
                                    idle_until = time.monotonic() + poll
                        # A spare is the only recovery path if a long command loses
                        # its worker. Stay until completion, cancellation or walltime.
                        delay = last_poll + poll - time.monotonic()
                        if idle_until is not None and idle_until > time.monotonic():
                            delay = min(delay, idle_until - time.monotonic())
                        if failures and not self.stop:
                            delay = min(delay, failures[0][0] - time.monotonic())
                        if self.deadline and not self.stop:
                            delay = min(delay, self.deadline - time.monotonic())
                        self._wake.wait(max(0, delay))
                        self._wake.clear()
                except BaseException:
                    self.halt()
                    raise
                finally:
                    for future in running:
                        future.exception()  # Never release a claim before its command stops.
                    reason = "walltime" if self.deadline and time.monotonic() >= self.deadline else (
                        "interrupted" if self.stop else "finished")
                    self._beat(beat + 1, left=True, reason=reason)
        finally:
            self._stop_pipe = None
            os.close(r_fd)
            os.close(w_fd)

    def _unfit(self, need):
        if self.slot is not None:
            return missing(need, self.capacity)
        if need["nodes"] > self.nodes:
            return f"Needs {need['nodes']} nodes, but the worker has {self.nodes}. Submit it to Slurm"
        for key, have in self.total.items():
            if need[key] > have:
                if key == "gpus" and self.local_gpus:
                    return (f"Needs {need[key]} GPU(s), but the worker has {have}. "
                            "Offer available devices with CUDA_VISIBLE_DEVICES, for example "
                            "CUDA_VISIBLE_DEVICES=0 praxic run RESULT")
                return f"Needs {need[key]} {key}, but the worker has {have}"
        return None


def _cpu_model():
    try:
        with open("/proc/cpuinfo") as source:
            for line in source:
                if line.startswith("model name"):
                    return line.partition(":")[2].strip()
    except OSError:
        pass
    return platform.machine()


def _physical_memory():
    """In MiB."""
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 20


def work(batch, *, announce=None, **options):
    worker = Worker(batch, **options)
    if worker.slot is None:
        # What an addition can count on in this run.
        _publish(worker.batch / "capacity.json", {**worker.total, "nodes": worker.nodes})
    if announce and (worker.idle_seconds or worker.waits):
        announce(worker.batch.name, worker.idle_seconds,
                 {at["operation"]: at["batch"] for at in worker.supplies.at.values() if "batch" in at})
    worker.work()


def _at_start(until, action, *args, **kwargs):
    """Wait for required files to become visible, without replaying earlier steps."""
    while True:
        try:
            return action(*args, **kwargs)
        except FileNotFoundError as exc:
            if until is None:
                raise
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise SystemExit(f"Cannot start worker. Required path still unavailable: {exc}") from None
            time.sleep(min(POLL, remaining))


def start_prevented(batch, slot):
    """Only Praxic's own complete marker proves that a worker cannot start."""
    path = batch / f"started-{slot}"
    try:
        return path.is_file() and json.loads(path.read_bytes()) == {"closed": True}
    except (OSError, ValueError):
        return False


def prevent_start(batch, slot):
    """Race the worker's mkdir. A stale lookup after a conflicting link proves nothing."""
    try:
        return _publish(batch / f"started-{slot}", {"closed": True}) or start_prevented(batch, slot)
    except FileNotFoundError:
        return False


def _claim_slot(batch, slot, until):
    """Only the winner can register a worker, even a failed startup."""
    try:
        # The mkdir utility can report success to multiple racers.
        _at_start(until, os.mkdir, batch / f"started-{slot}")
    except FileExistsError:
        raise SystemExit(f"Worker slot {slot + 1} of pool {batch.name} already started or closed") from None
    except OSError as exc:
        raise SystemExit(f"Cannot claim worker slot {slot + 1} of pool {batch.name}: {exc}") from None


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description="Work on a batch until nothing is left.")
    parser.add_argument("batch", type=Path)
    for name in ("cores", "memory", "gpus", "nodes", "walltime"):
        parser.add_argument(f"--{name}", type=int, default=1 if name == "nodes" else None)
    parser.add_argument("--slot", type=int, help="the one start that a job may make")
    options = vars(parser.parse_args())
    batch = options.pop("batch")
    number = options["slot"]
    start = time.monotonic()
    limit = options["walltime"]
    until = None if number is None else start + (5 if limit is None else min(5, limit))
    if number is not None:
        _claim_slot(batch, number, until)
    try:
        worker = _at_start(until, Worker, batch, **options)
    except Error as exc:
        if number is not None:
            identity = secrets.token_hex(8)
            _at_start(until, _publish, batch / "workers" / identity, {
                **_identity(batch), "id": identity, "slot": number, "left": True,
                "reason": f"Cannot start worker. {exc}",
            })
        raise SystemExit(str(exc)) from None
    if limit is not None:
        worker.deadline = start + limit
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1, signal.SIGHUP):
        signal.signal(number, lambda *_: worker.halt())
    worker.work(start_until=until)


if __name__ == "__main__":
    main()

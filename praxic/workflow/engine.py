"""The workflow manager: workers that share one batch directory.

A batch is a graph of commands. Any number of workers, started here or by
Slurm on other machines, take commands whose inputs are ready and that fit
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
import subprocess
import tempfile
import threading
import time
from collections import defaultdict, deque
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..graph.records import exact
from ..store import Blobs, Error, argument, digest, dumps, hash_file

HOLE = re.compile(r"\{([^{}\s]+)\}")  # {input:path}, {input:value}, {output}, ... in a command
BATCH_FORMAT = 3
LEASE = 60  # seconds without a heartbeat before others take over
POLL = 0.5  # seconds between checks for other workers' results and claims
IDLE = 120  # seconds a spare worker waits for commands that others may release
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


# Batches ----------------------------------------------------------------------


def create(home, tasks, reuse, **extra):
    """Write a new batch. ``tasks`` are in an order that respects dependencies."""
    name = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    folder = Path(home) / "batches" / name
    for part in ("claims", "results", "workers", "logs", "work"):
        (folder / part).mkdir(parents=True)
    # A list, because the order matters and JSON objects are written sorted.
    # Raise the format with any new setting, so a worker that would ignore it stops.
    manifest = {"format": BATCH_FORMAT, "commands": tasks, "reuse": reuse, **extra}
    _publish(folder / "manifest.json", manifest)
    return folder


def batches(home):
    return sorted(p.parent for p in (Path(home) / "batches").glob("*/manifest.json"))


def load(batch):
    manifest = json.loads((Path(batch) / "manifest.json").read_text())
    if manifest.get("format") != BATCH_FORMAT:
        raise Error(f"Praxic reads batches of format {BATCH_FORMAT}, but {Path(batch).name} has "
                    f"{manifest.get('format', 'none')}. Collect it with the version that submitted it")
    tasks = manifest.pop("commands")
    return {**manifest, "tasks": {t["name"]: t for t in tasks}}


def _result(path, task, reusable):
    """Treat a damaged publication as a problem with this operation only."""
    try:
        result = json.loads(path.read_bytes())
        status = result["status"]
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
    except (ValueError, KeyError, TypeError) as exc:
        return {"status": "failed", "error": f"Damaged results/{path.name}: {exc}"}


def _confirm_absent(path):
    """Only after Slurm workers have ended. A cached negative lookup can lie.

    Creating a directory at this name must reach the server and cannot
    replace a publication. Only the collector ever creates directories
    here. A previous collector may have died before removing its probe.
    """
    try:
        path.mkdir()
    except FileExistsError:
        if not path.is_dir():
            raise Error(f"Stale listing for results/{path.name}. Collect again when it is visible") from None
    path.rmdir()


def results(batch, manifest=None, *, final=False):
    """{task: result}. A command behind a failed one is reported as blocked."""
    manifest = manifest or load(batch)
    tasks = manifest["tasks"]
    reusable = {r["run"]: r["outputs"] for r in manifest["reuse"].values()}
    directory = Path(batch) / "results"
    published = set(os.listdir(directory))
    found = {}
    for index, (name, task) in enumerate(tasks.items()):
        if str(index) in published:
            try:
                found[name] = _result(directory / str(index), task, reusable)
                continue
            except IsADirectoryError:
                pass  # a collector's probe
        if final:
            _confirm_absent(directory / str(index))
        if any(found.get(p, {}).get("status") in ("failed", "blocked") for p in _parents(task)):
            found[name] = {"status": "blocked"}
    return found


def cancel(batch):
    (Path(batch) / "cancel").touch()


def _process(pid):
    # Linux proc(5) fields 3 and 22. The command in parentheses can contain
    # spaces and closing parentheses. Start time is in ticks since boot.
    fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
    return fields[0], int(fields[19])


def _identity():
    pid = os.getpid()
    return {"host": platform.node(), "pid": pid, "start_ticks": _process(pid)[1]}


def register_launcher(batch):
    """Keep a local batch live from creation through the last import, even between beats."""
    path = Path(batch) / "workers" / "launcher"
    _publish(path, _identity())
    return path


def busy(batch):
    """Is a worker of this machine still active? Slurm knows about the others."""
    for path in (Path(batch) / "workers").iterdir():
        if path.name.startswith("."):
            continue
        try:
            worker = json.loads(path.read_text())
        except FileNotFoundError:
            continue  # the launcher can leave during a read-only status poll
        if _alive_here(worker):
            return True
    return False


def _alive_here(worker):
    if worker["host"] != platform.node() or worker.get("left"):
        return False
    try:
        state, started = _process(worker["pid"])
    except (FileNotFoundError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    return state not in (b"Z", b"X") and started == worker["start_ticks"]


def _parents(task):
    return {ref["task"] for ref in task["inputs"].values() if "task" in ref}


def _publish(path, value):
    """Create a complete file, or return False if somebody else already did."""
    temp = path.parent / f".{secrets.token_hex(8)}"
    try:
        with temp.open("w") as target:
            target.write(dumps(value))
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


class Worker:
    def __init__(self, batch, *, cores=None, memory=None, gpus=None, nodes=1, walltime=None):
        self.batch = Path(batch)
        self.blobs = Blobs(self.batch.parent.parent / "blobs")
        manifest = load(batch)
        self.reuse = manifest["reuse"]
        self.path = manifest.get("path") or os.defpath
        self.names = list(manifest["tasks"])
        self.tasks = manifest["tasks"]
        self.reservations = {name: per_node(task["resources"]) for name, task in self.tasks.items()}
        self.index = {n: i for i, n in enumerate(self.names)}
        allowed = sorted(os.sched_getaffinity(0))
        if cores is not None and not 1 <= cores <= len(allowed):
            raise Error(f"Asked for {cores} cores, but only {len(allowed)} are available")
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
        self.local_gpus = gpus is None
        if gpus is not None and "CUDA_VISIBLE_DEVICES" not in os.environ:
            visible = [str(i) for i in range(gpus)]
        self.gpus = visible[:gpus]
        self.nodes = nodes
        self.total = {"cores": len(self.cpus), "memory": self.memory, "gpus": len(self.gpus)}
        self.deadline = None if walltime is None else time.monotonic() + walltime
        self.id = secrets.token_hex(8)
        self.me = {"id": self.id, **_identity()}
        self.stop = False
        self._wake = threading.Event()
        self._stop_pipe = None
        self.results = {}
        self.blocked = set()
        self.ready = deque()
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
                self.ready.append(name)
        self.digests = {}
        self.lock = threading.Lock()

    # Shared state

    def _beat(self, count, **extra):
        path = self.batch / "workers" / self.id
        temp = path.with_name(f".{self.id}")
        temp.write_text(dumps({**self.me, "beat": count, **extra}))
        os.replace(temp, path)

    def _refresh(self):
        """Take in results that other workers published."""
        for entry in os.scandir(self.batch / "results"):
            if entry.name.isdigit() and self.names[int(entry.name)] not in self.results:
                result = json.loads(Path(entry.path).read_text())
                self._accept(self.names[int(entry.name)], result)

    def _accept(self, name, result):
        if name in self.results:
            return
        self.results[name] = result
        self.elsewhere.pop(name, None)
        if result["status"] == "failed":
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
                self.ready.append(child)

    def _finish(self, name, result):
        """The first result of a command counts, whoever ran it."""
        path = self.batch / "results" / str(self.index[name])
        result = {**result, "finished": time.time()}
        if not _publish(path, result):
            result = json.loads(path.read_text())
        return result

    def _claim(self, name):
        """Take a command. False if another live worker has it."""
        number = self.index[name]
        attempt = 0
        while (path := self.batch / "claims" / f"{number}.{attempt}").exists():
            attempt += 1
        if attempt:
            last = self.batch / "claims" / f"{number}.{attempt - 1}"
            try:
                owner = json.loads(last.read_text())["id"]
            except FileNotFoundError:
                return False  # just released, look again
            if self._is_alive(owner):
                self.elsewhere[name] = last
                return False
            if attempt >= ATTEMPTS:
                error = f"Its worker disappeared {attempt} times, perhaps for lack of memory"
                self._accept(name, self._finish(name, {"status": "failed", "error": error}))
                return False
        if _publish(path, self.me):
            return path
        self.elsewhere[name] = path
        return False

    def _is_alive(self, worker):
        """Time the lack of heartbeats on our own clock. Clocks differ between machines."""
        try:
            info = json.loads((self.batch / "workers" / worker).read_text())
        except FileNotFoundError:
            info = {"host": None, "beat": None}
        if info.get("left"):
            return False
        if info["host"] == platform.node():
            return _alive_here(info)
        beat, since = self.beats.get(worker, (None, None))
        if since is None or beat != info["beat"]:
            self.beats[worker] = info["beat"], time.monotonic()
            return True
        return time.monotonic() - since < LEASE

    # The main loop

    def halt(self):
        self.stop = True
        if pipe := self._stop_pipe:
            try:
                os.write(pipe[1], b"x")
            except OSError:
                pass

    def work(self):
        beat, last_beat, last_poll, last_work = 0, 0.0, 0.0, time.monotonic()
        poll = min(POLL, LEASE / 4)
        running = {}  # future -> (name, claim, cpus, gpus, memory)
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
            with ThreadPoolExecutor(max_workers=len(self.cpus)) as pool:
                try:
                    while True:
                        now = time.monotonic()
                        if now - last_beat > LEASE / 4 or not beat:
                            beat, last_beat = beat + 1, now
                            self._beat(beat)
                        if self.deadline and now > self.deadline or (self.batch / "cancel").exists():
                            self.halt()
                        if now - last_poll > poll:
                            last_poll = now
                            self._refresh()
                            for name in [n for n in self.elsewhere if self._abandoned(n)]:
                                del self.elsewhere[name]
                                self.ready.append(name)
                        for future in [f for f in running if f.done()]:
                            name, claim, used, devices, amount = running.pop(future)
                            cpus = sorted(cpus + used, key=self._cpu_order.__getitem__)
                            gpus = gpus + devices
                            memory += amount
                            last_work = now
                            try:
                                self._accept(name, future.result())
                            except _Stopped:
                                claim.unlink(missing_ok=True)
                        if self.stop:
                            if not running:
                                return
                        else:
                            for _ in range(len(self.ready)):
                                name = self.ready.popleft()
                                if name in self.results:
                                    continue
                                need = self.reservations[name]
                                if problem := self._unfit(need):
                                    failed = {"status": "failed", "error": problem}
                                    self._accept(name, self._finish(name, failed))
                                    continue
                                whole = need["nodes"] > 1
                                if (
                                    need["cores"] > len(cpus)
                                    or need["gpus"] > len(gpus)
                                    or need["memory"] > memory
                                    or (whole and running)
                                ):
                                    self.ready.append(name)
                                    continue
                                claim = self._claim(name)
                                if not claim:
                                    continue
                                count = len(cpus) if whole else need["cores"]
                                used, cpus = cpus[:count], cpus[count:]
                                devices, gpus = gpus[: need["gpus"]], gpus[need["gpus"] :]
                                memory -= need["memory"]
                                future = pool.submit(self._run, name, used, devices)
                                future.add_done_callback(lambda _: self._wake.set())
                                running[future] = name, claim, used, devices, need["memory"]
                        if not running:
                            if not self.ready and not self.elsewhere:
                                if len(self.results) + len(self.blocked) >= len(self.tasks):
                                    return
                            if self.elsewhere and now - last_work > IDLE:
                                return
                        self._wake.wait(min(0.05, poll))
                        self._wake.clear()
                except BaseException:
                    self.halt()
                    raise
                finally:
                    for future, entry in running.items():
                        if isinstance(future.exception(), _Stopped):
                            entry[1].unlink(missing_ok=True)
                    self._beat(beat + 1, left=True)
        finally:
            self._stop_pipe = None
            os.close(r_fd)
            os.close(w_fd)

    def _abandoned(self, name):
        try:
            return not self._is_alive(json.loads(self.elsewhere[name].read_text())["id"])
        except FileNotFoundError:
            return True

    def _unfit(self, need):
        if need["nodes"] != self.nodes and (need["nodes"] > 1 or self.nodes > 1):
            return f"Needs {need['nodes']} nodes, but the worker has {self.nodes}. Submit it to Slurm"
        for key, have in self.total.items():
            if need[key] > have:
                if key == "gpus" and self.local_gpus:
                    return (f"Needs {need[key]} GPU(s), but the worker has {have}. "
                            "Offer available devices with CUDA_VISIBLE_DEVICES, for example "
                            "CUDA_VISIBLE_DEVICES=0 praxic run RESULT")
                return f"Needs {need[key]} {key}, but the worker has {have}"
        return None

    # One command

    def _run(self, name, cpus, devices):
        task = self.tasks[name]
        inputs = {
            port: exact(self._key(ref), ref["name"]) for port, ref in task["inputs"].items()
        }
        known = self.reuse.get(reuse_key(task["recipe"], inputs, task["ignored"]))
        if known and not task["fresh"]:
            return self._finish(name, {"status": "reused", **known})
        # Ranks on other nodes need the directory too.
        shared = self.batch / "work" if task["resources"]["nodes"] > 1 else None
        folder = Path(tempfile.mkdtemp(prefix="praxic-", dir=shared))
        try:
            return self._finish(name, self._execute(name, task, inputs, folder, cpus, devices))
        except (OSError, Error) as exc:
            return self._finish(name, {"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _key(self, ref):
        """The digest of a stored copy, or of what another command made."""
        return ref.get("blob") or self.results[ref["task"]]["outputs"][ref["output"]]

    def _execute(self, name, task, inputs, folder, cpus, devices):
        for target, ref in task["stage"].items():
            key = self._key(ref)
            path = folder / target
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.blobs.path(key), path)
            if hash_file(path) != key:
                raise Error(f"The stored copy of {target} is damaged")
        for target in task["outputs"].values():
            (folder / target).parent.mkdir(parents=True, exist_ok=True)
        # Only now are all values known. Some are the results of other commands.
        words = {p: argument(self.blobs.read(self._key(ref)), ref["name"])
                 for p, ref in task["values"].items()}
        program = task["program"]
        argv = [fill(part, {**task["names"], **words}) for part in task["argv"]]
        if program in task["stage"]:
            program = str(folder / program)
            os.chmod(program, 0o755)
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
        if need["nodes"] > 1 or need["ranks"] > 1:
            environment |= {k: v for k, v in os.environ.items() if k.startswith("SLURM_")}
            argv = [
                shutil.which("srun") or "srun", f"--nodes={need['nodes']}", f"--ntasks={need['nodes'] * need['ranks']}",
                f"--ntasks-per-node={need['ranks']}", f"--cpus-per-task={cores}", *argv,
            ]
        log = self.batch / "logs" / f"{self.index[name]}-{self.id}"
        # Affinity belongs to this thread, and the command inherits it.
        os.sched_setaffinity(0, cpus)
        started, start = time.time(), time.monotonic()
        with log.open("wb") as sink:
            process = subprocess.Popen(
                argv, cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                stdout=sink, stderr=subprocess.STDOUT, start_new_session=True,
            )
            late, peak = self._wait(process, start + need["seconds"])
        seconds = round(time.monotonic() - start, 3)
        problem = None
        if late:
            problem = f"Still running after its limit of {need['seconds']} seconds"
        elif process.returncode < 0:
            problem = f"Killed by signal {-process.returncode}"
            if process.returncode == -signal.SIGKILL:
                problem += ", often for lack of memory"
        elif process.returncode:
            problem = f"Exit status {process.returncode}"
        else:
            for port, target in task["outputs"].items():
                if not (folder / target).is_file():
                    problem = f"Missing output {port!r}. Expected file {target!r}"
                    break
        if problem:
            with log.open("rb") as source:
                source.seek(max(0, log.stat().st_size - LOG_TAIL))
                tail = source.read().decode(errors="replace")
            return {"status": "failed", "error": problem, "log": tail}
        made = {port: self.blobs.put_file(folder / f) for port, f in task["outputs"].items()}
        facts = {
            **({"env": {k: environment[k] for k in task["env"]}} if task.get("env") else {}),
            "host": platform.node(),
            "cpu": _cpu_model(),
            "cores": cores,
            "program": {"path": task["program"], "digest": checksum},
            "system": f"{platform.system()} {platform.release()}",
            "started": started,
            "seconds": seconds,
            "cpus": cpus,
            # srun starts ranks elsewhere, so their memory is unknown here.
            **({"max_process_rss_mib": peak} if argv[0] == program else {}),
            **({"gpus": devices} if devices else {}),
            **({"partition": os.environ["SLURM_JOB_PARTITION"]} if "SLURM_JOB_PARTITION" in os.environ else {}),
            **({"job_id": os.environ["SLURM_JOB_ID"]} if "SLURM_JOB_ID" in os.environ else {}),
            **({"nodes": need["nodes"]} if need["nodes"] > 1 else {}),
        }
        return {"status": "ran", "inputs": inputs, "outputs": made, "facts": facts}

    def _path(self, program):
        """The search path of whoever started the batch, so ``sh`` finds the same programs."""
        folder = os.path.dirname(program)
        return self.path if folder in self.path.split(":") else f"{folder}:{self.path}"

    def _wait(self, process, limit):
        """Whether it took too long, and the most memory one of its processes used, in MiB."""
        pidfd = None
        if hasattr(os, "pidfd_open"):
            try:
                pidfd = os.pidfd_open(process.pid)
            except OSError:
                pidfd = None
        pause = 0.0005
        try:
            if pidfd is not None:
                stop_fd = self._stop_pipe[0] if self._stop_pipe is not None else None
                poller = select.poll()
                poller.register(pidfd, select.POLLIN)
                if stop_fd is not None:
                    poller.register(stop_fd, select.POLLIN)
                while True:
                    if self.stop:
                        raise _Stopped
                    left = limit - time.monotonic()
                    if left <= 0:
                        return True, None
                    wait = min(left, 0.05 if stop_fd is None else 0.2)
                    ready = {fd for fd, _ in poller.poll(max(1, math.ceil(wait * 1000)))}
                    if pidfd in ready:
                        done, status, usage = os.wait4(process.pid, os.WNOHANG)
                        if done:
                            process.returncode = os.waitstatus_to_exitcode(status)
                            return False, round(usage.ru_maxrss / 1024, 1)
                    if self.stop:
                        raise _Stopped
                    if time.monotonic() >= limit:
                        return True, None
            while True:
                done, status, usage = os.wait4(process.pid, os.WNOHANG)
                if done:
                    process.returncode = os.waitstatus_to_exitcode(status)
                    return False, round(usage.ru_maxrss / 1024, 1)
                if self.stop:
                    raise _Stopped
                if time.monotonic() > limit:
                    return True, None
                time.sleep(pause)
                pause = min(2 * pause, 0.05)
        finally:
            if pidfd is not None:
                os.close(pidfd)
            # Also ends whatever the command left behind.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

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


def work(batch, **options):
    Worker(batch, **options).work()


def main():
    parser = argparse.ArgumentParser(description="Work on a batch until nothing is left.")
    parser.add_argument("batch", type=Path)
    for name in ("cores", "memory", "gpus", "nodes", "walltime"):
        parser.add_argument(f"--{name}", type=int, default=1 if name == "nodes" else None)
    options = vars(parser.parse_args())
    worker = Worker(options.pop("batch"), **options)
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1):
        signal.signal(number, lambda *_: worker.halt())
    worker.work()


if __name__ == "__main__":
    main()

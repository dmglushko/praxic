"""Own the commands of one worker, even if the worker itself is killed.

Only the worker holds the write end of the stop pipe. A signal writes a
byte, a crash closes the pipe. Both wake every command waiter. Each request
has its own socket so that slow commands never hold up replies to others.
"""

import errno
import json
import math
import os
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress


@contextmanager
def start(stop_fd, slots):
    parent, child = socket.socketpair()
    with parent, child, subprocess.Popen(
        [sys.executable, "-I", "-S", __file__, str(stop_fd), str(slots)],
        stdin=child, pass_fds=(stop_fd,), start_new_session=True,
    ) as runner:
        child.close()
        try:
            yield parent, runner.pid
        finally:
            parent.close()


class Lost(Exception):
    """The worker lost its runner, so the command outcome is unknown."""


def cleanup(folder):
    # A file can be a hard link to an input outside this run. Only restore
    # access to directories, including ones too restricted for os.walk.
    pending = [folder]
    while pending:
        path = pending.pop()
        with suppress(OSError):
            mode = os.lstat(path).st_mode
            if not stat.S_ISDIR(mode):
                continue
            if mode & 0o700 != 0o700:
                # Older glibc cannot chmod with AT_SYMLINK_NOFOLLOW.
                fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
                try:
                    os.chmod(f"/proc/self/fd/{fd}", os.fstat(fd).st_mode | 0o700)
                finally:
                    os.close(fd)
            with os.scandir(path) as entries:
                pending.extend(e.path for e in entries if e.is_dir(follow_symlinks=False))
    with suppress(OSError, RecursionError):
        shutil.rmtree(folder, ignore_errors=True)


def _identity(pid):
    with open(f"/proc/{pid}/stat", "rb") as source:
        fields = source.read().rsplit(b")", 1)[1].split()
        return int(fields[2]), int(fields[19])  # process group and start ticks


def _stop_orphans(child, launcher):
    pid = child["pid"]
    identity = (pid, child["ticks"])
    if _identity(pid) != identity:
        return
    if not launcher:
        os.killpg(pid, signal.SIGKILL)
        return
    # A launcher can exit on TERM before its children. Remember the group
    # while its leader still exists and check each identity before killing.
    members = {}
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            with suppress(OSError):
                group, ticks = _identity(int(entry))
                if group == pid:
                    members[int(entry)] = group, ticks
    with suppress(OSError):
        if _identity(pid) == identity:
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and _identity(pid) == identity:
                time.sleep(0.02)
            if _identity(pid) == identity:
                os.killpg(pid, signal.SIGKILL)
                return
    for member, original in members.items():
        with suppress(OSError):
            if _identity(member) == original:
                # A surviving member identifies the group even if the
                # launcher forked more children while handling TERM.
                os.killpg(pid, signal.SIGKILL)
                return


def execute(control, *, locks, **request):
    child = None
    try:
        client, server = socket.socketpair()
        with client, server:
            socket.send_fds(control, [b"x"], [server.fileno(), *(lock.fileno() for lock in locks)])
            server.close()
            client.sendall(json.dumps(request).encode())
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as source:
                first = json.loads(source.readline())
                if "pid" in first:
                    child = first
                    result = json.load(source)
                else:
                    result = first
    except (OSError, ValueError) as exc:
        # The runner normally owns cleanup. If it died, stop the command
        # only if the PID still belongs to the process it announced.
        if child:
            with suppress(OSError):
                _stop_orphans(child, request["launcher"])
        raise Lost from exc
    if "error" in result:
        raise OSError(result["error"])
    return result


def _wait(process, limit, stop_fd, launcher):
    poll = select.poll()
    poll.register(stop_fd, select.POLLIN)
    try:
        pidfd = os.pidfd_open(process.pid)
    except (AttributeError, OSError):
        pidfd = None
    if pidfd is not None:
        poll.register(pidfd, select.POLLIN)
    outcome = {}
    pause = 3600 if pidfd is not None else 0.001
    try:
        while True:
            left = limit - time.monotonic()
            wait = min(max(left, 0), pause)
            if pidfd is None:
                pause = min(2 * pause, 0.05)
            ready = dict(poll.poll(math.ceil(wait * 1000)))
            if pidfd is None or pidfd in ready:
                done, status, usage = os.wait4(process.pid, os.WNOHANG)
                if done:
                    break
            if stop_fd not in ready and time.monotonic() < limit:
                continue
            if not outcome:
                outcome = {"stopped": True} if stop_fd in ready else {"late": True}
            if launcher:
                # The ranks may have their own sessions. Let the launcher
                # terminate them before resorting to a local group kill.
                os.kill(process.pid, signal.SIGTERM)
                launcher = False
                poll.unregister(stop_fd)
                limit = time.monotonic() + 3
                continue
            os.killpg(process.pid, signal.SIGKILL)
            _, status, usage = os.wait4(process.pid, 0)
            break
        process.returncode = os.waitstatus_to_exitcode(status)
        return {**outcome, "peak": round(usage.ru_maxrss / 1024, 1)}
    finally:
        if pidfd is not None:
            os.close(pidfd)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def reserve(available, count, slurm, held):
    """Try free devices without waiting. The caller closes partial reservations."""
    if slurm or not count:
        return available[:count], []
    devices, locks = [], []
    for device in available:
        lock = held.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        try:
            lock.bind(f"\0praxic-{os.getuid()}-gpu-{device}")
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            continue
        devices.append(device)
        locks.append(lock)
        if len(devices) == count:
            break
    return devices, locks


def _run(stop_fd, request, *, argv, folder, env, cpus, log, seconds, launcher):
    # This thread and its child inherit the reservation.
    os.sched_setaffinity(0, cpus)
    with open(log, "wb") as sink:
        started, start = time.time(), time.monotonic()
        # A runner killed between fork and registration closes stdin. The
        # gate exits on EOF without starting the command. No user argument
        # is evaluated as shell text. exec preserves the registered PID.
        process = subprocess.Popen(
            ["/bin/sh", "-s", "--", *argv], cwd=folder, env=env, stdin=subprocess.PIPE,
            stdout=sink, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            child = {"pid": process.pid, "ticks": _identity(process.pid)[1]}
            with process.stdin:
                request.sendall(json.dumps(child).encode() + b"\n")
                process.stdin.write(b'exec "$@" </dev/null\n')
        except OSError:
            process.stdin.close()  # Still reap the gate if the worker has gone.
        result = _wait(process, start + seconds, stop_fd, launcher)
        return dict(result, returncode=process.returncode, started=started,
                    seconds=round(time.monotonic() - start, 3))


def _serve(fds, stop_fd):
    # Hold a copy until cleanup even if the worker dies during execution.
    with socket.socket(fileno=fds[0]) as request, ExitStack() as held:
        for fd in fds[1:]:
            held.callback(os.close, fd)
        args = {}
        try:
            with request.makefile("rb") as source:
                args = json.load(source)
            result = _run(stop_fd, request, **args)
        except (OSError, ValueError) as exc:
            result = {"error": str(exc)}
        try:
            request.sendall(json.dumps(result).encode())
        except (BrokenPipeError, ConnectionResetError):
            if "folder" in args:
                cleanup(args["folder"])


if __name__ == "__main__":
    # Caught handlers revert to default across exec. SIG_IGN would survive.
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1, signal.SIGHUP):
        signal.signal(number, lambda *_: None)
    with socket.socket(fileno=0) as control, ThreadPoolExecutor(int(sys.argv[2])) as pool:
        while True:
            _, fds, _, _ = socket.recv_fds(control, 1, 253)
            if not fds:
                break
            pool.submit(_serve, fds, int(sys.argv[1]))

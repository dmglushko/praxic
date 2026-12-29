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
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager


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


def _ticks(pid):
    with open(f"/proc/{pid}/stat", "rb") as source:
        return int(source.read().rsplit(b")", 1)[1].split()[19])


def execute(control, **request):
    child = None
    try:
        client, server = socket.socketpair()
        with client, server:
            socket.send_fds(control, [b"x"], [server.fileno()])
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
            try:
                if _ticks(child["pid"]) == child["ticks"]:
                    os.killpg(child["pid"], signal.SIGKILL)
            except OSError:
                pass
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


def _reserve(stop_fd, devices, held):
    """Order GPU reservations consistently across this user's local batches."""
    poll = select.poll()
    poll.register(stop_fd, select.POLLIN)
    for device in sorted(devices):
        lock = held.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        while True:
            try:
                lock.bind(f"\0praxic-{os.getuid()}-gpu-{device}")
                break
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
                if poll.poll(50):
                    return False
    return True


def _run(stop_fd, request, *, argv, folder, env, cpus, log, seconds, launcher, devices):
    # This thread and its child inherit the reservation.
    os.sched_setaffinity(0, cpus)
    with ExitStack() as held, open(log, "wb") as sink:
        if not _reserve(stop_fd, devices, held):
            return {"stopped": True}
        started, start = time.time(), time.monotonic()
        # A runner killed between fork and registration closes stdin. The
        # gate exits on EOF without starting the command. No user argument
        # is evaluated as shell text. exec preserves the registered PID.
        process = subprocess.Popen(
            ["/bin/sh", "-s", "--", *argv], cwd=folder, env=env, stdin=subprocess.PIPE,
            stdout=sink, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            child = {"pid": process.pid, "ticks": _ticks(process.pid)}
            with process.stdin:
                request.sendall(json.dumps(child).encode() + b"\n")
                process.stdin.write(b'exec "$@" </dev/null\n')
        except OSError:
            process.stdin.close()  # Still reap the gate if the worker has gone.
        result = _wait(process, start + seconds, stop_fd, launcher)
        return dict(result, returncode=process.returncode, started=started,
                    seconds=round(time.monotonic() - start, 3))


def _serve(fd, stop_fd):
    with socket.socket(fileno=fd) as request:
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
                shutil.rmtree(args["folder"], ignore_errors=True)


if __name__ == "__main__":
    # Caught handlers revert to default across exec. SIG_IGN would survive.
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR1, signal.SIGHUP):
        signal.signal(number, lambda *_: None)
    with socket.socket(fileno=0) as control, ThreadPoolExecutor(int(sys.argv[2])) as pool:
        while True:
            _, fds, _, _ = socket.recv_fds(control, 1, 1)
            if not fds:
                break
            pool.submit(_serve, fds[0], int(sys.argv[1]))

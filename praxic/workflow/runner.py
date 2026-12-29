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


def execute(control, **request):
    client, server = socket.socketpair()
    with client, server:
        socket.send_fds(control, [b"x"], [server.fileno()])
        server.close()
        client.sendall(json.dumps(request).encode())
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as source:
            reply = source.read()
    if not reply:
        raise OSError("The command runner stopped without a reply")
    result = json.loads(reply)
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


def _reserve(stop_fd, batch, cpus, devices, held):
    """Linux abstract socket names are machine-local and vanish on exit.

    Local workers sharing a batch can be offered overlapping sets. Take
    resources in the same order everywhere so there is no circular wait.
    Slurm allocates devices separately and may renumber them inside a job.
    """
    if not batch:
        return True
    poll = select.poll()
    poll.register(stop_fd, select.POLLIN)
    resources = [f"cpu-{cpu}" for cpu in sorted(cpus)] + [f"gpu-{d}" for d in sorted(devices)]
    for resource in resources:
        lock = held.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        while True:
            try:
                lock.bind(f"\0praxic-{batch}-{resource}")
                break
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise
                if poll.poll(50):
                    return False
    return True


def _run(stop_fd, *, argv, folder, env, cpus, log, seconds, launcher, batch, devices):
    # This thread and its child inherit the reservation.
    os.sched_setaffinity(0, cpus)
    with ExitStack() as held, open(log, "wb") as sink:
        if not _reserve(stop_fd, batch, cpus, devices, held):
            return {"stopped": True}
        started, start = time.time(), time.monotonic()
        process = subprocess.Popen(
            argv, cwd=folder, env=env, stdin=subprocess.DEVNULL,
            stdout=sink, stderr=subprocess.STDOUT, start_new_session=True,
        )
        result = _wait(process, start + seconds, stop_fd, launcher)
        return dict(result, returncode=process.returncode, started=started,
                    seconds=time.monotonic() - start)


def _serve(fd, stop_fd):
    with socket.socket(fileno=fd) as request:
        try:
            with request.makefile("rb") as source:
                result = _run(stop_fd, **json.load(source))
        except (OSError, ValueError) as exc:
            result = {"error": str(exc)}
        try:
            request.sendall(json.dumps(result).encode())
        except BrokenPipeError:
            pass  # The worker died.


if __name__ == "__main__":
    with socket.socket(fileno=0) as control, ThreadPoolExecutor(int(sys.argv[2])) as pool:
        while True:
            _, fds, _, _ = socket.recv_fds(control, 1, 1)
            if not fds:
                break
            pool.submit(_serve, fds[0], int(sys.argv[1]))

"""Stand-in commands for a single Linux host. Run with a private BENCH_HOME."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def process(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return fields[0], fields[19]  # state and start time in clock ticks


def main(action, *args):
    home = Path(os.environ["BENCH_HOME"])
    if action == "start":
        name, script = args
        with (home / name).open("x") as receipt:
            worker = subprocess.Popen([script], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.STDOUT, start_new_session=True)
            _, ticks = process(worker.pid)
            ticket = f"pid.{worker.pid}.{ticks}"
            receipt.write(ticket)
        print(ticket)
        return

    expected = json.loads(args[0]) if action == "stop" else None
    for receipt in home.glob("praxic-*"):
        ticket = receipt.read_text()
        if not ticket or (expected is not None and expected.get(ticket) != receipt.name):
            continue
        _, pid, started = ticket.split(".")
        try:
            # Hold the pidfd while checking for PID reuse and sending a signal.
            fd = os.pidfd_open(int(pid))
            try:
                state, ticks = process(int(pid))
                running = started == ticks and state not in ("Z", "X")
                if running and action == "stop":
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
            finally:
                os.close(fd)
        except (FileNotFoundError, ProcessLookupError):
            running = False
        if action == "list":
            print(receipt.name, ticket, "up" if running else "down")


if __name__ == "__main__":
    main(*sys.argv[1:])

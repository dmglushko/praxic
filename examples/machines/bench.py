"""One Linux workstation, no scheduler. See README.md for a disposable trial."""

import json
import subprocess
import sys
from pathlib import Path

from praxic.workflow.machines import Machine, Queue

BENCH = [sys.executable, str(Path(__file__).with_name("workstation.py"))]


class Adapter(Machine):
    def command(self, name, script, size):
        if size["gpus"]:
            raise ValueError("This bench has no GPUs")
        return [*BENCH, "start", name, str(script)]

    def poll(self, requests, *, timeout):
        queue = Queue()
        listing = subprocess.check_output([*BENCH, "list"], text=True, timeout=timeout)
        for line in listing.splitlines():
            name, ticket, state = line.split()
            if state == "up":
                queue.active(name, ticket, "RUNNING")
            elif state == "down":
                queue.ended(name, ticket, "exited")
        return queue

    def cancel(self, jobs):
        subprocess.run([*BENCH, "stop", json.dumps(jobs)], check=True, timeout=10)

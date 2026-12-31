"""Simulate several machines that share a study, on one computer.

What tells machines apart is patched: host name, kernel boot and process namespace.
They also get no file locks, and the study counts as being on a network filesystem.
So only the filesystem itself decides between them, as between real machines.

What this cannot show is how a real network filesystem behaves between two nodes.
See two_nodes.py for that.
"""

import contextlib
import fcntl
import os
import platform
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from praxic import machine

SOURCE = Path(__file__).resolve().parents[1]
PRAXIC = str(Path(machine.__file__).parent)


def install_adapter(folder):
    """Use our simulated scheduler, without depending on its support for holding jobs back."""
    (folder / "testsite.py").write_text(
        "from praxic.workflow.slurm import Slurm\nclass Adapter(Slurm):\n    slurm_dependencies = False\n")


def waiting_decision(study, gate):
    """Make a waiting decision on this machine's own adapter. Another machine can finish it."""
    copy = [sys.executable, "-c", "import shutil,sys; shutil.copyfile(*sys.argv[1:])", "{x:path}"]
    with study.edit():
        study.value("steps", [{"use": "chosen-copy", "name": "pick", "values": {"x": 17},
                               "outputs": {"o": "answer"}}])
        study.template("gate", [sys.executable, "-c",
                                "import pathlib,shutil,sys,time\nfor i in range(600):\n"
                                " if pathlib.Path(sys.argv[1]).exists(): break\n time.sleep(.1)\n"
                                "shutil.copyfile(*sys.argv[2:])", str(gate), "{x:path}", "{o}"], outputs=["o"])
        study.template("choose", [*copy, "{next}"], outputs=["next"], chooses="next")
        study.template("chosen-copy", [*copy, "{o}"], outputs=["o"])
        study.use("gate", name="first-step", inputs={"x": "steps"}, outputs={"o": "proposal"})
        study.use("choose", name="decide", inputs={"x": "proposal"}, outputs={"next": "decision"})
        study.tag("chosen", "decision")
    pool = study.submit("proposal", machine="testsite")["pool"]
    sent = study.submit(select="chosen", machine="testsite")
    assert sent["awaits"] == {"first-step": pool}, sent


def finish_decision(study, gate):
    gate.touch()
    report = study.follow(select="chosen", machine="testsite", every=0.1, idle_seconds=0)
    assert report["succeeded"] and study.read("answer") == b"17", report


@contextlib.contextmanager
def on(name, *, host=None):
    """Be another machine in this block. Two with the same ``host`` still differ, like two containers."""
    with (mock.patch.multiple(machine, BOOT=f"boot-of-{name}", SPACE=f"space-of-{name}",
                              local_disk=lambda place: False),
          mock.patch.object(platform, "node", return_value=host or name),
          mock.patch.object(fcntl, "flock"), mock.patch.object(fcntl, "lockf")):
        yield


def interrupted(act, step, functions=None, *, keep=None):
    """Do this, but press Ctrl-C right before line number ``step`` in Praxic or contextlib, or in these functions.

    Returns None if it got that far, and else how many lines there were.
    """
    lines = 0

    def trace(frame, event, _):
        nonlocal lines
        code = frame.f_code
        if not code.co_filename.startswith(PRAXIC) and code.co_filename != contextlib.__file__:
            return None
        if event == "line" and (not functions or code.co_name in functions):
            lines += 1
            if lines == step:
                raise KeyboardInterrupt
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        act()
    except KeyboardInterrupt as exc:
        if keep is not None:
            keep.append(exc)  # Like a Python prompt that keeps the last exception.
        return None
    finally:
        sys.settrace(before)
    return lines


class Elsewhere:
    """A process on another machine that runs this code, with ``study`` open."""

    def __init__(self, case, name, code, *, host=None):
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tests.machines", name, host or name, str(case.root), code], cwd=SOURCE,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        case.addCleanup(self._stop)

    def _stop(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate()

    def says(self):
        """The next line it prints."""
        return self.process.stdout.readline().strip()

    def go_on(self):
        self.process.stdin.write("\n")
        self.process.stdin.flush()

    def suspend(self):
        self.process.send_signal(signal.SIGSTOP)
        while machine.process(self.process.pid)[0] != b"T":
            time.sleep(0.001)

    def wake(self):
        self.process.send_signal(signal.SIGCONT)

    def lose(self):
        self.process.kill()
        self.process.wait()

    def end(self):
        """(exit code, the rest of what it printed, its errors)"""
        out, err = self.process.communicate(timeout=120)
        return self.process.returncode, out, err


def _main(name, host, root, code):
    import praxic
    from praxic.graph import changes

    changes.COURTESY = 0.2

    def pause(text="ready"):
        print(text, flush=True)
        sys.stdin.readline()

    with on(name, host=host):
        study = praxic.open_study(root)
        exec(code, {"study": study, "praxic": praxic, "pause": pause, "os": os, "time": time, "me": name})


if __name__ == "__main__":
    _main(*sys.argv[1:])

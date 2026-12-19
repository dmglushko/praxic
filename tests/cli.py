"""Use the real CLI parser and dispatch for text commands, with or without a new process."""

import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from praxic_evidence.cli import main


def run_cli(root, *args):
    argv = ["--root", str(root), *map(str, args)]
    with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
        code = main(argv)
    return subprocess.CompletedProcess(argv, code, out.getvalue(), err.getvalue())


def cli_process(root, *args, body=None, timeout=None):
    return subprocess.run(
        [sys.executable, "-B", "-m", "praxic_evidence", "--root", str(root), *map(str, args)],
        cwd=Path(__file__).resolve().parents[1],
        input=body,
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
    )

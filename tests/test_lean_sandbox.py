import resource
import subprocess
import sys
import tempfile
import unittest
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import lean_project, lean_sandbox
from praxic_evidence.store import Error


class SandboxTest(unittest.TestCase):
    def test_offline_read_only_project(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            toolchain, project = root / "lean", root / "project"
            files = {"Main.lean": b"theorem t : True := trivial\n", ".lake/x/A.olean": b"x"}
            command = lean_sandbox.command(toolchain, project, files)
            self.assertEqual(command[:3], ["/usr/bin/prlimit", "--core=0", "--fsize=67108864"])
            self.assertIn("--unshare-all", command)
            for flag in ("--share-net", "--bind", "--dev-bind"):
                self.assertNotIn(flag, command)
            self.assertEqual((project / "Main.lean").read_bytes(), files["Main.lean"])
            pairs = list(pairwise(command))
            self.assertIn(("--chdir", "/tmp/project"), pairs)
            self.assertIn(("--ro-bind", str(project / "Main.lean")), pairs)
            self.assertIn(("--ro-bind", str(project / ".lake")), pairs)
            self.assertIn(("--ro-bind", str(toolchain / "bin")), pairs)
        self.assertNotIn("LEAN_PATH", lean_sandbox.ENV)
        self.assertEqual(lean_sandbox.ENV["LEAN_SYSROOT"], "/lean")

    def test_address_space_limit_is_enforced_and_never_raises_a_lower_limit(self):
        for inherited, expected in ((resource.RLIM_INFINITY, 16 << 30), (256 << 20, 256 << 20)):
            with (
                self.subTest(inherited=inherited),
                patch("resource.getrlimit", return_value=(inherited, resource.RLIM_INFINITY)),
            ):
                command = lean_sandbox._base(Path("/release"))
                self.assertIn(f"--as={expected}", command)
        # Exercise the actual prlimit prefix without needing user namespaces or a toolchain.
        with patch.object(lean_sandbox, "ADDRESS_SPACE", 128 << 20):
            command = lean_sandbox._base(Path("/release"))
        probe = """
import mmap, resource
assert resource.getrlimit(resource.RLIMIT_AS) == (128 << 20, 128 << 20)
try:
    mmap.mmap(-1, 129 << 20)
except OSError:
    pass
else:
    raise AssertionError("address space limit did not apply")
"""
        subprocess.run(
            [*command[: command.index("--") + 1], sys.executable, "-c", probe], check=True
        )

    def test_only_the_installed_helper_is_compiled_and_reused(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = root / "Inspect.lean"
        source.write_bytes(b"installed")
        toolchain = root / "release"
        with (
            patch.object(lean_sandbox, "_compiled", None),
            patch.object(lean_sandbox, "_INSPECTOR", source),
            patch("time.monotonic", return_value=10),
            patch("subprocess.run") as run,
        ):
            run.return_value = subprocess.CompletedProcess([], 0, b"\x7fELFtool", b"")
            for deadline in (13, 30):
                self.assertEqual(lean_sandbox.inspector(toolchain, deadline), b"\x7fELFtool")
            run.assert_called_once()
            args, kwargs = run.call_args
            self.assertEqual(kwargs["timeout"], 3)
            self.assertEqual(kwargs["input"], b"installed")
            self.assertNotIn("LEAN_PATH", kwargs["env"])
            self.assertIn("--unshare-all", args[0])
            self.assertNotIn("--bind", args[0])
            self.assertIn(str(toolchain / "include"), args[0])
            self.assertNotIn(str(source), args[0])
            source.write_bytes(b"updated")
            lean_sandbox.inspector(toolchain, 30)
            self.assertEqual(run.call_args.kwargs["input"], b"updated")
            lean_sandbox.inspector(root / "other", 30)
            self.assertEqual(run.call_count, 3)

    def test_helper_build_failure_is_operational_and_can_be_retried(self):
        with patch.object(lean_sandbox, "_compiled", None), patch("subprocess.run") as run:
            run.side_effect = [
                subprocess.CompletedProcess([], 1, b"", b"compiler failed"),
                subprocess.CompletedProcess([], 0, b"", b""),
                subprocess.CompletedProcess([], 0, b"\x7fELFok", b""),
            ]
            for _ in range(2):
                with self.assertRaises(Error) as caught:
                    lean_sandbox.inspector(Path("/release"), 90)
                self.assertEqual(caught.exception.code, "lean_unavailable")
            self.assertEqual(lean_sandbox.inspector(Path("/release"), 90), b"\x7fELFok")

    def test_setup_timeout_does_not_publish_executable_bytes_as_diagnostics(self):
        headers = b'{"imports":[{"errors":[],"result":{"imports":[]}}]}'
        with patch.object(lean_sandbox, "_compiled", None), patch("subprocess.run") as run:
            run.side_effect = [
                subprocess.CompletedProcess([], 0, lean_sandbox.VERSION, b""),
                subprocess.CompletedProcess([], 0, headers, b""),
                subprocess.TimeoutExpired("leanc", 1, output=b"\x7fELFpartial"),
            ]
            with self.assertRaises(Error) as caught:
                lean_project.inspect({"Main.lean": b""}, Path.cwd(), timeout=1)
            self.assertEqual(caught.exception.code, "lean_timeout")
            self.assertEqual(caught.exception.diagnostics["outcome"], "timeout")
            self.assertNotIn("output", caught.exception.diagnostics)
            self.assertIsNone(lean_sandbox._compiled)

    def test_refuses_to_run_lean_as_root(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for uid, euid in ((0, 1000), (1000, 0)):
                with (
                    self.subTest(uid=uid, euid=euid),
                    patch("os.getuid", return_value=uid),
                    patch("os.geteuid", return_value=euid),
                    self.assertRaises(Error) as caught,
                ):
                    lean_sandbox.command(root / "lean", root / "project", {})
                self.assertEqual(caught.exception.code, "lean_unavailable")
            self.assertFalse((root / "project").exists())
        self.assertEqual(lean_sandbox.ENV["LEAN_NUM_THREADS"], "2")


if __name__ == "__main__":
    unittest.main()

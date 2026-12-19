import tempfile
import unittest
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import lean_sandbox
from praxic_evidence.store import Error


class SandboxTest(unittest.TestCase):
    def test_offline_read_only_project(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            toolchain, project = root / "lean", root / "project"
            files = {"Main.lean": b"theorem t : True := trivial\n", ".lake/x/A.olean": b"x"}
            command = lean_sandbox.command(toolchain, project, files)
            self.assertEqual(
                command[:4], ["/usr/bin/prlimit", "--core=0", "--fsize=67108864", "--"]
            )
            self.assertIn("--unshare-all", command)
            for flag in ("--share-net", "--bind", "--dev-bind"):
                self.assertNotIn(flag, command)
            self.assertEqual(command[-3:], ["--chdir", "/tmp/project", "--"])
            self.assertEqual((project / "Main.lean").read_bytes(), files["Main.lean"])
            pairs = list(pairwise(command))
            self.assertIn(("--ro-bind", str(project / "Main.lean")), pairs)
            self.assertIn(("--ro-bind", str(project / ".lake")), pairs)
            self.assertIn(("--ro-bind", str(toolchain / "bin")), pairs)
        self.assertNotIn("LEAN_PATH", lean_sandbox.ENV)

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

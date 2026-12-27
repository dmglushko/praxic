import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from praxic.cli import main
from tests.helpers import StudyCase

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "rod"


class CommandLine(StudyCase):
    def call(self, *argv, code=0):
        out, err = io.TextIOWrapper(io.BytesIO()), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["--json", "--root", str(self.root), *argv]), code, err.getvalue())
        out.flush()
        text = out.buffer.getvalue().decode()
        if argv[0] == "read" and not code:
            return text
        return json.loads(err.getvalue() if code == 2 else text)

    def test_a_small_study(self):
        self.write("scale.py", "import sys; a, x, o = sys.argv[1:]\n"
                               "open(o, 'w').write(str(int(open(x).read()) * int(a)))")
        self.write("x.txt", "7")
        self.call("init")
        self.call("file", "scale.py")
        self.call("file", "x", "x.txt")
        self.call("template", "scale", "python3 {code:path} {by:value} {x:path} {y}", "-o", "y=y.txt",
                  "-i", "x=x.txt", "-i", "repeat=", "-r", "seconds=30")
        self.call("use", "scale", "-i", "code=scale.py", "-i", "by:=6", "-i", "x=x",
                  "-i", "repeat:=1", "-o", "y=answer")
        self.assertEqual(self.call("plan")["run"], ["scale:answer"])
        self.assertEqual(self.call("run")["ran"], ["scale:answer"])
        self.assertEqual(self.call("read", "answer"), "42")
        self.call("judge", "good", "It is right", "-e", "answer", "--who", "me",
                  "--reasoning", "I multiplied by hand")
        names = {a["name"] for a in self.call("trace", "good")["assumptions"]}
        self.assertIn("good.reasoning", names)
        self.assertTrue(self.call("check")["current"])
        self.call("withdraw", "x", "Wrong sample")
        self.assertEqual(self.call("check", "good", code=1)["problems"]["good"]["state"], "unsupported")
        page = self.root / "g.html"
        self.call("view", str(page))
        self.assertIn('"answer"', page.read_text())

    def test_errors_are_json(self):
        self.assertIn("no data named", self.call("trace", "nothing", code=2)["error"])
        self.assertIn("not JSON", self.call("value", "a", "{", code=2)["error"])

    def text(self, *argv, code=0):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--root", str(self.root), *argv]), code)
        return out.getvalue()

    def test_short_text(self):
        self.solver()
        self.threads_claim()
        self.assertIn("Next:\n  praxic plan", self.text("status"))
        self.assertIn("Ran solve4", self.text("run"))
        shown = self.text("trace", "solution8")
        self.assertIn("no-threads stands in for solve8.threads", shown)
        self.assertIn('no-threads: "Threads do not matter"', shown)
        self.write("matrix.txt", "B")
        self.assertIn("matrix was A, now ", self.text("check", code=1))
        self.assertIn("solution8 ignores it", self.text("affects", "solve8.threads"))
        for command in (["list"], ["assumptions"], ["plan"], ["show", "solution8"],
                        ["show", "solve"], ["withdraw", "matrix", "bad"], ["guide"]):
            self.assertTrue(self.text(*command).strip(), command)

    def test_clone_and_compare(self):
        self.solver(threads=(4,))
        self.text("clone", "solve4", "solve9", "-i", "threads:=9", "-o", "solution=solution9")
        self.text("run")
        found = self.call("compare", "solution4", "solution9")
        self.assertEqual([d["at"] for d in found["differences"]], ["threads"])
        self.assertFalse(found["same_content"])
        self.assertIn("threads: solve4.threads (4) | solve9.threads (9)",
                      self.text("compare", "solution4", "solution9"))

    def test_verify_finds_a_damaged_copy(self):
        self.solver()
        self.text("run")
        self.assertIn("intact", self.text("verify"))
        path = self.study.blobs.path(self.study.show("solution4")["digest"])
        path.chmod(0o644)
        path.write_text("other")
        self.assertIn("solution4", self.text("verify", code=1))

    def test_a_failed_run_has_its_own_exit_code(self):
        self.call("template", "t", "false {o}", "-o", "o")
        self.call("use", "t", "--name", "t1")
        self.assertIn("t1", self.call("run", code=1)["failed"])


class View(StudyCase):
    def test_text_cannot_break_out_of_the_page(self):
        from praxic.view import page

        self.study.claim("c", "</script><script>alert(1)</script>")
        self.assertNotIn("</script><script>alert", page(self.study))

    def test_edges_follow_the_covers(self):
        from praxic.view import model

        self.solver()
        self.threads_claim()
        graph = model(self.study)
        kinds = {(e["from"], e["to"]): e["kind"] for e in graph["edges"]}
        self.assertEqual(kinds["solve8.threads", "solve8"], "skipped")
        self.assertEqual(kinds["no-threads", "solve8"], "used")
        self.assertIn("no-threads", graph["outputs"]["solution8"]["follows"])
        self.assertNotIn("no-threads", graph["outputs"]["timing8"]["follows"])


class Example(StudyCase):
    def test_the_rod(self):
        with mock.patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
            import study as rod
        with rod.prepare(self.root) as s:
            report = rod.compute(s)
            self.assertIn("solution-160-t8", report["reused"])
            self.assertTrue(report["current"])
            self.assertEqual(rod.compute(s)["ran"], [])
            if "PRAXIC_LEAN" in os.environ:
                rod.conclude(s)
                roots = {a["name"] for a in s.trace("safe")["assumptions"]}
                self.assertLessEqual({"model-holds", "limit", "mesh-error.reasoning"}, roots)
                self.assertEqual(s.show("safe")["state"], "current")


if __name__ == "__main__":
    unittest.main()

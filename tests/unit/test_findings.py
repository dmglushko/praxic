"""Problems that the field studies of 25 December 2026 found in Praxic."""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import praxic
from praxic.cli import main
from praxic.store import Error
from tests.helpers import StudyCase

JOIN = "import sys; open(sys.argv[-1], 'w').write(''.join(open(f).read() for f in sys.argv[1:-1]))"
LIST = """\
import os, sys
found = [f"{n}={open(os.path.join(sys.argv[1], n)).read()}" for n in sorted(os.listdir(sys.argv[1]))]
open(sys.argv[2], "w").write(" ".join(found))
"""


class Findings(StudyCase):
    def test_inputs_require_a_mapping(self):
        s = self.study
        for wrong in (["versions"], [], {"versions": 2}):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(Error, 'inputs=.*"versions": None'):
                with s.edit():
                    s.value("scratch", 1)
                    s.template("build", "touch {out}", inputs=wrong, outputs=["out"])
            self.assertNotIn("scratch", s.names())
            self.assertNotIn("build", s.templates())
        s.template("build", "touch {out}", inputs={"versions": None}, outputs=["out"])
        s.use("build", inputs={"versions": 1}, name="one")
        for method in (lambda **kw: s.use("build", name="two", **kw),
                       lambda **kw: s.clone("one", name="two", **kw), s.listing, lambda **kw: s.table("build", **kw)):
            with self.assertRaisesRegex(Error, "inputs.*mapping"):
                method(inputs=["versions"])

    def text(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["--root", str(self.root), *argv]), code, err.getvalue())
        return out.getvalue() + err.getvalue()

    def read(self, name):
        return self.study.read(name).decode()

    def copy_of(self, name):
        return self.study.blobs.path(self.study.show(name)["digest"])

    # Inputs

    def test_two_inputs_never_become_one_file(self):
        s = self.study
        for name in ("join.py", "january.csv", "july.csv"):
            s.file(self.write(name, JOIN if name == "join.py" else name))
        s.template("join", "python3 {code:path} {week:path:own} {other:path=january.csv} {out}",
                   outputs=["out"])
        inputs = {"code": "join.py", "week": "january.csv", "other": "july.csv"}
        with self.assertRaisesRegex(Error, "'other' and 'week' would both be the file 'january.csv'"):
            s.use("join", name="j", inputs=inputs)
        self.assertEqual(s.listing()["operations"], [])
        s.template("join", "python3 {code:path} {week:path} {other:path} {out}", outputs=["out"])
        s.use("join", name="j", inputs=inputs)
        s.run()
        self.assertEqual(self.read("j.out"), "january.csvjuly.csv")

    def test_an_input_never_replaces_an_output(self):
        s = self.study
        s.file(self.write("a.txt", "a"))
        s.template("t", "cp {x:path:own} {y}", outputs={"y": "a.txt"})
        with self.assertRaisesRegex(Error, "would both be the file 'a.txt'"):
            s.use("t", name="t1", inputs={"x": "a.txt"})
        with self.assertRaisesRegex(Error, "'y' would be the file 'parts/a', inside 'parts/'"):
            s.template("t", "cat {parts/:path} {y}", outputs={"y": "parts/a"})

    def folder(self, *names):
        s = self.study
        for name in ("list.py", *names):
            s.file(self.write(name, LIST if name == "list.py" else name[0]))
        s.template("list", "python3 {code:path} {parts/:path} {out}", outputs=["out"])

    def test_a_folder_of_inputs(self):
        s = self.study
        self.folder("a.txt", "b.txt", "c.txt")
        s.use("list", name="l", inputs={"code": "list.py", "parts/": {"x": "a.txt", "y": "b.txt"}})
        s.run()
        self.assertEqual(self.read("l.out"), "x=a y=b")
        self.write("b.txt", "B")
        self.assertEqual(self.state("l.out"), "out of date")
        s.use("list", name="l", inputs={"code": "list.py", "parts/": {"a.txt": "a.txt", "c.txt": "c.txt"}})
        s.run()
        self.assertEqual(self.read("l.out"), "a.txt=a c.txt=c")
        s.clone("l", "m", inputs={"parts/": {"c.txt": "c.txt"}})
        s.clone("l", "n", inputs={"parts/c.txt": "b.txt"})
        s.run()
        self.assertEqual((self.read("m.out"), self.read("n.out")), ("c.txt=c", "a.txt=a c.txt=B"))
        for wrong in ({}, "a.txt", ["a.txt"], {"../x": "a.txt"}):
            with self.assertRaises(Error):
                s.use("list", name="o", inputs={"code": "list.py", "parts/": wrong})

    def test_a_folder_on_the_command_line_and_its_claim(self):
        self.folder("a.txt", "b.txt")
        self.text("use", "list", "--name", "l", "-i", "code=list.py", "-i", "parts/p=a.txt",
                  "-i", "parts/q=b.txt")
        self.text("claim", "fine", "The parts are right")
        self.text("depend", "parts/", "--because", "fine", "--always", "--template", "list")
        self.text("run")
        self.assertEqual(self.read("l.out"), "p=a q=b")
        self.assertEqual(self.roots("l.out"), {"list.py", "fine"})

    def test_an_empty_name_means_no_file_in_python_too(self):
        self.study.template("t", "touch {o}", outputs=["o"], inputs={"campaign": ""})
        self.assertEqual(self.study.template_spec("t")["inputs"], {"campaign": "hidden"})

    # Validity

    def test_cores_count_because_they_set_thread_limits(self):
        s = self.study

        def declare(**resources):
            s.template("t", ["sh", "-c", "echo $OMP_NUM_THREADS > {o}"], outputs=["o"],
                       resources=resources)

        declare()
        s.use("t", name="t1")
        s.run()
        for same in ({"cores": 1}, {"memory": 10, "seconds": 60}):
            declare(**same)
            self.assertEqual(self.state("t1.o"), "current")
        declare(cores=2)
        self.assertEqual(self.state("t1.o"), "out of date")
        s.run()
        self.assertEqual(self.read("t1.o"), "2\n")

    def test_a_bare_claim_is_assumed_not_current(self):
        self.study.claim("c", "It works")
        self.assertEqual(self.state("c"), "assumed")
        self.assertIn("nothing supports it yet", self.text("trace", "c"))
        self.assertTrue(self.study.check()["current"])
        self.study.judge("d", "So this works", reasoning="obvious", evidence="c", who="me")
        self.assertEqual(self.state("d"), "current")

    def test_check_fails_in_a_script(self):
        self.study.claim("c", "It works")
        self.study.judge("d", "So this works", reasoning="obvious", evidence="c", who="me")
        self.text("check", "d")
        self.study.withdraw("c", "It does not")
        self.assertIn("unsupported", self.text("check", "d", code=1))

    def test_running_a_claim_runs_its_evidence(self):
        self.solver()
        self.study.run("solution4")
        self.study.judge("good", "Fine", reasoning="I looked", evidence="solution4", who="me")
        self.write("matrix.txt", "B")
        self.assertEqual(self.study.run("good")["ran"], ["solve4"])
        self.assertEqual(self.state("good"), "needs review")

    # Planning and reports

    def test_plan_is_json_and_changes_nothing(self):
        self.solver(threads=(4,))
        self.study.run()
        self.solve(8)
        self.threads_claim()
        for _ in range(2):
            plan = self.study.plan("solution8")
            self.assertEqual(json.loads(json.dumps(plan)), {"run": [], "reused": ["solution8"]})
            self.assertEqual(self.state("solution8"), "not run")
        self.assertEqual(self.study.run("solution8")["reused"], ["solution8"])
        self.assertIn("Would run solve8", self.text("plan", "solution8", "--fresh"))
        self.text("plan", "--fresh", code=2)

    def test_a_failed_repeat_is_not_called_up_to_date(self):
        s = self.study
        flag = self.root / "flag"
        s.template("t", ["sh", "-c", f"test ! -e {flag} && echo a > {{o}}"], outputs=["o"])
        s.use("t", name="t1")
        s.run()
        flag.touch()
        shown = self.text("run", "t1.o", "--fresh", code=1)
        self.assertIn("FAILED t1", shown)
        self.assertNotIn("Nothing to do", shown)
        self.assertIn("earlier results are still there", shown)

    def test_a_run_says_what_overlapped(self):
        s = self.study
        gate = self.root / "gate"
        gate.mkdir()
        can_overlap = len(os.sched_getaffinity(0)) > 1
        wait = (
            f"touch {gate}/{{n:value}}; "
            f"if [ {{n:value}} -lt 3 ]; then "
            f"while [ ! -e {gate}/1 ] || [ ! -e {gate}/2 ]; do sleep 0.005; done; "
            f"sleep 0.02; fi; "
            if can_overlap
            else ""
        )
        s.template(
            "nap",
            ["sh", "-c", f"{wait}echo {{n:value}} > {{o}}"],
            outputs=["o"],
            resources={"seconds": 20},
        )
        for n in (1, 2):
            s.use("nap", name=f"nap{n}", inputs={"n": n})
        if can_overlap:
            self.assertEqual(s.run(cores=2)["at_once"], 2)
        s.use("nap", name="nap3", inputs={"n": 3})
        report = s.run(cores=1)
        self.assertEqual((report["ran"][-1], report["at_once"]), ("nap3", 1))
        run = s.show("nap3.o")["run"]
        self.assertGreater(run["max_process_rss_mib"], 0)
        self.assertNotIn("peak_memory", run)
        self.assertEqual(len(run["cpus"]), 1)
        self.assertEqual(s.run()["unchanged"], 3)

    def test_overlap(self):
        def spans(*pairs):
            return [{"facts": {"started": a, "seconds": b - a}} for a, b in pairs]

        self.assertEqual(praxic.study._most_at_once(spans((0, 2), (1, 3), (3, 4))), 2)
        self.assertEqual(praxic.study._most_at_once([{"status": "blocked"}]), 0)

    def test_a_shell_finds_the_programs_of_the_caller(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "praxic-hello").write_text("#!/bin/sh\necho hello")
        (tools / "praxic-hello").chmod(0o755)
        s = self.study
        s.template("t", ["sh", "-c", "praxic-hello > {o}"], outputs=["o"])
        s.use("t", name="t1")
        with mock.patch.dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"):
            self.assertEqual(s.run()["failed"], {})
        self.assertEqual(self.read("t1.o"), "hello\n")

    def test_selected_environment_is_part_of_the_declared_command(self):
        opts = ("template", "build", 'sh -c \'echo "$CMAKE_PREFIX_PATH" > {o}\'', "-o", "o",
                "--env", "CMAKE_PREFIX_PATH")
        with mock.patch.dict(os.environ, CMAKE_PREFIX_PATH="/old modules"):
            self.text(*opts)
        s = self.study
        s.use("build", name="first")
        with mock.patch.dict(os.environ, CMAKE_PREFIX_PATH="/new"):
            self.assertTrue(s.run()["current"])
            self.assertEqual(self.read("first.o"), "/old modules\n")
            self.text(*opts)
        self.assertEqual(self.state("first.o"), "out of date")
        self.assertEqual(s.template_spec("build")["env"], {"CMAKE_PREFIX_PATH": "/new"})
        self.assertEqual(s.run()["ran"], ["first"])
        self.assertEqual(self.read("first.o"), "/new\n")
        with mock.patch.dict(os.environ, CMAKE_PREFIX_PATH="/old modules"):
            self.text(*opts)
        self.assertEqual(s.run()["reused"], ["first.o"])

    def test_literal_text_reaches_the_program_as_one_argument(self):
        s = self.study
        s.template("evaluate", ["python3", "-c",
                                "import sys; out, device = sys.argv[1:]; open(out, 'w').write(device)",
                                "{out}", "{device:value}"], outputs=["out"])
        s.use("evaluate", inputs={"device": praxic.Text("RTX 3050")}, name="first")
        self.assertTrue(s.run()["current"])
        self.assertEqual(self.read("first.out"), "RTX 3050")

    def test_missing_and_worker_controlled_environment_settings_are_rejected(self):
        with mock.patch.dict(os.environ, clear=True):
            for name in ("OMP_NUM_THREADS", "CUDA_VISIBLE_DEVICES", "SLURM_JOB_ID", "TMPDIR"):
                with self.assertRaisesRegex(Error, "controls"):
                    self.study.template("t", "true {o}", outputs=["o"], env={name: "9"})
            with self.assertRaisesRegex(Error, "is not set"):
                self.study.template("t", "true {o}", outputs=["o"], env=["CMAKE_PREFIX_PATH"])

    # Stored copies

    def test_dropping_one_result_keeps_the_bytes_of_another(self):
        s = self.study
        s.file(self.write("a.txt", "a"))
        s.template("copy", "cp {x:path} {y}", outputs=["y"], inputs={"repeat": None})
        for n in (1, 2):
            s.use("copy", name=f"c{n}", inputs={"x": "a.txt", "repeat": n})
        s.run()
        with self.assertRaisesRegex(Error, "share one stored copy"):
            s.drop("c1.y")
        self.assertEqual(self.read("c2.y"), "a")
        self.write("a.txt", "b")
        self.assertEqual(s.drop("c1.y", "c2.y")["bytes"], 1)

    def test_naming_a_dropped_result_brings_it_back(self):
        self.solver()
        self.study.run()
        self.study.drop("solution4")
        self.assertIn("No bytes kept for solution4", self.text("verify", code=1))
        self.assertEqual(self.study.run()["ran"], [])  # it was deleted on purpose
        self.assertEqual(self.study.plan("solution4")["run"], ["solve4"])
        self.assertEqual(self.study.run("solution4")["ran"], ["solve4"])
        self.assertEqual(self.read("solution4"), "A by 4")
        self.text("verify")

    def test_a_lost_copy_of_an_input_comes_back(self):
        self.solver(threads=(4,))
        self.study.run()
        self.copy_of("matrix").unlink()
        self.text("verify", code=1)
        self.assertEqual(self.study.run("solution4")["ran"], [])
        self.text("verify")

    def test_a_large_result_can_be_opened(self):
        self.solver()
        self.study.run()
        with open(self.study.path("solution4")) as source:
            self.assertEqual(source.read(1), "A")
        self.assertEqual(self.text("path", "matrix").strip(), str(self.root / "matrix.txt"))
        copy = self.copy_of("solution4")
        copy.chmod(0o644)
        copy.write_text("other")
        self.assertIn("damaged", self.text("path", "solution4", code=2))
        self.assertEqual(Path(self.text("path", "solve4.threads").strip()).read_text(), "4")
        self.study.claim("c", "It works")
        self.text("path", "c", code=2)

    def test_saved_files_can_be_checked(self):
        self.solver()
        self.study.run()
        self.text("save", "out", "solution4", "timing4=t.txt")
        self.assertEqual((self.root / "out/solution4").read_text(), "A by 4")
        self.text("save", "out", "--check", "solution4", "timing4=t.txt")
        self.write("out/t.txt", "5")
        self.assertIn("Different from the study: t.txt",
                      self.text("save", "out", "--check", "solution4", "timing4=t.txt", code=1))
        self.assertIn("did not come from this study", self.text("save", "out", "timing4=t.txt", code=2))
        self.assertIn("Not there", self.text("save", "out", "--check", code=1))
        with self.assertRaisesRegex(Error, "did not come from this study"):
            self.study.save(".", {"solution4": "matrix.txt"})
        self.assertEqual((self.root / "matrix.txt").read_text(), "A")

    # Handing over

    def test_a_read_only_study_can_be_inspected(self):
        self.solver()
        self.study.run()
        os.utime(self.root / "matrix.txt", (1, 1))
        real = praxic.store.time.time
        (self.study.home / "digests.json").unlink(missing_ok=True)
        self.study.close()
        home = self.root / ".praxic"
        try:
            home.chmod(0o555)
            for name in ("changes", "locks", "blobs"):
                (home / name).chmod(0o555)
            with mock.patch.object(praxic.store.time, "time", lambda: real() + 60):
                for command in (["status"], ["check"], ["trace", "solution4"], ["verify"],
                                ["plan"], ["show", "solution4"], ["read", "solve4.threads"]):
                    if command[0] != "read":
                        self.text(*command)
                self.assertIn("Cannot change this study", self.text("claim", "a", "b", code=2))
        finally:
            home.chmod(0o755)
            for name in ("changes", "locks", "blobs"):
                (home / name).chmod(0o755)

    def test_a_study_moves_together_with_the_files_next_to_it(self):
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder).resolve() / "old"
            (top / "study").mkdir(parents=True)
            (top / "shared.txt").write_text("x")
            with praxic.open_study(top / "study", create=True) as s:
                s.file("near", "../shared.txt")
                s.file("fixed", top / "shared.txt")
            shutil.move(top, top.with_name("new"))
            with praxic.open_study(top.with_name("new") / "study") as s:
                self.assertEqual(s.show("near")["state"], "current")
                self.assertEqual(s.show("fixed")["state"], "missing")
                self.assertEqual(s.read("near"), b"x")

    def other(self):
        folder = self.root / "other"
        folder.mkdir()
        case = Findings()
        case.root, case.study = folder, praxic.open_study(folder, create=True)
        self.addCleanup(case.study.close)
        case.solver()
        case.threads_claim()
        case.study.run()
        case.study.judge("good", "It is fine", reasoning="I looked", evidence="solution8", who="me")
        return case

    def test_import_keeps_what_everything_rests_on(self):
        other, s = self.other(), self.study
        found = s.import_study("other", "o")
        self.assertEqual((found["copies_missing_there"], found["no_longer_there"]), (0, []))
        self.assertTrue(s.check()["current"], s.check())
        self.assertEqual(s.run()["ran"], [])
        self.assertEqual(self.read("o/solution8"), other.study.read("solution8").decode())
        self.assertEqual(self.roots("o/good"), {f"o/{n}" for n in other.roots("good")})
        s.judge("all", "Together", reasoning="It adds up", evidence="o/good", who="me")
        s.withdraw("o/matrix", "Wrong sample")
        self.assertEqual(self.state("all"), "unsupported")
        s.restore("o/matrix")
        s.judge("o/good", reasoning="Another look", evidence="o/solution8", who="me")
        self.assertTrue(s.check("o/good")["current"])

    def test_import_again_after_a_change(self):
        other, s = self.other(), self.study
        s.import_study("other", "o")
        s.judge("all", "Together", reasoning="It adds up", evidence="o/good", who="me")
        other.study.withdraw("matrix", "Wrong sample")
        other.study.remove("timing4", cascade=True)
        found = s.import_study("other", "o")
        self.assertIn("o/timing4", found["no_longer_there"])
        self.assertEqual(self.state("all"), "unsupported")
        runs = s.records.db.execute("SELECT COUNT(*) FROM operation WHERE happened IS NOT NULL").fetchone()[0]
        s.import_study("other", "o")
        self.assertEqual(s.records.db.execute("SELECT COUNT(*) FROM operation WHERE happened IS NOT NULL").fetchone()[0], runs)

    @unittest.skipUnless("PRAXIC_LEAN" in os.environ, "needs Lean")
    def test_a_stale_proof_asks_for_a_proof(self):
        s = self.study
        s.value("x", 1)
        s.claim("small", "x is small", lean="x < 2")
        s.lean_export("proof", {"x": "x", "small": "small"})
        self.write("proof/Main.lean", "import Praxic\nopen Praxic\ntheorem t : small := by\n"
                                      "  unfold small\n  have := x_eq\n  grind\n")
        s.lean_check("proof")
        self.assertEqual(s.status()["next"], [])
        with (self.root / "proof/Main.lean").open("a") as target:
            target.write("\n")
        self.assertEqual(s.status()["next"], ["praxic prove proof"])
        s.lean_check("proof")
        self.assertEqual(s.status()["next"], [])


if __name__ == "__main__":
    sys.exit(unittest.main())

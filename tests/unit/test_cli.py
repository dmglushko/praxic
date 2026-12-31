import io
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from praxic import open_study
from praxic.cli import main
from praxic.graph.records import VERSION
from praxic.workflow import engine
from tests.helpers import StudyCase, downgrade, own, stranded


class CommandLine(StudyCase):
    def closed_pipe(self, *args, error=False, warnings=False):
        # Close before launching so even a short, buffered write meets a
        # pipe with no reader. A race with head could let the whole write fit.
        reader, writer = os.pipe()
        os.close(reader)
        flags = ["-X", "warn_default_encoding"] if warnings else []
        with os.fdopen(writer, "wb") as pipe:
            proc = subprocess.run(
                [sys.executable, *flags, "-m", "praxic", "--root", str(self.root), *args],
                stdout=subprocess.PIPE if error else pipe, stderr=pipe if error or warnings else subprocess.PIPE,
                timeout=15,
            )
        self.assertEqual(proc.returncode, 141, proc)
        if not warnings:
            self.assertEqual(proc.stdout if error else proc.stderr, b"")

    def test_closed_pipe_stops_binary_text_json_and_help_quietly(self):
        self.study.file(self.write("field", "x" * (1 << 20)))
        self.study.value("small", 1)
        for args in (("read", "field"), ("read", "small"), ("list",),
                     ("--json", "show", "field"), ("guide",), ("--help",)):
            with self.subTest(args=args):
                self.closed_pipe(*args)
        self.closed_pipe("read", "absent", error=True)

    def test_head_gets_its_prefix_without_a_traceback(self):
        s = self.study
        data = "x" * (1 << 20)
        s.value("field", data)
        # Trace shortens values but writes the full operation name.
        s.template("copy", "cp {src:path} {out}", outputs=["out"])
        s.use("copy", name=data, inputs={"src": "field"}, outputs={"out": "answer"})
        for args in (("read", "field"), ("show", "field"), ("trace", "answer")):
            with self.subTest(command=args[0]), subprocess.Popen(
                [sys.executable, "-m", "praxic", "--root", str(self.root), *args],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ) as proc:
                # Only head holds the read end while Praxic writes the rest.
                with subprocess.Popen(["head", "-c", "1600"], stdin=proc.stdout, stdout=subprocess.PIPE) as head:
                    proc.stdout.close()
                    prefix, _ = head.communicate(timeout=15)
                    self.assertEqual(head.returncode, 0)
                self.assertEqual(len(prefix), 1600)
                self.assertTrue(prefix.endswith(b"x" * 1000))
                self.assertEqual(proc.wait(timeout=15), 141)
                self.assertEqual(proc.stderr.read(), b"")

    def test_closing_the_pipe_during_a_run_does_not_interrupt_either_step(self):
        ready, go = self.root / "ready", self.root / "go"
        for path in (ready, go):
            os.mkfifo(path)
        s = self.study
        command = f'echo $$ > "{ready}"; read answer < "{go}"; echo done > {{out}}'
        s.template("first", ["sh", "-c", command], outputs=["out"])
        s.use("first", name="one")
        s.template("next", "cp {src:path} {out}", outputs=["out"])
        s.use("next", name="two", inputs={"src": "one.out"})
        # Encoding warnings go to the same pipe as the final report. One
        # arrives just as Praxic records the first command's result.
        with (ready.open("r+b", buffering=0) as reader, go.open("r+b", buffering=0) as writer,
              subprocess.Popen(
                  [sys.executable, "-X", "warn_default_encoding", "-m", "praxic",
                   "--root", str(self.root), "run", "--cores", "1"],
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
              ) as proc):
            try:
                self.assertTrue(select.select([reader], [], [], 10)[0])
                child = int(reader.readline())
                status = Path(f"/proc/{child}/status").read_text()
                ignored = int(status.split("SigIgn:")[1].split()[0], 16)
                self.assertFalse(ignored & (1 << (signal.SIGPIPE - 1)))
            finally:
                proc.stdout.close()
                writer.write(b"go\n")
            code = proc.wait(timeout=15)
        self.assertEqual(s.read("one.out"), b"done\n")
        self.assertEqual(s.read("two.out"), b"done\n")
        self.assertEqual(s.status()["running"], [])
        self.assertEqual(code, 141)

    def test_collect_save_and_import_finish_even_if_the_reader_has_gone(self):
        self.solver(threads=(4,))
        s = self.study
        batch = stranded(s)
        engine.work(batch)
        self.closed_pipe("collect", batch.name, warnings=True)
        self.assertEqual(s.read("solution4"), b"A by 4")
        self.assertFalse(batch.exists())
        self.closed_pipe("save", "export", "solution4", warnings=True)
        self.assertEqual((self.root / "export" / "solution4").read_bytes(), b"A by 4")
        with open_study(self.root / "other", create=True) as other:
            other.value("copied", "yes")
        self.closed_pipe("import", "other", "trial", warnings=True)
        self.assertEqual(s.read("trial/copied"), b"yes")

    def test_closed_pipe_keeps_the_undelivered_failure(self):
        s = self.study
        s.template("fail", "false {x}", outputs=["x"])
        s.use("fail", name="bad")
        batch = stranded(s)
        engine.work(batch)
        self.closed_pipe("collect", batch.name)
        self.assertIn("bad", self.call("collect", code=1)[batch.name]["failed"])
        self.assertEqual(self.call("collect"), {})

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
        self.call("template", "scale", "python3 {code:path} {by:value} {x:path=x.txt} {y}", "-o", "y=y.txt",
                  "-i", "repeat=", "-r", "seconds=30")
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

    def test_shell_hint_precedes_submission_and_preserves_a_literal_operator(self):
        error = self.call("template", "t", "echo hello > {out}", "-o", "out", code=2)["error"]
        self.assertIn("bash -c", error)
        self.assertIn("quote '>'", error)
        self.call("template", "t", "echo '>'", "-o", "out")
        self.assertEqual(self.call("show", "t")["template"]["argv"], ["echo", ">"])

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

    def test_trace_compares_the_program_that_ran_with_its_build(self):
        s = self.study
        s.value("source", '#!/bin/sh\necho first > "$1"\n')
        s.template("build", "cp {src:path} {bin}", outputs=["bin"])
        s.use("build", inputs={"src": "source"}, outputs={"bin": "tool"})
        s.template("measure", "{exe:path} {out}", outputs=["out"])
        s.use("measure", inputs={"exe": "tool"}, outputs={"out": "answer"})
        self.assertTrue(s.run("answer")["current"])
        facts = s.show("answer")["run"]
        first = facts["program"]["digest"]
        trace = self.call("trace", "answer")
        self.assertEqual(trace["steps"]["tool"]["rests_on"], ["source"])
        labels = "\n".join(trace["environment_not_declared"])
        self.assertNotIn("in-exe", labels)
        self.assertIn(facts["host"], labels)
        self.assertIn(s.show("tool")["run"]["program"]["path"], labels)
        self.assertNotIn("in-exe", self.text("trace", "answer"))
        self.assertIn("in-exe", self.text("trace", "answer", "--levels", "1"))

        s.value("source", '#!/bin/sh\necho second > "$1"\n')
        s.run("tool")
        second = s.show("tool")["digest"]
        self.assertNotEqual(first, second)
        self.assertEqual(s.read("answer"), b"first\n")
        changed = self.call("trace", "answer")
        self.assertEqual(changed["state"], "out of date")
        text = self.text("trace", "answer")
        for detail in ("in-exe", "digest differs", "tool", first[:12], second[:12]):
            self.assertIn(detail, text)
            self.assertIn(detail, "\n".join(changed["environment_not_declared"]))
        self.call("run", "answer")
        self.assertNotIn("in-exe", self.text("trace", "answer"))

    def test_inline_text_is_independent_of_named_data_and_of_a_clone(self):
        self.call("value", "gpu", '"named device"')
        # A file input makes even empty strings observable without shell quoting.
        self.call("template", "evaluate", "cp {device:path} {out}", "-o", "out")
        self.call("use", "evaluate", "--name", "a", "-i", 'device:="RTX 3050"')
        self.call("clone", "a", "b")
        self.call("clone", "a", "literal", "-i", 'device:="gpu"')
        self.call("clone", "a", "ref", "-i", "device=gpu")
        self.call("clone", "a", "empty", "-i", 'device:=""')
        self.call("value", "a.device", '"changed"')
        self.call("run")
        self.assertEqual(self.call("read", "a.out"), "changed")
        self.assertEqual(self.call("read", "b.out"), "RTX 3050")
        self.assertEqual(self.call("read", "literal.out"), "gpu")
        self.assertEqual(self.call("read", "ref.out"), "named device")
        self.assertEqual(self.call("read", "empty.out"), "")

    def test_explicit_input_named_like_an_inline_value_stays_shared_after_cloning(self):
        self.call("template", "t", "cp {device:path} {out}", "-o", "out")
        self.call("value", "a.device", '"first"')
        self.call("use", "t", "--name", "a", "-i", "device=a.device")
        self.write("saved", "untouched")
        self.call("file", "b.device", "saved")
        clone = self.call("clone", "a", "b")
        self.assertEqual(clone["inputs"]["device"], "a.device")
        self.call("value", "a.device", '"edited"')
        self.call("run")
        self.assertEqual(self.call("read", "b.out"), "edited")
        self.assertEqual(self.call("show", "b.device")["path"], "saved")

    def test_inline_input_cannot_replace_an_unrelated_source(self):
        self.call("template", "t", "cp {device:path} {out}", "-o", "out")
        self.call("use", "t", "--name", "a", "-i", 'device:="first"')
        self.write("saved", "untouched")
        self.call("file", "b.device", "saved")
        self.assertIn("b.device", self.call("clone", "a", "b", code=2)["error"])
        self.assertIn("b.device", self.call("use", "t", "--name", "b", "-i", 'device:="x"', code=2)["error"])
        self.assertEqual(self.call("show", "b.device")["path"], "saved")
        self.assertEqual(self.call("read", "b.device"), "untouched")

    def test_old_study_stays_readable_until_a_write_and_old_names_are_shared(self):
        self.call("template", "t", "cp {device:path} {out}", "-o", "out")
        self.call("value", "a.device", '"first"')
        self.call("use", "t", "--name", "a", "-i", "device=a.device")
        downgrade(self.study, 9)
        self.call("plan")
        self.call("verify")
        self.call("use", "t", "--name", "a", "-i", 'device:="other"', code=2)
        self.assertFalse((self.study.home / "changes").exists())
        self.assertEqual(self.call("clone", "a", "b")["inputs"]["device"], "a.device")
        self.assertEqual(self.study.check()["problems"].keys(), {"a.out", "b.out"})
        self.assertEqual(self.study.records.version, VERSION)
        self.assertEqual(self.call("read", "a.device"), "first")

    def test_unknown_study_format_suggests_a_compatible_environment(self):
        with self.study.records.edit():
            self.study.records.db.execute(f"PRAGMA user_version={VERSION + 1}")
        self.assertIn(f"environment that supports format {VERSION + 1}", self.call("check", code=2)["error"])

    def test_import_keeps_inline_ports(self):
        self.call("template", "t", "cp {device:path} {out}", "-o", "out")
        self.call("use", "t", "--name", "a", "-i", 'device:="first"')
        self.call("use", "t", "--name", "a", "-i", 'device:="second"')
        shutil.copytree(self.root / ".praxic", self.root / "other" / ".praxic")
        self.study.import_study("other", "x")
        self.call("clone", "x/a", "b")
        self.call("value", "x/a.device", '"updated"')
        self.assertEqual(self.call("read", "b.device"), "second")

    def test_verify_reports_a_change_that_prevents_opening(self):
        self.study.value("x", 1)
        path = self.study.records.files.path(1)
        path.write_bytes(b"short")
        self.assertFalse(self.call("verify", code=1)["intact"])
        self.assertIn("backup", self.text("verify", code=1))
        self.assertIn("damaged", self.call("status", code=2)["error"])

    def test_verify_finds_a_damaged_copy(self):
        self.solver()
        self.text("run")
        self.assertIn("intact", self.text("verify"))
        path = self.study.blobs.path(self.study.show("solution4")["digest"])
        path.chmod(0o644)
        path.write_text("other")
        self.assertIn("solution4", self.text("verify", code=1))

    def test_verify_a_transfer_with_stored_bytes_but_no_sources(self):
        self.solver(threads=(4,))
        self.study.run()
        original, self.root = self.root, self.root / "transfer"
        shutil.copytree(original / ".praxic", self.root / ".praxic")
        report = self.call("verify", code=1)
        self.assertTrue(report["intact"])
        self.assertFalse(report["data_complete"])
        self.assertEqual(report["missing_sources"], {"matrix": "matrix.txt", "solver.py": "solver.py"})
        self.assertIn("matrix.txt", self.text("verify", code=1))
        shutil.copy(original / "solver.py", self.root)
        self.write("matrix.txt", "changed")
        self.assertTrue(self.call("verify")["data_complete"])
        self.assertFalse(self.call("check", code=1)["current"])

    def test_a_failed_run_has_its_own_exit_code(self):
        self.call("template", "t", "false {o}", "-o", "o")
        self.call("use", "t", "--name", "t1")
        self.assertIn("t1", self.call("run", code=1)["failed"])

    def test_collect_keeps_failures_and_full_logs_after_another_collect_and_clean(self):
        s = self.study
        s.template("fail", ["sh", "-c", "echo first; head -c 5000 /dev/zero; echo last; exit 23",
                            "{x}"], outputs=["x"])
        s.use("fail", outputs={"x": "broken"}, name="fail1")
        self.upper("broken", "later")
        batch = stranded(s)
        engine.work(batch)
        report = self.call("collect", code=1)[batch.name]
        self.assertEqual(report["failed"]["fail1"]["error"], "Exit status 23")
        self.assertEqual(report["blocked"], ["make-later"])
        self.assertNotIn("first", report["failed"]["fail1"]["log"])
        self.assertEqual(self.call("collect"), {})
        self.call("clean")
        self.assertEqual(self.call("collect", batch.name, code=1)[batch.name], report)
        log, = (self.root / report["archive"] / "logs").glob("0-*")
        self.assertTrue(log.read_bytes().startswith(b"first"))
        self.assertIn("last", self.text("collect", batch.name, code=1))

    def test_collect_while_running_and_after_early_exit(self):
        self.solver(threads=(4,))
        s = self.study
        batch = s._batch(s._plan())
        live = self.call("collect", batch.name, code=1)[batch.name]
        self.assertTrue(live["running"])
        self.assertNotIn("archive", live)
        own(s, batch)
        ended = self.call("collect", batch.name, code=1)[batch.name]
        self.assertFalse(ended["running"])
        self.assertEqual(ended["unfinished"], ["solve4"])
        self.assertEqual(self.call("run")["ran"], ["solve4"])
        self.assertEqual(self.call("collect", batch.name, code=1)[batch.name], ended)
        self.assertTrue(self.call("check")["current"])

    def test_completed_work_and_reuse_stay_in_the_final_report(self):
        self.solver(threads=(4, 8))
        s = self.study
        s.value("solve8.threads", 4)
        batch = s._batch(s._plan())
        engine.work(batch)
        live = self.call("collect", code=1)[batch.name]
        self.assertTrue(live["reused"])
        own(s, batch)
        final = self.call("collect", batch.name)[batch.name]
        self.assertEqual(final["reused"], live["reused"])
        self.assertEqual(final["ran"], live["ran"])
        self.assertEqual(self.call("collect", batch.name)[batch.name], final)

    def test_failed_output_delivery_leaves_a_notice_for_the_next_command(self):
        s = self.study
        s.template("fail", "false {x}", outputs=["x"])
        s.use("fail", name="bad")
        for command in ("collect", "submit", "run"):
            if command != "run":
                engine.work(stranded(s))
            before = set((s.home / "history").glob("*"))
            with mock.patch("builtins.print", side_effect=BrokenPipeError), self.assertRaises(BrokenPipeError):
                main(["--root", str(self.root), command])
            archived, = set((s.home / "history").glob("*")) - before
            self.assertIn(archived.name, self.call("run", code=2)["error"])
            self.assertEqual(self.call("collect"), {})
            self.assertIn("bad", self.call("collect", archived.name, code=1)[archived.name]["failed"])

    def test_partial_archive_is_reported_again_after_the_collector_is_interrupted(self):
        s = self.study
        s.template("fail", "false {x}", outputs=["x"])
        s.use("fail", name="bad")
        batch = stranded(s)
        engine.work(batch)
        archive = s.batches._archive

        def interrupted(folder, report):
            archive(folder, report)
            raise KeyboardInterrupt

        with mock.patch.object(s.batches, "_archive", interrupted), self.assertRaises(KeyboardInterrupt):
            s.collect(batch.name)
        self.assertIn("bad", self.call("collect", code=1)[batch.name]["failed"])
        self.assertEqual(self.call("collect"), {})

    def test_implicit_collection_does_not_hide_or_repeat_a_failure(self):
        self.study.template("fail", "false {x}", outputs=["x"])
        self.study.use("fail", name="bad")
        for command in ("run", "submit"):
            batch = stranded(self.study)
            engine.work(batch)
            self.assertIn(f"praxic collect {batch.name}", self.call(command, code=2)["error"])
            self.assertIn("bad", self.call("collect", batch.name, code=1)[batch.name]["failed"])
        self.assertIn("no batch", self.call("collect", "unknown", code=2)["error"])


class View(StudyCase):
    def test_text_cannot_break_out_of_the_page(self):
        from praxic.view import page

        self.study.claim("c", "</script><script>alert(1)</script>")
        self.assertNotIn("</script><script>alert", page(self.study))

    def test_edges_follow_the_map(self):
        from praxic.view import model

        self.solver()
        self.threads_claim()
        graph = model(self.study)
        kinds = {(e["from"], e["to"]): e["kind"] for e in graph["edges"]}
        self.assertEqual(kinds["solve8.threads", "solve8"], "skipped")
        self.assertEqual(kinds["no-threads", "solve8"], "used")
        self.assertIn("no-threads", graph["outputs"]["solution8"]["follows"])
        self.assertNotIn("no-threads", graph["outputs"]["timing8"]["follows"])


if __name__ == "__main__":
    unittest.main()

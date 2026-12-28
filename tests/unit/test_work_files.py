"""Names visible to a command, including the seven collisions in the GPU studies."""

import io
import json
import tarfile
from contextlib import redirect_stdout

from praxic.cli import main
from praxic.store import Error
from tests.helpers import StudyCase


class WorkFiles(StudyCase):
    def call(self, *args, code=0):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--root", str(self.root), *args]), code)
        return out.getvalue()

    def archive(self, name, member):
        with tarfile.open(self.root / name, "w:gz") as tar:
            if "/" in member:
                folder = tarfile.TarInfo(member.split("/")[0])
                folder.type = tarfile.DIRTYPE
                tar.addfile(folder)
            info = tarfile.TarInfo(member)
            info.size = 2
            tar.addfile(info, io.BytesIO(b"ok"))
        self.study.file(name)

    def test_build_scripts_can_create_the_directory_named_after_an_archive(self):
        for label, port, member in (("solver", "driver", "attach.cmake"),
                                    ("tracer", "source", "CMakeLists.txt"),
                                    ("milestone", "driver", "main.cpp")):
            with self.subTest(label=label):
                self.archive(label + ".tgz", member)
                script = f'mkdir {port} && tar xf "$1" -C {port} && cp {port}/{member} "$2"'
                self.study.template(label, ["sh", "-c", script, "sh", f"{{{port}:path}}", "{out}"],
                                    outputs=["out"])
                self.study.use(label, inputs={port: label + ".tgz"}, outputs={"out": label})
                self.assertFalse(self.study.run(label)["failed"])
                self.assertEqual(self.study.read(label), b"ok")

    def test_unpacking_inputs_preserves_the_archive_for_both_checksums(self):
        self.archive("stacks.tgz", "inputs/stack")
        for label in ("direct", "workflow"):
            with self.subTest(label=label):
                self.study.template(label, ["sh", "-ec", 'tar xf "$1"; sha256sum "$1" > "$2"',
                                            "sh", "{inputs:path}", "{digest}"], outputs=["digest"])
                self.study.use(label, inputs={"inputs": "stacks.tgz"}, outputs={"digest": label})
                self.assertFalse(self.study.run(label, fresh=True)["failed"])
                self.assertEqual(self.study.read(label).decode().split()[0],
                                 self.study.show("stacks.tgz")["digest"])

    def test_build_script_and_plain_plan_leave_room_for_directories(self):
        s = self.study
        s.file(self.write("compile.sh", 'mkdir build && cp "$1" build/data && cp build/data "$2"'))
        s.file(self.write("plan.txt", "ok"))
        s.template("compile", "sh {build:path} {plan:path} {binary}", outputs=["binary"])
        s.use("compile", inputs={"build": "compile.sh", "plan": "plan.txt"}, outputs={"binary": "bin"})
        s.template("profile", ["sh", "-c", 'mkdir trace && cp "$1" "$2"', "sh", "{trace:path}", "{out}"],
                   outputs=["out"])
        s.use("profile", inputs={"trace": "plan.txt"}, outputs={"out": "profiled"})
        self.assertFalse(s.run()["failed"])
        self.assertEqual((s.read("bin"), s.read("profiled")), (b"ok", b"ok"))

    def test_plan_and_failed_command_show_actual_names_and_keep_source_paths(self):
        self.write("original.txt", "ok")
        self.call("file", "plan", "original.txt")
        self.call("template", "hardcoded", """sh -c 'cat trace > "$2"' sh {trace:path} {out}""",
                  "-o", "out")
        self.call("use", "hardcoded", "-i", "trace=plan", "-o", "out=result")
        files = {"hardcoded:result": {"trace": "in-trace", "out": "out-out"}}
        self.assertEqual(json.loads(self.call("--json", "plan"))["work_files"], files)
        self.assertIn("in-trace", self.call("plan"))
        self.assertIn("in-trace", self.call("run", code=1))
        self.assertIn("original.txt", self.call("trace", "result"))
        self.assertEqual(json.loads(self.call("--json", "verify"))["sources"]["plan"], "original.txt")
        self.call("template", "hardcoded", """sh -c 'cat trace > "$2"' sh {trace:path=trace} {out}""",
                  "-o", "out=out")
        self.call("run")
        self.assertEqual(self.study.read("result"), b"ok")
        (self.root / "original.txt").unlink()
        self.assertIn("original.txt", self.call("verify", code=1))

    def test_automatic_output_argument_leaves_the_directory_free(self):
        self.call("template", "make", """sh -c 'mkdir build && echo yes > "$1"' sh {build}""",
                  "-o", "build")
        self.call("use", "make", "-o", "build=made")
        self.assertIn("out-build", self.call("plan"))
        self.call("run")
        self.assertEqual(self.study.read("made"), b"yes\n")
        self.call("template", "fixed", "touch log", "-o", "log")
        self.call("use", "fixed", "-o", "log=logged")
        self.call("run")
        self.assertEqual(self.study.read("logged"), b"")

    def test_old_automatic_names_survive_redeclaration_and_source_rename(self):
        s = self.study
        s.file("plan", self.write("plan.txt", "ok"))
        command = ["sh", "-c", 'echo "$1 $2" > "$2"', "sh", "{trace:path}", "{out}"]
        s.template("old", command, outputs=["out"])
        # The old writer stored its resolved names in the template. Use its exact record.
        with s.edit():
            row = s.records.data["template old"]
            spec = json.loads(row["command"])
            spec["files"]["trace"] = "trace"
            spec["outputs"]["out"] = "out"
            s.records.put_data("template old", command=json.dumps(spec))
        s.use("old", inputs={"trace": "plan"}, outputs={"out": "first"})
        s.run()
        self.assertEqual(s.read("first"), b"trace out\n")
        s.template("old", command, outputs=["out"])
        s.file("plan", self.write("renamed.csv", "ok"))
        self.assertEqual(s.plan()["run"], [])
        self.assertEqual(s.run()["ran"], [])
        s.clone("old:first", name="again")
        self.assertEqual(s.run()["ran"], [])
        self.assertEqual(s.read("again.out"), b"trace out\n")
        s.template("new", command, outputs=["out"])
        s.use("new", inputs={"trace": "plan"}, outputs={"out": "second"})
        self.assertEqual(s.run()["ran"], ["new:second"])
        self.assertEqual(s.read("second"), b"in-trace out-out\n")

    def test_prefixed_names_still_cannot_replace_other_files(self):
        with self.assertRaisesRegex(Error, "in-trace"):
            self.study.template("t", "cp {trace:path} {file}", outputs={"file": "in-trace"})
        with self.assertRaisesRegex(Error, "out-file"):
            self.study.template("t", "cp {trace:path=out-file} {file}", outputs=["file"])


class CommandArguments(StudyCase):
    def test_bare_operators_are_refused_before_saving_the_template(self):
        for command in ("cp {exe:path} app && ./app {out}",
                        "cp {exe:path} check && chmod +x check && ./check {stack:path} > {out}",
                        "python3 {model:path} > {out}",
                        "python3 {code:path} > {out} && other >> {out}",
                        "cat {plan:path} | sort", "one ; two", "one || two", "one 2>&1"):
            with self.subTest(command=command):
                with self.assertRaisesRegex(Error, "shell.*bash -c.*literal"):
                    self.study.template("bad", command, outputs=["out"])
        self.assertEqual(self.study.templates(), [])

    def test_quoted_and_explicit_arguments_are_literal(self):
        for i, command in enumerate((r"""echo '&&' "|" \> ';' '2>&1' a>b""",
                                     ["echo", "&&", "|", ">", ";", "2>&1", "a>b"])):
            name = f"literal{i}"
            self.study.template(name, command, outputs=["log"])
            self.assertEqual(self.study.template_spec(name)["argv"],
                             ["echo", "&&", "|", ">", ";", "2>&1", "a>b"])

    def test_shell_script_with_positional_arguments_runs(self):
        s = self.study
        s.template("ok", """bash -c 'test -f "$1" && cat "$1" | sort > "$2"' bash {data:path} {out}""",
                   outputs=["out"])
        s.value("source", "two\none\n")
        s.use("ok", inputs={"data": "source"}, outputs={"out": "sorted"})
        self.assertFalse(s.run()["failed"])
        self.assertEqual(s.read("sorted"), b"one\ntwo\n")

    def test_a_bad_edit_preserves_the_previous_template(self):
        s = self.study
        s.template("ok", "touch {out}", outputs=["out"])
        for command in ("echo > {out}", "echo '"):
            with self.assertRaises(Error):
                s.template("ok", command, outputs=["out"])
        self.assertEqual(s.template_spec("ok")["argv"], ["touch", "{out}"])

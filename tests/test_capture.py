import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from praxic_evidence import capture
from praxic_evidence.store import Error, Store
from tests.record_damage import remove_record

PYTHON = sys.executable


class Crash(BaseException):
    """Simulates the recorder dying after the program ran."""


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.store.init()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text, mode=0o644):
        path = self.root / name
        path.write_text(text)
        path.chmod(mode)
        return path

    def python(self, source, **kwargs):
        return capture.run(self.store, "s1", [PYTHON, "-c", source], cwd=self.root, **kwargs)

    def kinds(self):
        return sorted(self.store.get(i)["kind"] for i in self.store.ids())

    def assert_error(self, code, fn, *args, **kwargs):
        with self.assertRaises(Error) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_success_records_chain_and_provenance(self):
        self.write("main.py", "print('x')\n")
        self.write("data.json", '{"a": 1}')
        result = self.python(
            "import sys; print('out'); print('err', file=sys.stderr)",
            code=["main.py"],
            inputs=["data.json"],
            conditions={"seed": 7},
        )
        self.assertEqual(
            (result["status"], result["exit_code"], result["duplicate"]), ("succeeded", 0, False)
        )
        request = self.store.get(result["request"])
        execution = self.store.get(result["execution"])
        attempt = self.store.get(execution["attempt"])
        self.assertEqual(request["argv"][0], PYTHON)
        self.assertEqual(request["cwd"], str(self.root))
        self.assertEqual(request["environment"], capture.ENVIRONMENT)
        self.assertEqual(request["conditions"], {"seed": 7})
        with open(os.path.realpath(PYTHON), "rb") as handle:
            self.assertEqual(
                request["executable_digest"], hashlib.sha256(handle.read()).hexdigest()
            )
        self.assertEqual(self.store.blob(request["code"][0]["blob"]), b"print('x')\n")
        self.assertEqual(request["inputs"][0]["path"], "data.json")
        self.assertEqual(attempt["parents"], [request["id"]])
        self.assertEqual(execution["parents"], sorted([request["id"], attempt["id"]]))
        self.assertGreater(execution["elapsed_ns"], 0)
        self.assertEqual(execution["stdout_bytes"], 4)
        stdout = self.store.get(result["stdout"])
        self.assertEqual(
            (stdout["origin"], stdout["stream"], stdout["parents"]),
            ("captured", "stdout", [execution["id"]]),
        )
        self.assertEqual(capture.read_artifact(self.store, stdout), b"out\n")
        self.assertEqual(
            capture.read_artifact(self.store, self.store.get(result["stderr"])), b"err\n"
        )

    def test_environment_is_not_inherited(self):
        with mock.patch.dict(os.environ, {"PRAXIC_SECRET": "leak"}):
            result = self.python("import os, json; print(json.dumps(sorted(os.environ)))")
        text = capture.read_artifact(self.store, self.store.get(result["stdout"])).decode()
        self.assertNotIn("PRAXIC_SECRET", text)

    def test_failure_is_recorded_but_not_evidence(self):
        result = self.python("import sys; print('partial'); sys.exit(3)")
        self.assertEqual((result["status"], result["exit_code"]), ("failed", 3))
        self.assert_error(
            "unsuccessful_execution",
            capture.read_artifact,
            self.store,
            self.store.get(result["stdout"]),
        )

    def test_timeout_kills_program(self):
        started = time.monotonic()
        result = self.python("import time; print('start', flush=True); time.sleep(30)", timeout=0.3)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((result["status"], result["exit_code"]), ("timeout", None))
        execution = self.store.get(result["execution"])
        self.assertIsNotNone(execution["signal"])
        self.assertEqual(self.store.blob(execution["stdout_blob"]), b"start\n")

    def test_slow_timeout_hook_preserves_the_full_pipe_drain_window(self):
        proc = mock.Mock()
        output = self.enterContext(capture._diagnostics())
        writers = {}
        for name in capture.STREAMS:
            reader, writer = os.pipe()
            setattr(proc, name, self.enterContext(os.fdopen(reader, "rb")))
            writers[name] = self.enterContext(os.fdopen(writer, "wb", buffering=0))
        clock = mock.Mock()
        clock.monotonic_ns.return_value = 0

        def cancel():
            clock.monotonic_ns.return_value += capture.GRACE_NS + 1
            writers["stderr"].write(b"last diagnostic")
            for writer in writers.values():
                writer.close()

        # A pipe read can return only part of the buffered diagnostics.
        read = os.read
        with (
            mock.patch.object(capture, "time", clock),
            mock.patch.object(capture, "_kill"),
            mock.patch.object(capture.os, "read", side_effect=lambda fd, n: read(fd, min(n, 4))),
        ):
            self.assertTrue(capture._collect(proc, 0, output, on_timeout=cancel))
        stream, seen = output["stderr"]
        stream.seek(0)
        self.assertEqual((stream.read(), seen), (b"last diagnostic", 15))

    def test_linux_decides_argument_limits(self):
        result = capture.run(self.store, "s1", ["/bin/true"] + ["a"] * 4096, cwd=self.root)
        self.assertEqual(result["status"], "succeeded")
        # No one string is too long here, but the aggregate exceeds ARG_MAX.
        count = os.sysconf("SC_ARG_MAX") // 1024 + 1
        result = capture.run(self.store, "s1", ["/bin/true"] + ["x" * 1024] * count, cwd=self.root)
        self.assertEqual(result["status"], "launch_failed")
        self.assertIn("E2BIG", self.store.get(result["execution"])["error"])

    def test_large_diagnostics_stream_into_storage(self):
        size = 1 << 20
        with mock.patch.object(self.store, "put_blob", side_effect=AssertionError("full read")):
            result = self.python(
                f"import sys; sys.stdout.write('o'*{size}); sys.stderr.write('e'*{size})"
            )
        run = self.store.get(result["execution"])
        for name, byte in (("stdout", b"o"), ("stderr", b"e")):
            self.assertEqual(run[name + "_bytes"], size)
            self.assertFalse(run[name + "_truncated"])
            self.assertEqual(self.store.blob(run[name + "_blob"]), byte * size)

    def test_output_is_bounded(self):
        with mock.patch.object(capture, "MAX_STREAM_BYTES", 10):
            result = self.python("print('a' * 100)")
        execution = self.store.get(result["execution"])
        self.assertEqual((execution["stdout_bytes"], execution["stdout_truncated"]), (101, True))
        self.assertEqual(len(self.store.blob(execution["stdout_blob"])), 10)
        self.assert_error(
            "truncated_output", capture.read_artifact, self.store, self.store.get(result["stdout"])
        )

    def test_token_returns_existing_result_without_running_again(self):
        source = "open('count', 'a').write('x'); print('ran')"
        first = self.python(source, token="t1")
        second = self.python(source, token="t1")
        self.assertEqual((self.root / "count").read_text(), "x")
        self.assertTrue(second["duplicate"])
        self.assertEqual(
            {k: v for k, v in first.items() if k != "duplicate"},
            {k: v for k, v in second.items() if k != "duplicate"},
        )
        self.assert_error("token_conflict", self.python, "print('other')", token="t1")
        self.assertEqual((self.root / "count").read_text(), "x")

    def test_without_token_each_call_runs(self):
        source = "open('count', 'a').write('x')"
        first, second = self.python(source), self.python(source)
        self.assertNotEqual(first["request"], second["request"])
        self.assertNotEqual(first["execution"], second["execution"])
        self.assertEqual((self.root / "count").read_text(), "xx")

    def test_receipt_must_name_the_request_it_answers(self):
        source = "print('resumed')"
        with mock.patch.object(capture, "_execute", side_effect=Crash), self.assertRaises(Crash):
            self.python(source, token="submitted")
        (request,) = self.store.ids()
        other = self.store.add("request", "s1", {})["id"]
        for kind in ("attempt", "execution"):
            self.store.add(kind, "s1", {"request": other}, parents=[other, request])
        result = self.python(source, token="submitted")
        self.assertEqual(result["request"], request)
        self.assertEqual(result["status"], "succeeded")

    def test_partial_export_cannot_make_a_token_launch_twice(self):
        source = "open('count', 'a').write('x')"
        result = self.python(source, token="submitted")
        remove_record(self.store, result["request"])
        self.assert_error("corrupt", self.python, source, token="submitted")
        self.assertEqual((self.root / "count").read_text(), "x")

    def test_require_explicit_interpreter(self):
        self.write("script", "#!/usr/bin/env python3\n", mode=0o755)
        self.assert_error(
            "implicit_runtime", capture.run, self.store, "s1", ["./script"], cwd=self.root
        )

    def test_token_distinguishes_boolean_from_integer(self):
        self.python("pass", token="t", conditions={"seed": 1})
        self.assert_error(
            "token_conflict", self.python, "pass", token="t", conditions={"seed": True}
        )

    def test_crash_after_launch_has_unknown_outcome(self):
        source = "open('count', 'a').write('x')"
        real_add = self.store.add

        def add(kind, *args, **kwargs):
            if kind == "execution":
                raise Crash()
            return real_add(kind, *args, **kwargs)

        with mock.patch.object(self.store, "add", side_effect=add), self.assertRaises(Crash):
            self.python(source, token="t2")
        self.assertEqual(self.kinds(), ["attempt", "request"])
        result = self.python(source, token="t2")
        self.assertEqual(
            (result["status"], result["duplicate"], result["stdout"]),
            ("unknown_outcome", True, None),
        )
        self.assertEqual((self.root / "count").read_text(), "x")
        self.assertEqual(self.python(source, token="t2")["execution"], result["execution"])

    def test_retry_of_links_previous_execution(self):
        first = self.python("import sys; sys.exit(1)")
        second = self.python("print('ok')", retry_of=first["execution"])
        request = self.store.get(second["request"])
        self.assertEqual(request["retry_of"], first["execution"])
        self.assertIn(first["execution"], request["parents"])
        self.assert_error("wrong_kind", self.python, "pass", retry_of=first["request"])

    def test_invalid_requests_write_no_records(self):
        self.assert_error(
            "invalid_argument",
            capture.run,
            self.store,
            "s1",
            ["python3", "-c", "pass"],
            cwd=self.root,
        )
        self.assert_error("not_found", self.python, "pass", inputs=["missing.txt"])
        self.write("real.txt", "x")
        os.symlink("real.txt", self.root / "link.txt")
        self.assert_error("unsafe_path", self.python, "pass", inputs=["link.txt"])
        self.write("script.sh", "#!/bin/sh\n", mode=0o644)
        self.assert_error(
            "not_executable", capture.run, self.store, "s1", ["./script.sh"], cwd=self.root
        )
        self.assert_error("invalid_value", self.python, "pass", conditions={"x": 1.5})
        self.assertEqual(self.store.ids(), [])

    def test_launch_failure_is_recorded(self):
        self.write("garbage", "\x00\x01not a program", mode=0o755)
        result = capture.run(self.store, "s1", ["./garbage"], cwd=self.root)
        self.assertEqual(
            (result["status"], result["stdout"], result["exit_code"]), ("launch_failed", None, None)
        )
        self.assertIn("OSError", self.store.get(result["execution"])["error"])

    def test_import_file(self):
        path = self.write("ref.json", '{"value": 100}')
        artifact = capture.import_file(self.store, "s1", path)
        self.assertEqual(
            (artifact["origin"], artifact["execution"], artifact["source"]),
            ("imported", None, str(path)),
        )
        self.assertEqual(capture.read_artifact(self.store, artifact), b'{"value": 100}')
        self.assertEqual(self.store.blob_size(artifact["blob"]), path.stat().st_size)

    def test_read_artifact_rejects_mismatched_records(self):
        result = self.python("print('ok')")
        stdout = self.store.get(result["stdout"])
        forged = dict(stdout, blob=self.store.put_blob(b"102\n"))
        self.assert_error("record_mismatch", capture.read_artifact, self.store, forged)
        fields = {
            k: v for k, v in forged.items() if k not in ("id", "schema", "kind", "study", "parents")
        }
        stored = self.store.add("artifact", "s1", fields, parents=[result["execution"]])
        self.assert_error("invalid_record", capture.read_artifact, self.store, stored)


if __name__ == "__main__":
    unittest.main()

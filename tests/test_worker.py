import fcntl
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from praxic_evidence import capture, worker
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store, digest

PYTHON = sys.executable
REPO = Path(__file__).resolve().parents[1]
STUDY = "s1"
_EXECUTABLE = capture._executable(PYTHON)


def wait_for(predicate, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def gone(pid):
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rpartition(")")[2].split()[0] in ("Z", "X")
    except (FileNotFoundError, ProcessLookupError):
        # Linux can reap the process after opening /proc/<pid>/stat but before read().
        return True


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.store.init()
        self.run_record = self.store.add("workflow_run", STUDY, {"run_id": "r1"})
        self.steps = 0

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, source, *, files=None, outputs=(), args=(), timeout_ms=20_000, **changes):
        self.steps += 1
        target, executable_digest = _EXECUTABLE
        fields = {
            "argv": [PYTHON, "-I", "main.py", *args],
            "cwd": str(self.root),
            "executable": PYTHON,
            "executable_target": target,
            "executable_digest": executable_digest,
            "environment": dict(capture.ENVIRONMENT),
            "code": [{"path": "main.py", "blob": self.store.put_blob(source.encode())}],
            "inputs": [
                {"path": p, "blob": self.store.put_blob(d)} for p, d in (files or {}).items()
            ],
            "conditions": None,
            "timeout_ms": timeout_ms,
            "output_limit": None,
            "stream_limit": capture.MAX_STREAM_BYTES,
            "token": None,
            "nonce": None,
            "retry_of": None,
            "workflow": self.run_record["id"],
            "step": f"step{self.steps}",
            "outputs": sorted(outputs),
            "cache": "off",
            "cache_name": None,
            "refresh_reason": None,
            "about": [],
            "reason": None,
        }
        fields.update(changes)
        return self.store.add("request", STUDY, fields, parents=[self.run_record["id"]])

    def records(self, kind, **match):
        rows = [self.store.get(i) for i in self.store.ids()]
        return [
            r for r in rows if r["kind"] == kind and all(r.get(k) == v for k, v in match.items())
        ]

    def execution(self, attempt):
        (row,) = self.records("execution", attempt=attempt["id"])
        return row

    def assert_error(self, code, fn, *args):
        with self.assertRaises(Error) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def in_background(self, request, timeout_ms):
        """Launch in a thread; return the thread and a list receiving the attempt."""
        box = []
        thread = threading.Thread(
            target=lambda: box.append(worker.launch(self.store, request, timeout_ms))
        )
        thread.start()
        return thread, box

    # --- paths ------------------------------------------------------------------

    def test_check_paths_accepts_nested_logical_paths(self):
        self.assertIsNone(
            worker.check_paths(["main.py", "lib/a.py"], ["data/x.csv"], ["out/r.dat"])
        )

    def test_check_paths_rejects_unsafe_and_colliding_names(self):
        cases = {
            "invalid_path": [
                ([], [], ["/abs"]),
                ([], ["../up"], []),
                ([], ["a/./b"], []),
                ([], ["a//b"], []),
                ([], ["dir/"], []),
                ([], [""], []),
                ([], ["a\nb"], []),
                ([], ["nul\0"], []),
                ([], [], ["stdout"]),
                (["stderr"], [], []),
                ([], [3], []),
                ([], ["x" * 256], []),
            ],
            "path_collision": [
                (["a.py"], [], ["a.py"]),
                ([], ["data"], ["data/out.txt"]),
                (["m.py", "m.py"], [], []),
            ],
            "invalid_argument": [("main.py", [], [])],
        }
        for code, examples in cases.items():
            for example in examples:
                with self.subTest(example=example):
                    self.assert_error(code, worker.check_paths, *example)

    # --- launch -----------------------------------------------------------------

    def test_success_stages_inputs_and_records_declared_outputs(self):
        source = (
            "import os, pathlib\n"
            "text = pathlib.Path('data/in.txt').read_text()\n"
            "pathlib.Path('out').mkdir()\n"
            "pathlib.Path('out/result.dat').write_text(text.upper())\n"
            "print(os.getcwd()); print(sorted(os.environ.items()))\n"
        )
        request = self.request(
            source, files={"data/in.txt": b"hello"}, outputs=["out/result.dat"], timeout_ms=20_000
        )
        attempt = worker.launch(self.store, request, 30_000)
        self.assertEqual(attempt["timeout_ms"], 20_000)  # the request's limit is shorter
        self.assertEqual(attempt["parents"], [request["id"]])
        execution = self.execution(attempt)
        self.assertEqual(execution["status"], "succeeded", execution["error"])
        self.assertEqual(
            execution["parents"], sorted([request["id"], attempt["id"], execution["worker"]])
        )
        self.assertEqual(execution["outputs"], {"out/result.dat": digest(b"HELLO")})
        self.assertEqual(self.store.blob(execution["outputs"]["out/result.dat"]), b"HELLO")
        cwd, env = self.store.blob(execution["stdout_blob"]).decode().splitlines()
        self.assertEqual(env, str(sorted(capture.ENVIRONMENT.items())))
        self.assertTrue(Path(cwd).name.startswith("praxic-step-"))
        self.assertFalse(os.path.exists(cwd))  # the private staging directory is removed
        for key in ("elapsed_ns", "finished_ns", "stdout_bytes", "stderr_blob"):
            self.assertIsNotNone(execution[key])
        self.assertIs(execution["stdout_truncated"], False)
        (record,) = self.records("worker")
        self.assertEqual(execution["worker"], record["id"])
        self.assertEqual((record["attempt"], record["parents"]), (attempt["id"], [attempt["id"]]))
        self.assertIsInstance(record["pid"], int)
        self.assertEqual(record["package"], str(REPO / "praxic_evidence"))
        self.assertEqual(self.records("artifact"), [])  # the coordinator materializes them
        self.assert_error("has_outcome", worker.state, View(self.store), attempt)

    def test_parent_timeout_shortens_the_run(self):
        request = self.request("import time; time.sleep(20)", timeout_ms=20_000)
        attempt = worker.launch(self.store, request, 300)
        self.assertEqual(attempt["timeout_ms"], 300)
        execution = self.execution(attempt)
        self.assertEqual(execution["status"], "timeout")
        self.assertEqual(execution["outputs"], {})
        self.assertLess(execution["elapsed_ns"], 10_000_000_000)

    def test_unusable_outputs_never_succeed(self):
        cases = {
            "missing": ("pass", "missing output"),
            "symlink": ("import os; os.symlink('/etc/hostname', 'r.dat')", "symbolic link"),
            "directory": ("import os; os.mkdir('r.dat')", "not a regular file"),
            "too_large": ("open('r.dat', 'w').write('x' * 20)", "exceeds 10 bytes"),
            "stream": (
                (
                    f"import sys; sys.stdout.write('x' * {capture.MAX_STREAM_BYTES + 1});"
                    "open('r.dat', 'w').write('ok')"
                ),
                "stdout exceeded",
            ),
        }
        for name, (source, reason) in cases.items():
            with self.subTest(name):
                request = self.request(source, outputs=["r.dat"], output_limit=10)
                execution = self.execution(worker.launch(self.store, request, None))
                self.assertEqual((execution["status"], execution["exit_code"]), ("output_error", 0))
                self.assertIn(reason, execution["error"])
                self.assertEqual(execution["outputs"], {})

    def test_failure_records_no_outputs(self):
        request = self.request(
            "open('r.dat', 'w').write('x'); raise SystemExit(3)", outputs=["r.dat"]
        )
        execution = self.execution(worker.launch(self.store, request, None))
        self.assertEqual((execution["status"], execution["exit_code"]), ("failed", 3))
        self.assertEqual(execution["outputs"], {})

    def test_changed_executable_or_missing_blob_is_a_recorded_launch_failure(self):
        changed = self.request("print(1)", executable_digest="0" * 64)
        missing = self.request("print(1)", inputs=[{"path": "in.txt", "blob": "f" * 64}])
        for request, reason in ((changed, "executable_changed"), (missing, "not_found")):
            with self.subTest(reason):
                execution = self.execution(worker.launch(self.store, request, None))
                self.assertEqual(execution["status"], "launch_failed")
                self.assertIn(reason, execution["error"])
                self.assertIsNone(execution["stdout_blob"])

    def test_invalid_requests_are_refused_before_any_attempt(self):
        request = self.request("print(1)")
        tampered = dict(request, timeout_ms=1)
        self.assert_error("record_mismatch", worker.launch, self.store, tampered, None)
        bad = {
            "invalid_path": self.request("print(1)", outputs=["../escape"]),
            "path_collision": self.request("print(1)", outputs=["main.py"]),
            "invalid_record": self.request("print(1)", environment={"PATH": "/usr/bin"}),
        }
        for code, req in bad.items():
            with self.subTest(code):
                self.assert_error(code, worker.launch, self.store, req, None)
        self.assert_error("invalid_argument", worker.launch, self.store, request, 0)
        self.assertEqual(self.records("attempt"), [])

    def test_worker_ignores_untrusted_python_paths(self):
        marker = self.root / "hijacked"
        evil = self.root / "evil"
        for folder in (evil, evil / "praxic_evidence", self.root / "praxic_evidence"):
            folder.mkdir()
        payload = f"open({str(marker)!r}, 'w').write('x')\n"
        for path in (
            evil / "json.py",
            evil / "hashlib.py",
            evil / "praxic_evidence" / "__init__.py",
            self.root / "json.py",
            self.root / "praxic_evidence" / "__init__.py",
        ):
            path.write_text(payload)
        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch.dict(
                os.environ, {"PYTHONPATH": str(evil), "PYTHONSTARTUP": str(evil / "json.py")}
            ):
                attempt = worker.launch(self.store, self.request("print('ok')"), None)
        finally:
            os.chdir(cwd)
        self.assertEqual(self.execution(attempt)["status"], "succeeded")
        self.assertFalse(marker.exists())

    # --- claims, liveness and crashes ---------------------------------------------

    def attempt(self, request, claim_by_ns):
        return self.store.add(
            "attempt",
            STUDY,
            {
                "request": request["id"],
                "started_ns": time.time_ns(),
                "nonce": "n",
                "timeout_ms": 5_000,
                "claim_by_ns": claim_by_ns,
                "worker": {"python": PYTHON, "package": worker.PACKAGE},
            },
            parents=[request["id"]],
        )

    def test_attempt_runs_at_most_once(self):
        request = self.request("print('once')")
        attempt = worker.launch(self.store, request, None)
        self.assertEqual(worker._spawn(self.store, attempt["id"]).wait(), worker.EXIT_CLAIMED)
        self.assertEqual(len(self.records("execution")), 1)
        self.assertEqual(len(self.records("worker")), 1)

    def test_unclaimed_attempt_is_pending_then_unknown_and_never_runs_late(self):
        request = self.request("print('late')")
        fresh = self.attempt(request, time.time_ns() + 60_000_000_000)
        self.assertEqual(worker.state(View(self.store), fresh), "pending")
        expired = self.attempt(request, time.time_ns() - 1)
        self.assertEqual(worker.state(View(self.store), expired), "unknown_outcome")
        self.assertEqual(worker._spawn(self.store, expired["id"]).wait(), worker.EXIT_EXPIRED)
        self.assertEqual(self.records("worker") + self.records("execution"), [])
        self.assertEqual(worker.state(View(self.store), expired), "unknown_outcome")

    def test_state_detects_an_execution_newer_than_the_view(self):
        attempt = worker.launch(self.store, self.request("print(1)"), None)
        stale = View(self.store)
        stale.by_kind["execution"] = []
        stale.inventory = [i for i in stale.inventory if i != self.execution(attempt)["id"]]
        self.assert_error("has_outcome", worker.state, stale, attempt)

    def start_blocked(self, go, pid_file="", outputs=("r.dat",)):
        source = (
            "import os, sys, time\n"
            f"if {pid_file!r}:\n"
            f"    open({pid_file!r} + '.tmp', 'w').write(f'{{os.getpid()}} {{os.getcwd()}}')\n"
            f"    os.replace({pid_file!r} + '.tmp', {pid_file!r})\n"
            "deadline = time.monotonic() + 20\n"
            f"while not os.path.exists({str(go)!r}) and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
            "open('r.dat', 'w').write('done'); print('finished')\n"
        )
        return self.request(source, outputs=list(outputs))

    def test_worker_sigkill_is_unknown_outcome_and_kills_the_program(self):
        pid_file = self.root / "program.pid"
        request = self.start_blocked(self.root / "never", str(pid_file))
        thread, box = self.in_background(request, None)
        try:
            record = wait_for(lambda: self.records("worker"))[0]
            program, staging = wait_for(lambda: pid_file.exists() and pid_file.read_text()).split()
            self.addCleanup(shutil.rmtree, staging, True)  # a killed worker cannot remove it
            self.assertEqual(worker.state(View(self.store), self.records("attempt")[0]), "pending")
            os.kill(record["pid"], signal.SIGKILL)  # a worker this test started
        finally:
            thread.join(30)
        attempt = box[0]
        self.assertEqual(worker.state(View(self.store), attempt), "unknown_outcome")
        wait_for(lambda: gone(int(program)))  # PR_SET_PDEATHSIG took the program down too
        self.assertEqual(self.records("execution"), [])
        self.assertEqual(worker._spawn(self.store, attempt["id"]).wait(), worker.EXIT_CLAIMED)

    def test_worker_sigterm_records_interrupted(self):
        pid_file = self.root / "program.pid"
        request = self.start_blocked(self.root / "never", str(pid_file))
        thread, box = self.in_background(request, None)
        try:
            record = wait_for(lambda: self.records("worker"))[0]
            program, staging = wait_for(lambda: pid_file.exists() and pid_file.read_text()).split()
            os.kill(record["pid"], signal.SIGTERM)
        finally:
            thread.join(30)
        execution = self.execution(box[0])
        self.assertEqual(execution["status"], "interrupted")
        self.assertIn("signal", execution["error"])
        self.assertTrue(gone(int(program)))
        self.assertFalse(os.path.exists(staging))

    def test_coordinator_sigkill_releases_lock_and_worker_publishes(self):
        go = self.root / "go"
        request = self.start_blocked(go)
        coordinator = subprocess.Popen(
            [
                PYTHON,
                "-c",
                (
                    "import sys\n"
                    "sys.path.insert(0, sys.argv[1])\n"
                    "from praxic_evidence import worker\n"
                    "from praxic_evidence.store import Store\n"
                    "store = Store(sys.argv[2])\n"
                    "with store.lock('study:s1'):\n"
                    "    worker.launch(store, store.get(sys.argv[3]), 20000)\n"
                ),
                str(REPO),
                str(self.root),
                request["id"],
            ],
            stdin=subprocess.DEVNULL,
        )
        try:
            record = wait_for(lambda: self.records("worker"), timeout=20)[0]
        finally:
            coordinator.kill()  # a coordinator this test started
            coordinator.wait()
        (attempt,) = self.records("attempt")
        lock = self.store.path / "locks" / (digest(b"study:s1") + ".lock")
        with open(lock, "rb") as handle:  # the dead coordinator's study lock is free
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(worker.state(View(self.store), attempt), "pending")
        go.touch()
        execution = wait_for(lambda: self.records("execution"))[0]
        self.assertEqual(execution["status"], "succeeded", execution["error"])
        self.assertEqual(execution["outputs"], {"r.dat": digest(b"done")})
        wait_for(lambda: gone(record["pid"]))
        self.assert_error("has_outcome", worker.state, View(self.store), attempt)
        self.assertEqual(worker._spawn(self.store, attempt["id"]).wait(), worker.EXIT_CLAIMED)
        self.assertEqual((len(self.records("worker")), len(self.records("execution"))), (1, 1))


if __name__ == "__main__":
    unittest.main()

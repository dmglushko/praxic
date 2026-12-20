import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from praxic_evidence import capture, worker
from praxic_evidence.engines import payload
from praxic_evidence.store import Error

PYTHON = sys.executable
REPO = Path(__file__).resolve().parents[1]
_EXECUTABLE = capture._executable(PYTHON)
KILL = "os.kill(os.getpid(), signal.SIGKILL)"
GPU = "GPU-0123abcd-0000-1111-2222-0123456789ab"
MIG = "MIG-89abcdef-3333-4444-5555-0123456789ab"

# A fresh payload process, as a pool manager would start it. Test-only hooks
# simulate an allocation mask, a cgroup counter or a stray thread.
RUNNER = r"""
import hashlib, json, os, sys, threading, time
repo, spec_path = sys.argv[1:3]
sys.path.insert(0, repo)
from praxic_evidence import worker
from praxic_evidence.engines import payload
from praxic_evidence.store import Error

with open(spec_path) as handle:
    spec = json.load(handle)

class Blobs:
    def __init__(self, folder):
        self.folder = folder
    def blob(self, sha):
        with open(os.path.join(self.folder, sha), "rb") as handle:
            data = handle.read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise Error("corrupt_blob", sha)
        return data
    def copy_blob(self, sha, destination):
        destination.write(self.blob(sha))
    def put_stream(self, source, *, size):
        data = source.read()
        assert len(data) == size
        return self.put_blob(data)
    def put_blob(self, data):
        sha = hashlib.sha256(data).hexdigest()
        path = os.path.join(self.folder, sha)
        if not os.path.exists(path):
            with open(path + ".tmp%d" % os.getpid(), "wb") as handle:
                handle.write(data)
            os.replace(path + ".tmp%d" % os.getpid(), path)
        return sha

if spec.get("mask"):
    os.sched_setaffinity(0, spec["mask"])
if spec.get("cgroup"):
    payload._cgroups = lambda proc: {"v2": spec["cgroup"]}
if spec.get("thread"):
    threading.Thread(target=time.sleep, args=(5,), daemon=True).start()
blobs = Blobs(spec["blobs"])
try:
    if spec.get("local"):
        result = {"execution": worker._execute(
            blobs, spec["request"], spec["attempt"], environment=spec["request"]["environment"]
        )}
    else:
        result = payload.run(
            blobs, spec["request"], spec["attempt"], spec["cpus"], spec["devices"]
        )
except Error as exc:
    result = {"error": exc.code, "message": str(exc)}
result["limit_mib"] = payload.memory_limit_mib()
with open(spec["result"] + ".tmp", "w") as handle:
    json.dump(result, handle)
os.replace(spec["result"] + ".tmp", spec["result"])
"""

# Starts payload processes and exits only after they finish.
DRIVER = r"""
import subprocess, sys
procs = [subprocess.Popen([sys.executable, "-I", "-B", "-c", sys.argv[1], sys.argv[2], spec])
         for spec in sys.argv[3:]]
sys.exit(max(p.wait() for p in procs))
"""

# Launches a payload, records its pid, and waits to be killed.
PARENT = r"""
import os, subprocess, sys, time
proc = subprocess.Popen([sys.executable, "-I", "-B", "-c", sys.argv[1], sys.argv[2], sys.argv[3]],
                        env={**os.environ, "CUDA_VISIBLE_DEVICES": ""})
with open(sys.argv[4], "w") as handle:
    handle.write(str(proc.pid))
time.sleep(120)
"""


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
        return True


def read_pid(path):
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        return None
    return int(text) if text.strip() else None


def env_for(cores, devices=(), inherited=None):
    value = ",".join(devices) if inherited is None else inherited
    with mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": value}):
        return payload.environment(cores, list(devices))


def _scope_available():
    if os.getenv("PRAXIC_TEST_OOM") != "1" or shutil.which("systemd-run") is None:
        return False
    try:
        result = subprocess.run(
            ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=64M", "/bin/true"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


class EnvironmentTest(unittest.TestCase):
    def test_exact_allowlist_and_thread_counts(self):
        with mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": "", "HOME": "/x", "OMP_X": "1"}):
            env = payload.environment(3, [])
        expected = {**capture.ENVIRONMENT, "CUDA_VISIBLE_DEVICES": "-1"}
        expected.update(dict.fromkeys(payload.THREAD_VARIABLES, "3"))
        self.assertEqual(env, expected)
        self.assertIn("OMP_NUM_THREADS", env)
        self.assertIn("OPENBLAS_NUM_THREADS", env)
        self.assertIn("MKL_NUM_THREADS", env)
        with mock.patch.dict(os.environ):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            self.assertEqual(payload.environment(1, [])["CUDA_VISIBLE_DEVICES"], "-1")

    def test_devices_keep_inherited_spelling_and_order(self):
        inherited = f"0,3,{GPU},{MIG}"
        self.assertEqual(env_for(1, [MIG, "3"], inherited)["CUDA_VISIBLE_DEVICES"], f"{MIG},3")
        self.assertEqual(env_for(1, [GPU], inherited)["CUDA_VISIBLE_DEVICES"], GPU)

    def test_rejects_bad_cores_and_devices(self):
        inherited = f"0,1,{GPU}"
        self.assertEqual(payload.command_environment(65537, [])["OMP_NUM_THREADS"], "65537")
        for cores in (0, -1, True, 1.0, "2"):
            with self.assertRaises(Error) as caught:
                env_for(cores, [], inherited)
            self.assertEqual(caught.exception.code, "invalid_placement")
        for devices in (
            ["2"],
            ["0", "0"],
            ["-1"],
            ["01"],
            ["GPU-0123"],
            [GPU.upper()],
            ["0,1"],
            [" 0"],
            [1],
            "0",
        ):
            with (
                self.assertRaises(Error) as caught,
                mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": inherited}),
            ):
                payload.environment(1, devices)
            self.assertEqual(caught.exception.code, "cuda_placement", devices)

    def test_inherited_list_stops_like_cuda(self):
        # CUDA ignores everything after the first invalid entry, so "1" is not visible.
        with self.assertRaises(Error):
            env_for(1, ["1"], "0,-1,1")
        self.assertEqual(env_for(1, ["0"], "0,-1,1")["CUDA_VISIBLE_DEVICES"], "0")
        for value in ("", "-1", "NoDevFiles"):
            with self.assertRaises(Error):
                env_for(1, ["0"], value)


class MemoryLimitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proc = self.root / "proc"
        (self.proc / "self").mkdir(parents=True)
        (self.proc / "meminfo").write_text("MemTotal:        2097152 kB\nMemFree: 1 kB\n")

    def tearDown(self):
        self.tmp.cleanup()

    def mount(self, cgroup, line, folders):
        (self.proc / "self" / "cgroup").write_text(cgroup)
        (self.proc / "self" / "mountinfo").write_text(
            "22 1 8:1 / / rw - ext4 /dev/sda rw\n" + line + "\n"
        )
        for folder, files in folders.items():
            path = self.root / folder
            path.mkdir(parents=True, exist_ok=True)
            for name, text in files.items():
                (path / name).write_text(text)

    def test_v2_uses_the_tightest_ancestor(self):
        cg = self.root / "cg"
        self.mount(
            "0::/job/step\n",
            f"30 1 0:25 / {cg} rw - cgroup2 cgroup2 rw",
            {"cg/job/step": {"memory.max": "max\n"}, "cg/job": {"memory.max": "104857600\n"}},
        )
        self.assertEqual(payload._memory_limit(str(self.proc)), 100)
        (cg / "job" / "memory.max").write_text("max\n")
        self.assertEqual(payload._memory_limit(str(self.proc)), 2048)
        (cg / "job" / "step" / "memory.max").write_text("8589934592\n")
        self.assertEqual(payload._memory_limit(str(self.proc)), 2048)
        (self.root / "memory.max").write_text("1048576\n")  # above the mount: never read
        self.assertEqual(payload._memory_limit(str(self.proc)), 2048)
        (cg / "memory.max").write_text("1048576\n")  # the visible root cgroup counts
        self.assertEqual(payload._memory_limit(str(self.proc)), 1)

    def test_namespaced_and_escaped_mounts(self):
        cg = self.root / r"données de calcul\cg"
        point = str(cg).replace("\\", r"\134").replace(" ", r"\040")
        self.mount(
            "0::/job/step\n",
            f"30 1 0:25 /job {point} rw - cgroup2 cgroup2 rw",
            {cg / "step": {"memory.max": "52428800\n"}},
        )
        self.assertEqual(payload._memory_limit(str(self.proc)), 50)
        (self.proc / "self" / "cgroup").write_text("0::/other\n")
        self.assertEqual(payload._memory_limit(str(self.proc)), 2048)

    def test_v1_memory_hierarchy(self):
        cg = self.root / "memory"
        self.mount(
            "5:cpu,cpuacct:/job\n4:memory:/job\n0::/\n",
            f"31 1 0:26 / {cg} rw - cgroup cgroup rw,memory",
            {"memory/job": {"memory.limit_in_bytes": "9223372036854771712\n"}},
        )
        self.assertEqual(payload._memory_limit(str(self.proc)), 2048)
        (cg / "job" / "memory.limit_in_bytes").write_text("314572800\n")
        self.assertEqual(payload._memory_limit(str(self.proc)), 300)

    def test_nothing_readable(self):
        self.assertIsNone(payload._memory_limit(str(self.root / "missing")))
        self.assertIsInstance(payload.memory_limit_mib(), int)

    def test_counters(self):
        events = self.root / "memory.events"
        events.write_text("low 0\nhigh 0\nmax 4\noom 2\noom_kill 1\noom_group_kill 0\n")
        self.assertEqual(payload._counter(events, "oom_kill"), 1)
        control = self.root / "memory.oom_control"
        control.write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 7\n")
        self.assertEqual(payload._counter(control, "oom_kill"), 7)
        self.assertIsNone(payload._counter(self.root / "none", "oom_kill"))


class _Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.blobs = self.root / "blobs"
        self.blobs.mkdir()
        self.runs = 0
        self.cpu = min(os.sched_getaffinity(0))

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, data):
        sha = hashlib.sha256(data).hexdigest()
        (self.blobs / sha).write_bytes(data)
        return sha

    def get(self, sha):
        return (self.blobs / sha).read_bytes()

    def request(
        self,
        source,
        *,
        files=None,
        outputs=(),
        args=(),
        timeout_ms=20_000,
        cores=1,
        devices=(),
        **changes,
    ):
        target, executable_digest = _EXECUTABLE
        fields = {
            "id": f"request-token-{self.runs}",
            "argv": [PYTHON, "-I", "main.py", *args],
            "cwd": str(self.root),
            "executable": PYTHON,
            "executable_target": target,
            "executable_digest": executable_digest,
            "environment": env_for(cores, devices),
            "code": [{"path": "main.py", "blob": self.put(source.encode())}],
            "inputs": [{"path": p, "blob": self.put(d)} for p, d in (files or {}).items()],
            "conditions": None,
            "timeout_ms": timeout_ms,
            "output_limit": None,
            "stream_limit": capture.MAX_STREAM_BYTES,
            "token": None,
            "nonce": None,
            "retry_of": None,
            "step": "s",
            "outputs": sorted(outputs),
            "cache": "off",
            "cache_name": None,
            "refresh_reason": None,
            "about": [],
            "reason": None,
        }
        fields.update(changes)
        return fields

    def spec(self, request, *, cpus=None, devices=(), attempt=None, **extra):
        self.runs += 1
        path = self.root / f"spec{self.runs}.json"
        result = self.root / f"result{self.runs}.json"
        spec = {
            "blobs": str(self.blobs),
            "request": request,
            "attempt": attempt
            or {"id": f"attempt-token-{self.runs}", "timeout_ms": request["timeout_ms"]},
            "cpus": [self.cpu] if cpus is None else cpus,
            "devices": list(devices),
            "result": str(result),
            **extra,
        }
        path.write_text(json.dumps(spec))
        return path, result

    def start(self, request, *, inherited="", **options):
        path, result = self.spec(request, **options)
        proc = subprocess.Popen(
            [PYTHON, "-I", "-B", "-c", RUNNER, str(REPO), str(path)],
            cwd="/",
            env={**capture.ENVIRONMENT, "CUDA_VISIBLE_DEVICES": inherited},
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return proc, result

    def run_payload(self, request, **options):
        proc, result = self.start(request, **options)
        self.assertEqual(proc.wait(timeout=60), 0)
        return json.loads(result.read_text())


class PayloadTest(_Harness):
    # --- Normal execution -----------------------------------------------------

    def test_matches_local_worker_fields(self):
        source = (
            "import sys\n"
            "data = open('in/x.txt').read()\n"
            "open('out.txt', 'w').write(data.upper())\n"
            "print('hello'); print('warn', file=sys.stderr)\n"
        )
        cases = [
            self.request(source, files={"in/x.txt": b"abc"}, outputs=["out.txt"]),
            self.request(source, files={"in/x.txt": b"abc"}, outputs=["missing.txt"]),
            self.request("import sys; sys.exit(3)"),
        ]
        for request in cases:
            native = self.run_payload(request)
            local = self.run_payload(request, local=True)
            self.assertNotIn("error", native)
            a, b = native["execution"], local["execution"]
            self.assertEqual(a.keys(), b.keys())
            timing = {"elapsed_ns", "finished_ns", "started_monotonic_ns", "attempt"}
            self.assertEqual(
                {k: v for k, v in a.items() if k not in timing},
                {k: v for k, v in b.items() if k not in timing},
            )
        first = self.run_payload(cases[0])["execution"]
        self.assertEqual(first["status"], "succeeded")
        self.assertEqual(self.get(first["outputs"]["out.txt"]), b"ABC")
        self.assertEqual(self.get(first["stdout_blob"]), b"hello\n")
        self.assertEqual(first["request"], cases[0]["id"])
        self.assertEqual(first["attempt"], f"attempt-token-{self.runs}")
        self.assertEqual(self.run_payload(cases[1])["execution"]["status"], "output_error")
        failed = self.run_payload(cases[2])["execution"]
        self.assertEqual(
            (failed["status"], failed["exit_code"], failed["signal"]), ("failed", 3, None)
        )

    def test_placement_environment_and_identity_reach_the_command(self):
        allowed = sorted(os.sched_getaffinity(0))
        cpus = allowed[-2:] if len(allowed) > 1 else allowed
        source = (
            "import json, os\n"
            "json.dump({'cpus': sorted(os.sched_getaffinity(0)), 'env': dict(os.environ),\n"
            "           'cwd': os.getcwd()}, open('seen.json', 'w'))\n"
        )
        request = self.request(source, outputs=["seen.json"], cores=len(cpus))
        result = self.run_payload(request, cpus=list(reversed(cpus)))
        execution = result["execution"]
        self.assertEqual(execution["status"], "succeeded", execution["error"])
        seen = json.loads(self.get(execution["outputs"]["seen.json"]))
        self.assertEqual(seen["cpus"], cpus)
        self.assertEqual(result["affinity"], cpus)
        self.assertEqual(seen["env"], request["environment"])
        self.assertEqual(seen["env"]["OMP_NUM_THREADS"], str(len(cpus)))
        self.assertEqual(seen["env"]["CUDA_VISIBLE_DEVICES"], "-1")
        self.assertNotIn(str(self.root), seen["cwd"])
        self.assertFalse(os.path.exists(seen["cwd"]))  # staging removed
        identity = result["worker"]
        self.assertEqual(
            set(identity), {"pid", "boot_id", "start_ticks", "claimed_ns", "python", "package"}
        )
        self.assertEqual(identity["python"], PYTHON)
        self.assertEqual(identity["package"], worker.PACKAGE)
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.assertEqual(identity["boot_id"], boot)
        self.assertIsInstance(identity["start_ticks"], int)
        self.assertEqual(
            set(result) - {"limit_mib"},
            {"execution", "worker", "affinity", "peak_mib", "oom", "oom_kills"},
        )
        self.assertIs(result["oom"], False)

    def test_devices_from_the_inherited_allocation(self):
        source = "import os; open('d', 'w').write(os.environ['CUDA_VISIBLE_DEVICES'])"
        inherited = f"2,{GPU},7"
        request = self.request(source, outputs=["d"])
        request["environment"] = env_for(1, [GPU, "7"], inherited)
        result = self.run_payload(request, devices=[GPU, "7"], inherited=inherited)
        self.assertEqual(self.get(result["execution"]["outputs"]["d"]), f"{GPU},7".encode())
        # The same request is refused where the payload did not inherit those devices.
        refused = self.run_payload(request, devices=[GPU, "7"], inherited="2")
        self.assertEqual(refused["error"], "cuda_placement")
        request["cuda_devices"] = [GPU]
        refused = self.run_payload(request, devices=[GPU, "7"], inherited=inherited)
        self.assertEqual(refused["error"], "cuda_placement")

    def test_peak_memory_is_measured(self):
        source = "b = bytearray(96 << 20)\nb[::4096] = b'x' * len(b[::4096])\n"
        result = self.run_payload(self.request(source))
        self.assertEqual(result["execution"]["status"], "succeeded")
        self.assertIsInstance(result["peak_mib"], int)
        self.assertGreaterEqual(result["peak_mib"], 96)
        self.assertLess(result["peak_mib"], 96 + 128)
        self.assertIs(result["oom"], False)

    # --- Rejections before anything runs ----------------------------------------

    def test_rejects_invalid_placement_without_running(self):
        marker = self.root / "ran"
        source = f"open({str(marker)!r}, 'w').close()"
        good = self.request(source)
        allowed = sorted(os.sched_getaffinity(0))
        cases = [
            ({"cpus": []}, "cpu_placement"),
            ({"cpus": [self.cpu, self.cpu]}, "cpu_placement"),
            ({"cpus": [True]}, "cpu_placement"),
            ({"cpus": [-1]}, "cpu_placement"),
            ({"cpus": [max(allowed) + 1]}, "cpu_placement"),
            ({"request": {**good, "environment": dict(capture.ENVIRONMENT)}}, "invalid_placement"),
            ({"request": {**good, "environment": env_for(2)}}, "invalid_placement"),
            ({"attempt": {"id": "a", "timeout_ms": good["timeout_ms"] + 1}}, "invalid_argument"),
            ({"attempt": {"id": "a", "timeout_ms": None}}, "invalid_argument"),
            ({"attempt": {"id": "a", "timeout_ms": 0}}, "invalid_argument"),
            ({"attempt": {"id": "a"}}, "invalid_argument"),
            ({"attempt": {"timeout_ms": 5}}, "invalid_record"),
            ({"request": {**good, "id": None}}, "invalid_record"),
            ({"thread": True}, "invalid_runtime"),
        ]
        if len(allowed) > 1:
            # An allocation mask inherited from the manager cannot be widened.
            cases.append(({"mask": [allowed[0]], "cpus": [allowed[1]]}, "cpu_placement"))
        for options, code in cases:
            request = options.pop("request", good)
            result = self.run_payload(request, **options)
            self.assertEqual(result.get("error"), code, (options, result))
        self.assertFalse(marker.exists())
        self.run_payload(good)
        self.assertTrue(marker.exists())

    def test_request_problems_are_recorded_like_the_worker(self):
        request = self.request("print(1)", executable_digest="0" * 64)
        execution = self.run_payload(request)["execution"]
        self.assertEqual(execution["status"], "launch_failed")
        self.assertIn("executable_changed", execution["error"])
        request = self.request("print(1)", outputs=["stdout"])
        execution = self.run_payload(request)["execution"]
        self.assertEqual(execution["status"], "launch_failed")
        self.assertIn("reserved", execution["error"])

    # --- Timeouts, interruption and descendants --------------------------------

    def test_timeout(self):
        request = self.request("import time; time.sleep(30)", timeout_ms=30_000)
        attempt = {"id": "a", "timeout_ms": 300}
        result = self.run_payload(request, attempt=attempt)
        execution = result["execution"]
        self.assertEqual((execution["status"], execution["signal"]), ("timeout", signal.SIGKILL))
        self.assertIs(result["oom"], False)

    def test_sigterm_interrupts_and_kills_the_command(self):
        pid_file = self.root / "pid"
        source = f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        source += "time.sleep(60)"
        proc, result = self.start(self.request(source, timeout_ms=60_000))
        command = wait_for(lambda: read_pid(pid_file))
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=20), 0)
        execution = json.loads(result.read_text())["execution"]
        self.assertEqual(execution["status"], "interrupted")
        self.assertIn("signal", execution["error"])
        wait_for(lambda: gone(command))

    def test_parent_death_stops_payload_and_command(self):
        pid_file, payload_pid = self.root / "pid", self.root / "payload"
        source = f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        source += "time.sleep(60)"
        spec, result = self.spec(self.request(source, timeout_ms=60_000))
        parent = subprocess.Popen(
            [PYTHON, "-I", "-B", "-c", PARENT, RUNNER, str(REPO), str(spec), str(payload_pid)],
            cwd="/",
            env=dict(capture.ENVIRONMENT),
            start_new_session=True,
        )
        try:
            command = wait_for(lambda: read_pid(pid_file))
            child = wait_for(lambda: read_pid(payload_pid))
        finally:
            parent.kill()
            parent.wait()
        wait_for(lambda: gone(command))
        wait_for(lambda: gone(child))
        wait_for(result.exists)
        self.assertEqual(json.loads(result.read_text())["execution"]["status"], "interrupted")

    def test_escaped_descendants_are_killed_before_release(self):
        pid_file = self.root / "daemon"
        source = (
            "import os, sys, time\n"
            "if os.fork() == 0:\n"
            "    os.setsid()\n"
            "    if os.fork() == 0:\n"
            "        null = os.open(os.devnull, os.O_RDWR)\n"
            "        os.dup2(null, 1); os.dup2(null, 2)\n"
            f"        open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
            "        time.sleep(60)\n"
            "    os._exit(0)\n"
            f"while not os.path.exists({str(pid_file)!r}) or not open({str(pid_file)!r}).read():\n"
            "    time.sleep(0.01)\n"
        )
        started = time.monotonic()
        result = self.run_payload(self.request(source))
        self.assertEqual(result["execution"]["status"], "succeeded")
        self.assertTrue(gone(read_pid(pid_file)))
        self.assertLess(time.monotonic() - started, 30)

    # --- Out-of-memory evidence -------------------------------------------------

    def test_simulated_oom_requires_an_unsent_sigkill_and_a_counter_rise(self):
        cgroup = self.root / "cgroup"
        cgroup.mkdir()
        events = cgroup / "memory.events"
        bump = (
            f"import os, signal, time\npath = {str(events)!r}\n"
            "count = int(open(path).read().split('oom_kill ')[1].split()[0])\n"
            "open(path, 'w').write(f'oom 0\\noom_kill {count + 1}\\noom_group_kill 0\\n')\n"
        )
        cases = [
            ("OOM kill", bump + KILL, True, "failed"),
            ("unrelated SIGKILL", "import os, signal\n" + KILL, False, "failed"),
            ("another stage OOM, this exits 1", bump + "raise SystemExit(1)", False, "failed"),
            ("another stage OOM, this exits 137", bump + "raise SystemExit(137)", False, "failed"),
            ("another stage OOM, this succeeds", bump, False, "succeeded"),
            ("SIGTERM", bump + "os.kill(os.getpid(), signal.SIGTERM)", False, "failed"),
            ("own timeout", bump + "time.sleep(30)", False, "timeout"),
        ]
        for label, source, expected, status in cases:
            events.write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 4\noom_group_kill 0\n")
            request = self.request(source, timeout_ms=30_000)
            attempt = {"id": "a", "timeout_ms": 1_000 if status == "timeout" else 30_000}
            result = self.run_payload(request, attempt=attempt, cgroup=str(cgroup))
            self.assertEqual(result["execution"]["status"], status, label)
            self.assertIs(result["oom"], expected, label)
        events.unlink()  # an unreadable counter never yields an OOM verdict
        result = self.run_payload(
            self.request("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)"),
            cgroup=str(cgroup),
        )
        self.assertIs(result["oom"], False)


@unittest.skipUnless(_scope_available(), "needs systemd-run --user --scope with cgroup v2 memory")
class RealOomTest(_Harness):
    def scope(self, *specs):
        subprocess.run(
            [
                "systemd-run",
                "--user",
                "--scope",
                "-q",
                "-p",
                "MemoryMax=192M",
                "-p",
                "MemorySwapMax=0",
                "-p",
                "OOMPolicy=continue",
                PYTHON,
                "-I",
                "-B",
                "-c",
                DRIVER,
                RUNNER,
                str(REPO),
                *(str(s) for s, _ in specs),
            ],
            cwd="/",
            env={
                **capture.ENVIRONMENT,
                "CUDA_VISIBLE_DEVICES": "",
                **{
                    k: os.environ[k]
                    for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
                    if k in os.environ
                },
            },
            stdin=subprocess.DEVNULL,
            timeout=120,
            check=True,
        )
        return [json.loads(r.read_text()) for _, r in specs]

    def test_kernel_oom_kill_in_a_memory_limited_cgroup(self):
        hog = self.request("b = bytearray(1 << 30)\nb[::4096] = b'x' * len(b[::4096])\n")
        quiet = self.request("import time\ntime.sleep(1.5)\nprint('done')\n")
        hogged, waited = self.scope(self.spec(hog), self.spec(quiet))
        execution = hogged["execution"]
        self.assertEqual((execution["status"], execution["signal"]), ("failed", signal.SIGKILL))
        self.assertIs(hogged["oom"], True)
        self.assertLessEqual(hogged["peak_mib"], 192)
        self.assertGreater(hogged["peak_mib"], 64)
        self.assertEqual(hogged["limit_mib"], 192)
        # An overlapping stage in the same cgroup is not blamed for the kill.
        self.assertEqual(waited["execution"]["status"], "succeeded")
        self.assertIs(waited["oom"], False)

    def test_unrelated_sigkill_in_a_memory_limited_cgroup(self):
        killed = self.request("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)")
        (signalled,) = self.scope(self.spec(killed))
        self.assertEqual(signalled["execution"]["signal"], signal.SIGKILL)
        self.assertIs(signalled["oom"], False)
        self.assertEqual(signalled["limit_mib"], 192)


if __name__ == "__main__":
    unittest.main()

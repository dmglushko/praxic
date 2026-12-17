"""Adiak's Python boundary plus opt-in native and PETSc integration tests."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from praxic_evidence.instruments.adiak import AdiakError, collect, environment
from praxic_evidence.store import canonical

PROBE = os.environ.get("PRAXIC_ADIAK_PROBE")
SOLVER = os.environ.get("PRAXIC_ADIAK_SOLVER")
PROBLEM = os.environ.get("PRAXIC_ADIAK_PROBLEM")
MPIEXEC = os.environ.get("PRAXIC_ADIAK_MPIEXEC")


def sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class AdiakBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.root / "private output.json"
        # A local ELF file suffices to check environment construction without loading it.
        self.elf = Path(sys.executable)

    def test_only_per_command_overrides(self):
        before = dict(os.environ)
        overrides = environment(self.output, self.elf)
        self.assertEqual(
            overrides,
            {
                "LD_PRELOAD": str(self.elf),
                "PRAXIC_ADIAK_OUTPUT": str(self.output),
            },
        )
        self.assertEqual(before, dict(os.environ))
        self.assertFalse(self.output.exists())

    def test_reject_ambiguous_loader_paths_and_stale_outputs(self):
        for name in ("two libs", "two:libs", "a$ORIGIN", "missing", "text"):
            path = self.root / name
            if name == "text":
                path.write_text("invalid")
            elif name != "missing":
                path.symlink_to(self.elf)
            with self.subTest(name=name), self.assertRaises(AdiakError):
                environment(self.output, path)
        for out, probe in (
            (Path("relative"), self.elf),
            (self.output, Path("relative")),
            (self.root / "missing/out", self.elf),
            (self.output, self.root),
        ):
            with self.subTest(out=out, probe=probe), self.assertRaises(AdiakError):
                environment(out, probe)
        self.output.symlink_to(self.root / "nonexistent")
        with self.assertRaises(AdiakError):
            environment(self.output, self.elf)

    def test_missing_truncated_duplicate_or_nonregular_output(self):
        with self.assertRaisesRegex(AdiakError, "No Adiak observation"):
            collect(self.output)
        for data in (b"", b"\xff", b'{"a":', b'{"a":1,"a":2}', b"[]", b" " * (4_194_304 + 1)):
            self.output.write_bytes(data)
            with self.subTest(size=len(data)), self.assertRaises(AdiakError):
                collect(self.output)
        symlink, pipe = self.root / "link", self.root / "pipe"
        symlink.symlink_to(self.output)
        os.mkfifo(pipe)
        descriptors = Path("/proc/self/fd")
        before = set(descriptors.iterdir())
        for file in (self.root, symlink, pipe):
            with self.subTest(file=file), self.assertRaises(AdiakError):
                collect(file)
        self.assertEqual(set(descriptors.iterdir()), before)

    def test_reject_malformed_observations(self):
        fixture = {
            "schema": "praxic.adiak.v1",
            "pid": 42,
            "version": "0.5.0",
            "hostname": "worker",
            "executable": "/solver",
            "executable_digest": "0" * 64,
            "probe": "/probe.so",
            "vdso": "linux-vdso.so.1",
            "library_digests": {"/probe.so": "1" * 64, "/lib.so": "2" * 64},
        }
        self.output.write_bytes(canonical(fixture))
        self.assertEqual(
            collect(self.output)["libraries"], ["/lib.so", "/probe.so", "linux-vdso.so.1"]
        )
        for change in (
            {"schema": "other"},
            {"pid": True},
            {"pid": -1},
            {"version": "unknown"},
            {"executable": "relative"},
            {"hostname": ""},
            {"probe": "/missing"},
            {"executable_digest": None},
            {"library_digests": []},
            {"library_digests": {"/probe.so": "f" * 63}},
            {"library_digests": {"/probe.so": "g" * 64}},
            {"vdso": "/probe.so"},
            {"extra": True},
        ):
            self.output.write_bytes(canonical({**fixture, **change}))
            with self.subTest(change=change), self.assertRaises(AdiakError):
                collect(self.output)


# Link only to libc and libdl. A library opened in main must appear in an exit
# snapshot, and both forms of child must finish before the parent publishes.
DRIVER = r"""
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (getenv("LD_PRELOAD") || getenv("PRAXIC_ADIAK_OUTPUT")) return 1;
    if (!strcmp(argv[1], "abrupt")) _exit(0);
    if (!strcmp(argv[1], "failed")) return 7;
    if (!strcmp(argv[1], "children")) {
        for (int exec_child = 0; exec_child < 2; ++exec_child) {
            pid_t pid = fork();
            if (!pid) {
                if (!exec_child) return 0;
                execl("/bin/true", "true", (char *)NULL);
                _exit(2);
            }
            int status;
            if (pid < 0 || waitpid(pid, &status, 0) != pid || status) return 3;
            if (access(argv[2], F_OK) == 0) return 4;
        }
        return 0;
    }
    void *handle = dlopen(argv[2], RTLD_NOW);
    if (!handle) return 5;
    if (!strcmp(argv[1], "unload")) return dlclose(handle);
    if (!strcmp(argv[1], "swap")) return rename(argv[3], argv[2]);
    if (!strcmp(argv[1], "remove")) return unlink(argv[2]);
    return 0;
}
"""


@unittest.skipUnless(PROBE, "set PRAXIC_ADIAK_PROBE to the installed probe")
class AdiakNativeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.probe = Path(PROBE)
        cls.driver = root / "driver"
        cls.plugin = root / "plugin.so"
        subprocess.run(
            ["cc", "-x", "c", "-", "-ldl", "-o", cls.driver], text=True, input=DRIVER, check=True
        )
        subprocess.run(
            ["cc", "-x", "c", "-", "-shared", "-fPIC", "-o", cls.plugin],
            text=True,
            input="int plugin(void) { return 42; }",
            check=True,
        )

    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.work / "a unique report.json"
        self.env = {
            "HOME": str(self.work),
            "TMPDIR": str(self.work),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
        }
        self.overrides = environment(self.output, self.probe)

    def launch(self, command, env, status=0):
        with subprocess.Popen(command, cwd=self.work, env=env) as proc:
            try:
                self.assertEqual(proc.wait(timeout=45), status)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            return proc.pid

    def observe(self, command, status=0):
        pid = self.launch(command, self.env | self.overrides, status)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        data = collect(self.output)
        self.assertEqual(data["pid"], pid)
        self.assertEqual(data["executable"], str(Path(command[0]).resolve()))
        self.assertEqual(data["executable_digest"], sha256(command[0]))
        self.assertEqual(data["version"], "0.5.0")
        self.assertEqual(data["probe"], str(self.probe))
        self.assertEqual(data["sample_phase"], "atexit")
        self.assertEqual(data["digest_algorithm"], "sha256")
        self.assertEqual(json.loads(canonical(data)), data)
        for path, digest in data["library_digests"].items():
            self.assertEqual(digest, sha256(path), path)
        return data

    def test_late_dlopen_and_post_exit_change(self):
        plugin = self.work / 'λ "plugin"\\\n.so'
        shutil.copyfile(self.plugin, plugin)
        report = self.observe([self.driver, "load", plugin])
        self.assertIn(str(plugin), report["libraries"])
        self.assertIn(str(self.probe), report["libraries"])
        self.assertEqual(report["library_digests"][str(plugin)], sha256(self.plugin))
        plugin.write_bytes(b"replaced after exit")
        self.assertEqual(collect(self.output), report)

    def test_fork_and_exec_cannot_publish(self):
        self.observe([self.driver, "children", self.output])
        self.assertEqual(list(self.work.iterdir()), [self.output])

    def test_snapshot_excludes_already_unloaded_plugin(self):
        data = self.observe([self.driver, "unload", self.plugin])
        self.assertNotIn(str(self.plugin), data["libraries"])

    def test_normal_failure_still_reports(self):
        self.observe([self.driver, "failed"], status=7)

    def test_abrupt_exit_is_explicitly_missing(self):
        subprocess.run([self.driver, "abrupt"], env=self.env | self.overrides, check=True)
        with self.assertRaisesRegex(AdiakError, "No Adiak observation"):
            collect(self.output)

    def test_cannot_replace_existing_output_after_preflight(self):
        self.output.write_bytes(b"primary")
        proc = subprocess.run(
            ["/bin/true"], capture_output=True, check=True, env=self.env | self.overrides
        )
        self.assertIn(b"cannot publish", proc.stderr)
        self.assertEqual(self.output.read_bytes(), b"primary")
        self.assertEqual(list(self.work.iterdir()), [self.output])

    def test_same_bytes_different_inode_or_missing_file_at_exit(self):
        plugin, other = self.work / "plugin.so", self.work / "replacement.so"
        for mode, reason in (("swap", "does not match loaded mapping"), ("remove", "cannot open")):
            shutil.copyfile(self.plugin, plugin)
            shutil.copyfile(self.plugin, other)
            subprocess.run(
                [self.driver, mode, plugin, other], check=True, env=self.env | self.overrides
            )
            with self.subTest(mode=mode), self.assertRaisesRegex(AdiakError, reason):
                collect(self.output)
            self.output.unlink()

    def test_application_own_adiak_is_left_alone(self):
        prefix = self.probe.parent.parent
        archive = prefix / "lib/libadiak.a"
        if not archive.is_file():
            self.skipTest("requires the full Adiak installation next to the probe")
        # Export the real Adiak state from the target. It must remain usable by the app.
        source = self.work / "own.c"
        source.write_text("""
#include <adiak.h>
#include <adiak_tool.h>
#include <stdio.h>
int main(void) {
    adiak_value_t *version;
    adiak_init(NULL);
    if (adiak_adiakversion() ||
        adiak_get_nameval("adiakversion", NULL, &version, NULL, NULL)) return 1;
    puts(version->v_ptr);
    adiak_fini();
    return adiak_clean();
}
""")
        binary = self.work / "own"
        subprocess.run(
            ["cc", "-rdynamic", "-I", prefix / "include", source, archive, "-ldl", "-o", binary],
            check=True,
        )
        result = subprocess.check_output([binary], env=self.env | self.overrides)
        self.assertEqual(result, b"0.5.0\n")
        with self.assertRaisesRegex(AdiakError, "already exports Adiak"):
            collect(self.output)

    def poisson_command(self):
        solver, problem = Path(SOLVER).resolve(strict=True), Path(PROBLEM).resolve(strict=True)
        (self.work / "config.json").write_text('{"method":"direct","rtol":1e-12,"maxiter":2000}')
        return [solver, "--in", problem, "--config", "config.json", "--out"]

    @unittest.skipUnless(SOLVER and PROBLEM, "set PRAXIC_ADIAK_SOLVER and PRAXIC_ADIAK_PROBLEM")
    def test_poisson_petsc(self):
        command = self.poisson_command()
        before = sha256(PROBLEM)
        subprocess.run(
            [*command, "control.h5", "--info-out", "control.json"],
            cwd=self.work,
            env=self.env,
            check=True,
            timeout=45,
        )
        self.assertFalse(self.output.exists())
        data = self.observe([*command, "observed.h5", "--info-out", "observed.json"])
        self.assertEqual(sha256(PROBLEM), before)
        self.assertEqual(sha256(self.work / "control.h5"), sha256(self.work / "observed.h5"))
        for component in ("libpetsc", "libmpi.", "libhdf5"):
            self.assertTrue(any(component in Path(p).name for p in data["library_digests"]))

    @unittest.skipUnless(
        SOLVER and PROBLEM and MPIEXEC, "set Poisson paths and PRAXIC_ADIAK_MPIEXEC"
    )
    def test_poisson_one_mpi_rank(self):
        rank_env = [f"{k}={v}" for k, v in self.overrides.items()]
        solver = self.poisson_command()
        command = [
            MPIEXEC,
            "-n",
            "1",
            "/usr/bin/env",
            *rank_env,
            *solver,
            "out.h5",
            "--info-out",
            "rank.json",
        ]
        launcher_pid = self.launch(command, self.env)
        rank = collect(self.output)
        self.assertNotEqual(rank["pid"], launcher_pid)
        self.assertEqual(rank["executable"], str(solver[0]))
        self.assertEqual(rank["executable_digest"], sha256(solver[0]))
        self.assertTrue(any("libmpi." in Path(p).name for p in rank["library_digests"]))
        self.assertGreater((self.work / "out.h5").stat().st_size, 0)

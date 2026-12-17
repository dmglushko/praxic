import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from praxic_evidence import capture, flow_cache
from praxic_evidence.instruments.spack import collect, make_manifest, observe
from praxic_evidence.store import Store, canonical, digest

# Genuine one-root Spack 1.2.3 lock. Its declared version describes the fixture
# host. The files hashed by these offline tests are always the local ones.
FIXTURE = Path(__file__).resolve().parents[1] / "examples/instruments/spack/glibc.lock"
TRUE = Path("/usr/bin/true")


@unittest.skipUnless(Path("/usr/bin/ld.so").exists() and TRUE.exists(), "requires glibc ld.so")
class SpackTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        overrides = {k: "" for k in os.environ if k.startswith("LD_") or k == "GLIBC_TUNABLES"}
        self.enterContext(mock.patch.dict(os.environ, overrides))
        self.path = self.root / "manifest.json"
        self.manifest = make_manifest(FIXTURE, TRUE)
        self.path.write_bytes(canonical(self.manifest))

    def test_hashes_actual_bytes_and_matches_staged_copy(self):
        record = collect(self.path, TRUE)
        self.assertTrue(record["applicable"])
        self.assertEqual(record["version"], "1.2.3")
        self.assertEqual(record["packages"][0]["libraries"], ["libc.so.6"])
        self.assertEqual(record["observed"]["executable_digest"], digest(TRUE.read_bytes()))
        for library in record["observed"]["libraries"].values():
            path = Path(library["path"])
            self.assertEqual(path, path.resolve(strict=True))
            self.assertEqual(library["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        staged = Path(shutil.copyfile(TRUE, self.root / "staged binary"))
        staged.chmod(0o600)
        self.path.write_text(json.dumps(self.manifest, indent=4))
        self.assertEqual(collect(self.path, staged), record)
        self.assertEqual(json.loads(canonical(record)), record)

    def test_rejects_changed_solver_before_resolving_it(self):
        other = self.root / "changed"
        other.write_bytes(TRUE.read_bytes() + b"different")
        with (
            mock.patch("subprocess.run", side_effect=AssertionError("unexpected loader call")),
            self.assertRaisesRegex(ValueError, "Executable digest mismatch"),
        ):
            collect(self.path, other)
        changed = make_manifest(FIXTURE, other)
        self.assertNotEqual(changed["spec_digest"], self.manifest["spec_digest"])

    def test_missing_files_unbound_lock_and_invalid_json_fail(self):
        absent = self.root / "missing"
        for lock, binary in ((absent, TRUE), (self.path, absent), (FIXTURE, TRUE)):
            with self.subTest(lock=lock, binary=binary), self.assertRaises(ValueError):
                collect(lock, binary)
        for content in (b"", b"null", b'{"a":1,"a":2}', b'{"roots":[]}'):
            self.path.write_bytes(content)
            with self.subTest(content=content), self.assertRaises(ValueError):
                collect(self.path, TRUE)

    def test_tampered_spec_and_incomplete_library_pins_fail(self):
        self.manifest["spack_lock"]["spack"]["version"] = "different"
        self.path.write_bytes(canonical(self.manifest))
        with self.assertRaisesRegex(ValueError, "manifest digest mismatch"):
            collect(self.path, TRUE)
        incomplete = make_manifest(FIXTURE, TRUE)
        del incomplete["observed"]["libraries"]["libc.so.6"]
        del incomplete["spec_digest"]
        incomplete["spec_digest"] = digest(canonical(incomplete))
        self.path.write_bytes(canonical(incomplete))
        with self.assertRaisesRegex(ValueError, "libc.so.6"):
            collect(self.path, TRUE)

    def test_native_lock_must_have_a_matching_spack_dag_hash(self):
        lock = json.loads(FIXTURE.read_bytes())
        node = next(iter(lock["concrete_specs"].values()))
        node["arch"]["platform_os"] = "changed"
        self.path.write_text(json.dumps(lock))
        with self.assertRaisesRegex(ValueError, "Stale Spack DAG hash"):
            make_manifest(self.path, TRUE)

    def test_rejects_bad_external_bindings_even_at_preparation(self):
        for problem in ("root", "node", "version", "prefix", "unmapped", "unknown", "duplicate"):
            lock = json.loads(FIXTURE.read_bytes())
            node = next(iter(lock["concrete_specs"].values()))
            attrs = node["external"]["extra_attributes"]
            if problem == "root":
                lock["roots"].clear()
            elif problem == "node":
                lock["concrete_specs"].clear()
            elif problem == "version":
                node["version"] = "2.4"
            elif problem == "prefix":
                node["external"]["path"] = "/outside"
            elif problem == "unmapped":
                attrs.clear()
            elif problem == "unknown":
                attrs["praxic_sonames"] = "libfictional.so.1"
            elif problem == "duplicate":
                attrs["praxic_sonames"] = "libc.so.6 libc.so.6"
            self.path.write_text(json.dumps(lock))
            with self.subTest(problem=problem), self.assertRaises(ValueError):
                make_manifest(self.path, TRUE)

    def test_refuses_loader_overrides_and_non_elf(self):
        for key in (
            "LD_PRELOAD",
            "LD_LIBRARY_PATH",
            "LD_AUDIT",
            "LD_TRACE_LOADED_OBJECTS",
            "GLIBC_TUNABLES",
        ):
            with (
                self.subTest(key=key),
                mock.patch.dict(os.environ, {key: "changed"}),
                self.assertRaisesRegex(ValueError, key),
            ):
                collect(self.path, TRUE)
        with self.assertRaises(ValueError):
            observe(self.path)

    def test_optional_program_address_keeps_all_resolved_files(self):
        observed = self.manifest["observed"]
        trace = subprocess.run(
            ["/usr/bin/ld.so", "--list", TRUE],
            env={"LC_ALL": "C", "LD_TRACE_LOADED_OBJECTS": "2"},
            text=True,
            capture_output=True,
            check=True,
        )
        with mock.patch("subprocess.run", return_value=trace):
            self.assertEqual(collect(self.path, TRUE)["observed"], observed)

        rows = [
            f"\t{name} => {item['path']} (0x1234)" for name, item in observed["libraries"].items()
        ]
        program = "\t (0x00007739fdc4f000)"
        vdso = "\tlinux-vdso.so.1 (0x00007739fdc5e000)"

        def replay(lines):
            output = subprocess.CompletedProcess([], 0, "\n".join(lines) + "\n", "")
            with mock.patch("subprocess.run", return_value=output):
                return collect(self.path, TRUE)["observed"]

        for prefix in ([], [vdso], [program], [program, vdso]):
            with self.subTest(prefix=prefix):
                self.assertEqual(replay([*prefix, *rows]), observed)
        for bad in (
            [program, vdso, *rows[1:]],
            [vdso, program, *rows],
            [*rows, program],
            [program, program, *rows],
            [vdso, vdso, *rows],
            [program, "\tlibmissing.so => not found", *rows],
            ["\tunknown.so (0x1234)", *rows],
            ["\t (not-an-address)", *rows],
        ):
            with self.subTest(lines=bad), self.assertRaises(ValueError):
                replay(bad)

    def test_incomplete_or_unreadable_setup_trace_fails(self):
        for paths in ([], ["relative.so"], [str(self.root / "missing.so")]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                make_manifest(FIXTURE, TRUE, help_libraries=paths)

    @unittest.skipUnless(shutil.which("cc"), "requires a C compiler for a private ELF library")
    def test_library_drift_at_same_path_invalidates_real_workflow_key(self):
        library, binary = self.root / "libsensitivity.so", self.root / "program"

        def compile_c(source, *args):
            subprocess.run(
                ["cc", "-x", "c", "-", *args], input=source, cwd=self.root, text=True, check=True
            )

        compile_c("int f(void) { return 7; }", "-shared", "-fPIC", "-o", library)
        compile_c(
            "extern int f(void); int main(void) { return f(); }",
            "-L.",
            "-lsensitivity",
            "-Wl,-rpath,$ORIGIN",
            "-o",
            binary,
        )
        store = Store(self.root)
        store.init()

        def prepare():
            self.path.write_bytes(canonical(make_manifest(FIXTURE, binary)))
            record = collect(self.path, binary)
            fields = capture.prepare(
                store, [str(binary)], cwd=self.root, conditions={"spack": record["spec_digest"]}
            )
            return record, flow_cache.key({**fields, "outputs": []})

        old, old_key = prepare()
        self.assertEqual(prepare(), (old, old_key))
        compile_c("int f(void) { return 9; }", "-shared", "-fPIC", "-o", library)
        with self.assertRaisesRegex(ValueError, "libsensitivity.so"):
            collect(self.path, binary)
        new, new_key = prepare()
        self.assertEqual(old["lock_digest"], new["lock_digest"])
        self.assertEqual(old["observed"]["executable_digest"], new["observed"]["executable_digest"])
        self.assertNotEqual(old["spec_digest"], new["spec_digest"])
        self.assertNotEqual(old_key, new_key)
        library.unlink()
        with self.assertRaisesRegex(ValueError, "libsensitivity.so"):
            collect(self.path, binary)


@unittest.skipUnless(os.environ.get("PRAXIC_SPACK_MANIFEST"), "set PRAXIC_SPACK_MANIFEST")
class PoissonSpackTest(unittest.TestCase):
    def test_real_poisson_externals(self):
        from examples.instruments.spack.prepare import declarations

        manifest = Path(os.environ["PRAXIC_SPACK_MANIFEST"])
        solver = Path(os.environ["PRAXIC_SPACK_EXECUTABLE"])
        record = collect(manifest, solver)
        observed = record["observed"]
        self.assertEqual(observed["executable_digest"], digest(solver.read_bytes()))
        self.assertEqual(record["version"], "1.2.3")
        self.assertEqual(len(record["packages"]), 5)
        self.assertEqual(len({p["dag_hash"] for p in record["packages"]}), 5)
        environment = declarations(observed["libraries"])["spack"]
        self.assertCountEqual([p["spec"] for p in record["packages"]], environment["specs"])
        self.assertEqual(
            {p["name"] for p in record["packages"]}, {"petsc", "openmpi", "openblas", "hdf5"}
        )
        for package in record["packages"]:
            externals = environment["packages"][package["name"]]["externals"]
            declaration = next(e for e in externals if e["spec"] == package["spec"])
            attrs = declaration["extra_attributes"].copy()
            self.assertEqual(package["libraries"], attrs.pop("praxic_sonames").split())
            self.assertEqual(package["attributes"], attrs)
            for name in package["libraries"]:
                file = observed["libraries"][name]
                self.assertEqual(digest(Path(file["path"]).read_bytes()), file["sha256"])
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(shutil.copyfile(solver, Path(tmp) / "solver"))
            self.assertEqual(collect(manifest, staged), record)
            with staged.open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(ValueError, "Executable digest mismatch"):
                collect(manifest, staged)

    def test_traced_libraries_match_a_fresh_single_cpu_help_invocation(self):
        from examples.instruments.spack.prepare import help_libraries

        manifest = Path(os.environ["PRAXIC_SPACK_MANIFEST"])
        solver = Path(os.environ["PRAXIC_SPACK_EXECUTABLE"])
        record = collect(manifest, solver)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "home").mkdir()
            (root / "tmp").mkdir()
            paths = help_libraries(root, solver, record["observed"])
            probe = record["help_probe"]
            self.assertEqual(sorted(set(paths)), probe["initialized"])
            startup = {item["path"] for item in record["observed"]["libraries"].values()}
            resolved = {str(Path(p).resolve(strict=True)) for p in paths}
            entries = probe["additional_libraries"]
            self.assertLessEqual(startup, resolved)
            self.assertEqual({e["path"] for e in entries.values()}, resolved - startup)
            for name, pin in entries.items():
                self.assertEqual(pin["sha256"], digest(Path(name).read_bytes()))
            if entries:
                # Even with a new manifest checksum, a stale plugin pin is invalid.
                data = json.loads(manifest.read_bytes())
                extra = data["help_probe"]["additional_libraries"]
                extra[next(iter(entries))]["sha256"] = "0" * 64
                del data["spec_digest"]
                data["spec_digest"] = digest(canonical(data))
                corrupted = root / "changed.json"
                corrupted.write_bytes(canonical(data))
                with self.assertRaisesRegex(ValueError, "--help probe"):
                    collect(corrupted, solver)

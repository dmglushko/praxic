import json
import os
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from praxic_evidence.instruments import hwloc
from praxic_evidence.store import Error, canonical, digest

# Sparse OS CPU numbers, non-contiguous siblings, a memory-only node and
# repeated core numbers across packages. The empty middle block is significant.
XML = b"""<topology version="2.0">
  <object type="Machine" cpuset="0x1,,0x24" allowed_cpuset="0x4">
    <info name="Backend" value="Linux"/>
    <info name="Architecture" value="x86_64"/>
    <info name="hwlocVersion" value="2.10.0"/>
    <info name="HostName" value="private-host"/>
    <info name="DMIProductSerial" value="private-serial"/>
    <object type="NUMANode" os_index="9" cpuset="0x1,,0x4" local_memory="1234"/>
    <object type="NUMANode" os_index="4" cpuset="0x0"/>
    <object type="NUMANode" os_index="1" cpuset="0x20"/>
    <object type="Package" cpuset="0x20">
      <info name="CPUModel" value="Model B"/>
      <object type="Core" os_index="0" cpuset="0x20">
        <object type="PU" os_index="5" cpuset="0x20"/>
      </object>
    </object>
    <object type="Package" cpuset="0x1,,0x4">
      <info name="CPUModel" value="Model A"/>
      <object type="L3Cache" cache_size="8192" cpuset="0x1,,0x4">
        <object type="Core" os_index="0" gp_index="12" cpuset="0x1,,0x4">
          <object type="PU" os_index="64" cpuset="0x1,,0x0"/>
          <object type="PU" os_index="2" cpuset="0x4"/>
        </object>
      </object>
    </object>
  </object>
</topology>"""


class ObservationTest(unittest.TestCase):
    def test_sparse_cpu_numbers_and_locality(self):
        result = hwloc._snapshot(XML, [64])
        self.assertEqual(result["cpu_model"], "Model A")
        self.assertEqual(result["locality"], {"cores": [[2, 64]], "numa_nodes": [9]})
        topology = result["topology"]
        self.assertEqual(topology["cpus"], [2, 5, 64])
        self.assertEqual(topology["cores"], [[2, 64], [5]])
        self.assertEqual(topology["packages"], [[2, 64], [5]])
        self.assertEqual(topology["numa_nodes"][1], {"os_index": 4, "cpus": []})
        self.assertEqual(result["topology_digest"], digest(canonical(topology)))
        self.assertNotIn(b"private-", canonical(result))
        mixed = hwloc._snapshot(XML, [5, 64])
        self.assertIsNone(mixed["cpu_model"])
        self.assertEqual(mixed["locality"]["numa_nodes"], [1, 9])
        self.assertEqual(result["topology_digest"], mixed["topology_digest"])

    def test_incomplete_cpu_model_is_not_extrapolated(self):
        partial = XML.replace(b'<info name="CPUModel" value="Model B"/>', b"")
        self.assertIsNone(hwloc._snapshot(partial, [5])["cpu_model"])
        self.assertIsNone(hwloc._snapshot(partial, [2, 5])["cpu_model"])
        self.assertEqual(hwloc._snapshot(partial, [2])["cpu_model"], "Model A")

    def test_digest_tracks_hardware_and_ignores_volatile_metadata(self):
        result = hwloc._snapshot(XML, [2])
        changed = (
            XML.replace(b"private-", b"other-")
            .replace(b'gp_index="12"', b'gp_index="33"')
            .replace(b'allowed_cpuset="0x4"', b'allowed_cpuset="0x24"')
            .replace(b'local_memory="1234"', b'local_memory="2345"')
            .replace(b"2.10.0", b"2.12.0")
        )
        self.assertEqual(hwloc._snapshot(changed, [2]), result | {"version": "2.12.0"})
        for old, new in [(b"Model B", b"Model C"), (b"8192", b"16384"), (b"x86_64", b"arm")]:
            with self.subTest(old=old):
                other = hwloc._snapshot(XML.replace(old, new), [2])
                self.assertNotEqual(other["topology_digest"], result["topology_digest"])

    def test_missing_library_or_incompatible_api(self):
        hwloc._library.cache_clear()
        for lib in (
            OSError("library missing"),
            SimpleNamespace(),
            SimpleNamespace(hwloc_get_api_version=Mock(return_value=0x00020400)),
            SimpleNamespace(hwloc_get_api_version=Mock(return_value=0x00030000)),
        ):
            with (
                self.subTest(lib=lib),
                patch.object(
                    hwloc.C,
                    "CDLL",
                    side_effect=lib if isinstance(lib, OSError) else None,
                    return_value=lib,
                ),
                self.assertRaises(Error) as caught,
            ):
                hwloc.collect()
            self.assertEqual(caught.exception.code, "hwloc_unavailable")

    def test_redirected_discovery_is_refused_before_loading(self):
        for name in ("HWLOC_SYNTHETIC", "HWLOC_XMLFILE", "HWLOC_FSROOT", "HWLOC_CPUID_PATH"):
            with (
                self.subTest(name=name),
                patch.dict(os.environ, {name: "alternate", "HWLOC_THISSYSTEM": "1"}),
                patch.object(hwloc, "_library") as load,
                self.assertRaisesRegex(Error, name),
            ):
                hwloc.collect()
            load.assert_not_called()

    def test_affinity_change_or_disagreement(self):
        for masks in (({2}, {5}), ({5}, {5}), PermissionError("denied")):
            with (
                self.subTest(masks=masks),
                patch.object(hwloc, "_library"),
                patch.object(hwloc, "_observe", return_value=([2], XML)),
                patch.object(os, "sched_getaffinity", side_effect=masks),
                self.assertRaises(Error) as caught,
            ):
                hwloc.collect()
            self.assertEqual(caught.exception.code, "hwloc_failed")

    def test_invalid_export_or_cpu_outside_topology(self):
        for xml, cpu in (
            (b"<", 2),
            (XML.replace(b"Linux", b"Synthetic"), 2),
            (XML.replace(b"hwlocVersion", b"other"), 2),
            (XML.replace(b'os_index="64"', b'os_index="2"'), 2),
            (XML.replace(b'os_index="9"', b'os_index="4"'), 2),
            (XML.replace(b'type="Core" os_index="0" cpuset="0x20"', b'type="Core"'), 2),
            (XML.replace(b"0x24", b"0x100000000"), 2),
            (XML, 3),
        ):
            with (
                self.subTest(xml=xml[:100], cpu=cpu),
                patch.object(hwloc, "_library"),
                patch.object(hwloc, "_observe", return_value=([cpu], xml)),
                patch.object(os, "sched_getaffinity", return_value={cpu}),
                self.assertRaisesRegex(Error, "invalid hwloc topology"),
            ):
                hwloc.collect()


class InstalledHwlocTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            hwloc._library()
        except Error as exc:
            raise unittest.SkipTest(str(exc)) from exc
        cls.cpus = sorted(os.sched_getaffinity(0))

    def taskset(self, cpus):
        if not shutil.which("taskset"):
            self.skipTest("requires Linux taskset")
        script = """
import json, os
from praxic_evidence.instruments.hwloc import collect
before = sorted(os.sched_getaffinity(0))
data = collect()
assert before == data["affinity"] == sorted(os.sched_getaffinity(0))
print(json.dumps(data, allow_nan=False))
"""
        child = subprocess.run(
            [
                "taskset",
                "-c",
                ",".join(map(str, cpus)),
                sys.executable,
                "-B",
                "-E",
                "-S",
                "-c",
                script,
            ],
            cwd=Path(__file__).resolve().parents[1],
            check=False,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        result = json.loads(child.stdout)
        self.assertEqual(result["affinity"], cpus)
        self.assertTrue(result["version"].startswith("2."))
        self.assertEqual(result["topology_digest"], digest(canonical(result["topology"])))
        self.assertTrue(set(self.cpus).issubset(result["topology"]["cpus"]))
        return result

    def test_taskset_one_cpu(self):
        self.taskset([self.cpus[-1]])

    def test_taskset_two_cpus_same_topology_as_one(self):
        if len(self.cpus) < 2:
            self.skipTest("requires two allowed CPUs")
        one = self.taskset([self.cpus[-1]])
        two = self.taskset([self.cpus[0], self.cpus[-1]])
        self.assertEqual(one["topology"], two["topology"])
        self.assertEqual(one["topology_digest"], two["topology_digest"])

    def test_worker_thread_rebinding_is_observed_on_every_call(self):
        if len(self.cpus) < 2:
            self.skipTest("requires two allowed CPUs")

        def observe(cpu):
            os.sched_setaffinity(0, {cpu})
            return hwloc.collect()

        with ThreadPoolExecutor(max_workers=1) as pool:
            first, last = pool.map(observe, [self.cpus[0], self.cpus[-1]])
        self.assertEqual(first["affinity"], [self.cpus[0]])
        self.assertEqual(last["affinity"], [self.cpus[-1]])
        self.assertEqual(first["topology_digest"], last["topology_digest"])
        self.assertEqual(sorted(os.sched_getaffinity(0)), self.cpus)

    def test_native_failure_releases_bitmap_and_topology(self):
        lib = hwloc._library()
        failure = Mock(return_value=-1)
        failure.__name__ = "hwloc_get_cpubind"
        with (
            patch.object(lib, "hwloc_get_cpubind", failure),
            patch.object(lib, "hwloc_bitmap_free", wraps=lib.hwloc_bitmap_free) as free,
            patch.object(
                lib, "hwloc_topology_destroy", wraps=lib.hwloc_topology_destroy
            ) as destroy,
            self.assertRaisesRegex(Error, "hwloc_get_cpubind failed"),
        ):
            hwloc._observe(lib)
        free.assert_called_once()
        destroy.assert_called_once()

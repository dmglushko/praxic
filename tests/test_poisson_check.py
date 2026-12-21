"""Portable projection tests and optional checks against an exported Poisson table."""

import contextlib
import io
import json
import math
import os
import sys
import tempfile
import unittest
from array import array
from collections import Counter
from copy import deepcopy
from itertools import combinations, product
from pathlib import Path
from unittest.mock import MagicMock, patch

from praxic_evidence import dispatch, tables
from praxic_evidence import poisson_check as pc
from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store, canonical, parse


def _mesh():
    # Two cubes, each split into six tetrahedra along a body diagonal.
    points = list(product((0, 2, 4), (0, 2), (0, 2)))
    half = [(0, 4, 6, 7), (0, 5, 4, 7), (0, 6, 2, 7), (0, 2, 3, 7), (0, 1, 5, 7), (0, 3, 1, 7)]
    cells = half + [tuple(v + 4 for v in t) for t in half]
    faces = Counter(f for t in cells for f in combinations(sorted(t), 3))
    elements = []
    for face, count in faces.items():
        if count == 1:
            xs = {points[v][0] for v in face}
            marker = 2 if xs == {0} else 3 if xs == {4} else 4
            elements.append((2, 2, marker, 1, *(v + 1 for v in face)))
    elements.extend((4, 2, 1, 1, *(v + 1 for v in t)) for t in cells)
    lines = [
        "$MeshFormat",
        "2.2 0 8",
        "$EndMeshFormat",
        "$PhysicalNames",
        "4",
        '2 2 "0V"',
        '2 3 "1V"',
        '2 4 "D0"',
        '3 1 "oxide"',
        "$EndPhysicalNames",
    ]
    for section, rows in (("Nodes", points), ("Elements", elements)):
        lines.extend(["$" + section, str(len(rows))])
        lines.extend(" ".join(map(str, (i, *r))) for i, r in enumerate(rows, 1))
        lines.append("$End" + section)
    return "\n".join(lines).encode()


def _files(degree, relative=0.001):
    """JSON fixture for the inclusive boundary. No HDF5 parser is needed for this layer."""
    dofs, fixed, nnz = (12, 8, 14) if degree == 1 else (45, 18, 325)
    h1 = math.hypot(1 / 1.5, 4 / (1.5 * math.sinh(4 / 1.5)))
    energy = math.sqrt(3.9) * math.hypot(h1, 1 / 1.5)
    diff = {
        "error_target": "exact",
        "exclusion_radius": 0,
        "metal_potential_error": 0,
        "excluded_elements": 0,
        "metal_elements": 0,
        "skipped_points": 0,
        "measured_volume": 16,
        "max_error": relative,
        "l2_error": relative,
        "l2_exact": 1.0,
        "h1_error": 0.1,
        "h1_exact": h1,
        "energy_error": math.sqrt(3.9) * math.hypot(0.1, relative / 1.5),
        "energy_exact": energy,
    }
    for norm in ("l2", "h1", "energy"):
        for label in ("p50", "p95", "max"):
            diff[f"{norm}_local_{label}_error"] = diff[norm + "_error"] / 4
    metrics = {
        "degree": degree,
        "n_nodes": 12,
        "n_elements": 12,
        "limit_ppm": 1000,
        "l2_rel": repr(relative),
        "h1_rel": repr(0.1 / h1),
        "energy_rel": repr(diff["energy_error"] / energy),
        "passes": int(relative <= 0.001),
    }

    def info(name, **values):
        return {"type": name + "Result::Info", "warnings": [], **values}

    return {
        "case.json": deepcopy(pc._REFERENCE),
        "assembly.json": {"degree": degree, "threads": 1},
        "solve.json": {"maxiter": 2000, "method": "direct", "rtol": 1e-12},
        "case.info": info(
            "CaseInputs",
            case="planar_layers",
            materials=1,
            charges=0,
            default_exclusion_radius=0,
            boundary_error_bound=0,
        ),
        "geometry.geo": b"slab",
        "materials.yaml": pc._MATERIAL,
        "charges.cha": b"",
        "out.msh": _mesh(),
        "import.info": info("MeshImport"),
        "stats.info": info("MeshQuality", n_nodes=12, n_elements=12, volume_total=16),
        "assembly.info": info("Assembly", nnz=nnz, n_dirichlet=fixed),
        "solve.info": info("Solver", iterations=1, residual=1e-15),
        "solver-meta.json": {"threads": 1, "ranks": 1},
        "solution.info": info("SolutionBuild", n_nodes=dofs),
        "diff.info": info("ErrorEvaluation", **diff),
        "metrics.json": metrics,
        **{
            key + ".h5": b"\x89HDF\r\n\x1a\n" + key.encode()
            for key in ("mesh", "stats", "problem", "solver_result", "solution", "diff")
        },
    }


def _report(store, degree, files, *, exit_code=0, extra=(), charges=None):
    """Build the subset of a dispatch report read by the checker, with real object IDs."""
    tokens = {
        key: store.put_blob(data if isinstance(data, bytes) else json.dumps(data).encode())
        for key, data in files.items()
    }
    prefix, nodes = f"p{degree}_", {}

    def stage(name, flags, outputs, *, args=(), sources=None):
        argv = ["unavailable-program", *args]
        inputs = dict(sources or {})
        for flag, path in flags.items():
            argv += ["--" + flag, path]
            inputs[path] = path
        if "info.json" in outputs:
            argv += ["--info-out", "info.json"]
        if "out.h5" in outputs:
            argv += ["--out", "out.h5"]
        records = [{"path": k, "blob": tokens[v]} for k, v in inputs.items()]
        request = store.add("request", name, {"argv": argv, "inputs": records})["id"]
        result = {
            "request": request,
            "status": "succeeded",
            "signal": None,
            "error": None,
            "exit_code": exit_code if name.endswith("_assess") else 0,
            "outputs": {k: tokens[v] for k, v in outputs.items()},
        }
        execution = store.add("execution", name, result, parents=[request])["id"]
        artifacts = {}
        for path, key in outputs.items():
            fields = {"execution": execution, "source": path, "blob": tokens[key]}
            artifacts[path] = store.add("artifact", name, fields, parents=[execution])["id"]
        fields = {"execution": execution, "producer": request, "outputs": artifacts}
        step = store.add("scheduled_step", name, fields, parents=artifacts.values())
        nodes[name] = {**fields, "id": step["id"]}

    stage(
        "case_inputs",
        {"config": "case.json"},
        {
            "info.json": "case.info",
            "geometry.geo": "geometry.geo",
            "materials.yaml": "materials.yaml",
            "charges.cha": "charges.cha",
        },
        args=[
            "--geo-out",
            "geometry.geo",
            "--materials-out",
            "materials.yaml",
            "--charges-out",
            "charges.cha",
        ],
    )
    stage(
        "gmsh",
        {},
        {"out.msh": "out.msh"},
        sources={"geometry.geo": "geometry.geo"},
        args=[
            "-setnumber",
            "h_max",
            "2",
            "geometry.geo",
            "-3",
            "-format",
            "msh22",
            "-order",
            "1",
            "-o",
            "out.msh",
        ],
    )
    stage(
        "import_mesh",
        {"mesh": "out.msh", "material": "materials.yaml"},
        {"out.h5": "mesh.h5", "info.json": "import.info"},
        args=(
            ["trial/import_measured.py", "import", "staged.cha", "--screening", "on"]
            if charges
            else ["--screening", "on"]
        ),
        sources={"staged.cha": charges} if charges else {},
    )
    stage("mesh_stats", {"mesh": "mesh.h5"}, {"out.h5": "stats.h5", "info.json": "stats.info"})
    stage(
        prefix + "assemble_native",
        {"mesh": "mesh.h5", "config": "assembly.json"},
        {"out.h5": "problem.h5", "info.json": "assembly.info"},
    )
    stage(
        prefix + "solve_native",
        {"in": "problem.h5", "config": "solve.json"},
        {
            "out.h5": "solver_result.h5",
            "info.json": "solve.info",
            "solver-meta.json": "solver-meta.json",
        },
    )
    stage(
        prefix + "build_solution",
        {"problem": "problem.h5", "solver-result": "solver_result.h5"},
        {"out.h5": "solution.h5", "info.json": "solution.info"},
    )
    stage(
        prefix + "diff_solution",
        {"mesh": "mesh.h5", "solution": "solution.h5", "config": "case.json"},
        {"out.h5": "diff.h5", "info.json": "diff.info"},
    )
    stage(
        prefix + "assess",
        {},
        {"metrics.json": "metrics.json"},
        args=["--limit-ppm", "1000", *extra],
        sources={
            "solution.h5": "solution.h5",
            "solver_result.h5": "solver_result.h5",
            "diff.h5": "diff.h5",
            "diff.info.json": "diff.info",
            "stats.info.json": "stats.info",
        },
    )
    ids = {k: n["id"] for k, n in nodes.items()}
    run = store.add("manager_run", "test", {"nodes": ids}, parents=ids.values())
    return {"id": run["id"], "nodes": nodes}


class PoissonCheckTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()))
        self.store.init()

    def test_exact_gate_store_and_read_only_view(self):
        with patch.dict(sys.modules, {"numpy": None, "h5py": None}):
            for d, e, ppb, passed in [
                (1, math.nextafter(0.001, math.inf), 1_000_001, 0),
                (2, 0.001, 1_000_000, 1),
                (2, 8.347749478476619e-5, 83478, 1),
            ]:
                report = _report(self.store, d, _files(d, e))
                inventory = self.store.ids()
                result = pc.check(self.store, report, d)
                self.assertEqual(pc.check(View(self.store), report, d), result)
                self.assertEqual(parse(canonical(result)), result)
                self.assertEqual((result["l2_rel_ceil_ppb"], result["passes"]), (ppb, passed))
                self.assertEqual(result["checked"], "json+gmsh")
                with self.assertRaises(Error) as caught:
                    pc.check(self.store, report, d, hdf5=True)
                self.assertEqual(caught.exception.code, "missing_dependency")
                self.assertEqual(self.store.ids(), inventory)

    def test_shallow_check_streams_hdf5_and_checks_bytes_past_the_signature(self):
        files = _files(2)
        files["mesh.h5"] += bytes((2 << 20) + 1)
        report = _report(self.store, 2, files)
        key = self.store.get(report["nodes"]["import_mesh"]["outputs"]["out.h5"])["blob"]
        original = self.store.blob

        def small_only(blob):
            self.assertNotEqual(blob, key, "whole HDF5 file loaded into memory")
            return original(blob)

        with patch.object(self.store, "blob", side_effect=small_only):
            self.assertEqual(pc.check(View(self.store), report, 2)["passes"], 1)
            (self.store.path / "blobs" / key).chmod(0o600)
            with (self.store.path / "blobs" / key).open("r+b") as file:
                file.seek(-1, 2)
                file.write(b"x")
            with self.assertRaises(Error) as caught:
                pc.check(self.store, report, 2)
            self.assertEqual(caught.exception.code, "corrupt")

    def test_native_parser_only_sees_verified_private_copy(self):
        reader = MagicMock()
        data = _files(2)["mesh.h5"]
        key = self.store.put_blob(data)
        with pc._verified_hdf5(reader, View(self.store), "mesh", key) as (_, size):
            staged, mode = reader.File.call_args.args
            self.assertEqual((mode, size), ("r", len(data)))
            (self.store.path / "blobs" / key).chmod(0o600)
            with (self.store.path / "blobs" / key).open("r+b") as file:
                file.seek(-1, 2)
                file.write(b"x")
            self.assertEqual(staged.read(), data)
        self.assertTrue(staged.closed)
        with self.assertRaises(Error) as caught, pc._verified_hdf5(reader, self.store, "mesh", key):
            self.fail("corrupt bytes exposed")
        self.assertEqual(caught.exception.code, "corrupt")
        reader.File.assert_called_once()

    def test_forged_assessment_does_not_change_any_hdf5_blob(self):
        files = _files(2)
        original = _report(self.store, 2, files)
        self.assertEqual(pc.check(self.store, original, 2)["passes"], 1)
        for key, forged in [
            ("l2_rel", "0"),
            ("l2_rel", "0.00100000000000000001"),
            ("h1_rel", "0.0"),
            ("energy_rel", "NaN"),
            ("degree", 1),
            ("n_nodes", True),
            ("n_elements", 13),
            ("limit_ppm", 1001),
            ("passes", 0),
            ("passes", True),
        ]:
            with self.subTest(key=key, forged=forged):
                changed = files | {"metrics.json": files["metrics.json"] | {key: forged}}
                bad = _report(self.store, 2, changed)
                self.assertNotEqual(bad["id"], original["id"])
                for name, node in original["nodes"].items():
                    if "out.h5" in node["outputs"]:
                        self.assertEqual(bad["nodes"][name], node)
                with self.assertRaises(Error) as caught:
                    pc.check(self.store, bad, 2)
                self.assertEqual(caught.exception.code, "metric_mismatch")

    def test_importer_charge_source_and_parallel_node_names(self):
        files = _files(2)
        report = _report(self.store, 2, files, charges="charges.cha")
        original = pc.check(self.store, report, 2)
        wrong = _report(self.store, 2, files, charges="geometry.geo")
        with self.assertRaisesRegex(Error, "different charges"):
            pc.check(self.store, wrong, 2)
        nodes = {
            name if name == "case_inputs" else "m0_" + name: node
            for name, node in report["nodes"].items()
        }
        ids = {k: v["id"] for k, v in nodes.items()}
        key = self.store.add("manager_run", "test", {"nodes": ids}, parents=ids.values())["id"]
        renamed = {"id": key, "nodes": nodes}
        self.assertEqual(
            pc.check(self.store, renamed, 2, branch="m0_"), original | {"manager_run": key}
        )
        with self.assertRaises(Error):
            pc.check(self.store, renamed, 2, branch="m1_")

    def test_invalid_inputs_and_summaries(self):
        for name, key, value in [
            ("assembly.json", "degree", True),
            ("solve.json", "rtol", 0.1),
            ("solve.info", "residual", 1.0),
            ("solver-meta.json", "threads", True),
            ("solution.info", "n_nodes", 44),
            ("assembly.info", "n_dirichlet", 17),
            ("assembly.info", "nnz", 324),
            ("stats.info", "volume_total", 15),
            ("diff.info", "error_target", "reference"),
            ("diff.info", "l2_exact", 0),
            ("diff.info", "energy_error", -1),
            ("diff.info", "l2_error", math.inf),
            ("diff.info", "h1_exact", True),
            ("diff.info", "skipped_points", 1),
            ("diff.info", "measured_volume", 0),
            ("diff.info", "l2_local_max_error", 0),
        ]:
            with self.subTest(name=name, key=key):
                files = _files(2)
                files[name][key] = value
                with self.assertRaises(Error):
                    pc.check(self.store, _report(self.store, 2, files), 2)
        for data in (b'{"x":0,"x":1}', b'{"a":1e9999}', b'{"a":NaN}', b"[]", b"\xff"):
            files = _files(2) | {"diff.info": data}
            with self.subTest(data=data), self.assertRaises(Error):
                pc.check(self.store, _report(self.store, 2, files), 2)

    def test_independent_counts_and_normalization(self):
        files = _files(2)
        for key in ("stats.info", "metrics.json"):
            files[key]["n_elements"] = 11
        with self.assertRaisesRegex(Error, "n_elements"):
            pc.check(self.store, _report(self.store, 2, files), 2)
        files = _files(2)
        for norm in ("l2", "h1", "energy"):
            for kind in ("error", "exact"):
                files["diff.info"][norm + "_" + kind] *= 2
        with self.assertRaisesRegex(Error, "reference norms"):
            pc.check(self.store, _report(self.store, 2, files), 2)

    def test_consistently_replaced_model_is_unsupported(self):
        files = _files(2)
        files["case.json"]["case"]["params"]["screened"] = 1
        for changes in (
            files,
            _files(2) | {"materials.yaml": b"wrong"},
            _files(2) | {"charges.cha": b"1"},
        ):
            with self.assertRaises(Error) as caught:
                pc.check(self.store, _report(self.store, 2, changes), 2)
            self.assertEqual(caught.exception.code, "unsupported_model")

    def test_cli_fails_closed_for_missing_or_wrong_table(self):
        wrong = self.store.add("measurement_table", "test", {"projection": "unrelated"})
        for key in ("0" * 64, wrong["id"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(pc.main(["--root", str(self.store.root), key]), 1)
            self.assertTrue(err.getvalue())

    def test_missing_and_malformed_evidence(self):
        for opts in ({"exit_code": 9}, {"extra": ["--limit-ppm=4"]}):
            with self.assertRaises(Error):
                pc.check(self.store, _report(self.store, 2, _files(2), **opts), 2)
        report = _report(self.store, 1, _files(1))
        for degree in (None, 0, 3, True, 1.0, "1", 2):
            with self.assertRaises(Error):
                pc.check(self.store, report, degree)
        key = report["nodes"]["p1_diff_solution"]["outputs"]["info.json"]
        (self.store.path / "blobs" / self.store.get(key)["blob"]).unlink()
        with self.assertRaises(Error):
            pc.check(self.store, report, 1)

    def test_quadrature_moments(self):
        # The normalized integral of lambda**alpha is 6 prod(alpha_i!) / (3 + |alpha|)!.
        for degree, order, count in [(1, 5, 14), (2, 6, 24)]:
            rule = pc._rule(degree)
            self.assertEqual(len(rule), count)
            for powers in product(range(order + 1), repeat=4):
                if sum(powers) > order:
                    continue
                actual = math.fsum(w * math.prod(x**k for x, k in zip(p, powers)) for p, w in rule)
                expected = (
                    6 * math.prod(map(math.factorial, powers)) / math.factorial(3 + sum(powers))
                )
                self.assertTrue(math.isclose(actual, expected, rel_tol=1e-14))

    def test_exact_squared_ceiling_on_both_sides_of_an_integer(self):
        reference = array("d", [1])
        for errors, ceiling in [
            ([0], 0),
            ([0.25], 500_000_000),
            ([0.25, 2**-100], 500_000_001),
            ([math.nextafter(0.25, 0.0)], 500_000_000),
        ]:
            self.assertEqual(pc._exact_ceiling(array("d", errors), reference), ceiling)


@unittest.skipUnless(os.getenv("PRAXIC_POISSON_HANDOFF"), "requires a saved screened-slab table")
class SavedEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store(Path(os.environ["PRAXIC_POISSON_HANDOFF"]))
        cls.view = View(cls.store)
        (cls.table,) = cls.view.by_kind["measurement_table"]
        cls.report = dispatch.inspect_run(cls.view, cls.table["runs"][0])

    def test_all_meshes_from_pinned_table(self):
        manifest = tables.read(self.view, self.table["id"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(pc.main(["--root", str(self.store.root), self.table["id"]]), 0)
        rows = parse(output.getvalue())["checks"]
        self.assertEqual(len(rows), 5)
        for row, expected in zip(rows, manifest["metrics"], strict=True):
            self.assertEqual(row["case_id"], expected["case_id"])
            self.assertEqual(row["element_l2_rel_ceil_ppb"], expected["l2_rel_ceil_ppb"])
            self.assertLess(float(row["relative_residual"]), 1e-12)

    @contextlib.contextmanager
    def _altered(self, evidence, stage, data):
        # Substitute a changed payload after the digest check to test the model itself.
        key = evidence[4][stage]
        original = self.view.copy_blob

        def copy(blob, destination):
            if blob == key:
                return destination.write(data)
            return original(blob, destination)

        with (
            patch.object(self.view, "copy_blob", copy),
            patch.object(pc, "_read", return_value=evidence),
        ):
            yield

    def test_internally_consistent_zero_totals_and_arrays_still_disagree_with_solution(self):
        import h5py

        evidence = pc._read(self.view, self.report, 2)
        info, metrics, _, _, blobs, _ = evidence
        data = io.BytesIO(self.view.blob(blobs["diff"]))
        with h5py.File(data, "r+") as h:
            for norm in ("l2", "h1", "energy"):
                h[f"element_{norm}_squared"][:] = 0
                info["diff"][norm + "_error"] = 0
                for label in ("p50", "p95", "max"):
                    info["diff"][f"{norm}_local_{label}_error"] = 0
                metrics[norm + "_rel"] = "0.0"
        metrics["passes"] = 1
        with self._altered(evidence, "diff", data.getvalue()):
            self.assertEqual(pc.check(self.view, self.report, 2)["l2_rel_ceil_ppb"], 0)
            with self.assertRaisesRegex(Error, "element_l2_squared"):
                pc.check(self.view, self.report, 2, hdf5=True)

    def test_tampering_with_binary_evidence(self):
        import h5py

        def altered(stage, edit):
            evidence = pc._read(self.view, self.report, 2)
            data = io.BytesIO(self.view.blob(evidence[4][stage]))
            with h5py.File(data, "r+") as h:
                edit(h)
            return self._altered(evidence, stage, data.getvalue())

        def swap(h):
            ds = h["element_l2_squared"]
            ds[:2] = ds[:2][::-1]

        def link(h):
            del h["element_l2_squared"]
            h["element_l2_squared"] = h5py.ExternalLink("missing.h5", "/data")

        for name, edit, message in [
            ("diff", swap, "element_l2_squared"),
            ("diff", link, "Unsafe"),
            ("solution", lambda h: h["u"].__setitem__(0, 42), "Solution"),
            ("solver", lambda h: h.attrs.modify("converged", 0), "converged"),
            ("problem", lambda h: h["A/values"].__setitem__(0, 42), "assembled matrix"),
        ]:
            with (
                self.subTest(name=name, message=message),
                altered(name, edit),
                self.assertRaisesRegex(Error, message),
            ):
                pc.check(self.view, self.report, 2, hdf5=True)

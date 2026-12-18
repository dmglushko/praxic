"""Cross-check the tetrahedral moments against closed-form box integrals."""

import json
import math
import os
import unittest
from fractions import Fraction
from itertools import combinations, permutations, product
from pathlib import Path

from examples.science import external_bounds
from examples.science import slab_integral as integral
from praxic_evidence.store import Error, digest, parse

BOX = (4, 2, 2)


def grid():
    # The six possible coordinate orders divide a box into six tetrahedra.
    nodes = list(product(*[(0, size) for size in BOX]))
    cells = []
    for order in permutations(range(3)):
        indices = [0]
        for axis in order:
            indices.append(indices[-1] + (1 << axis))
        cells.append(indices)
    edges = sorted({pair for cell in cells for pair in combinations(sorted(cell), 2)})
    midpoints = [
        tuple((a + b) / 2 for a, b in zip(nodes[i], nodes[j], strict=True)) for i, j in edges
    ]
    return nodes, cells, nodes + midpoints


def box_product(f, g):
    return sum(
        a
        * b
        * math.prod(
            Fraction(side ** (i + j + 1), i + j + 1)
            for i, j, side in zip(left, right, BOX, strict=True)
        )
        for left, a in f.items()
        for right, b in g.items()
    )


class MomentTest(unittest.TestCase):
    def test_external_integral_witnesses_isolate_the_integer_ceilings(self):
        source = external_bounds.WITNESS.read_bytes()
        self.assertEqual(digest(source), external_bounds.SHA256)
        document = parse(source)
        ceilings = []
        for row in document["rows"]:
            a, b = row["A"]
            c, d = row["C"]
            lower = 1 + math.isqrt((a * 10**18 - 1) // d)
            upper = 1 + math.isqrt((b * 10**18 - 1) // c)
            self.assertEqual((lower, upper), (row["n"], row["n"]))
            ceilings.append(lower)
        self.assertEqual(ceilings, [165623, 149123, 83491, 64789, 40741])

    def test_exact_global_quadratics_under_all_axis_orders(self):
        field = {
            (0, 0, 0): 2,
            (1, 0, 0): Fraction(1, 4),
            (1, 1, 0): Fraction(1, 8),
            (0, 2, 0): Fraction(-3, 8),
            (0, 1, 1): Fraction(1, 2),
            (0, 0, 2): Fraction(-1, 2),
        }
        vertices, elements, nodes = grid()
        values = [
            sum(c * x**i * y**j * z**k for (i, j, k), c in field.items()) for x, y, z in nodes
        ]
        for order in (3, 9, 25):
            p = {(k, 0, 0): Fraction(2, 3) ** k / math.factorial(k) for k in range(1, order + 1, 2)}
            expected = (box_product(field, field), box_product(field, p), box_product(p, p))
            for cells in (elements, [list(reversed(t)) for t in elements]):
                self.assertEqual(integral._moments(vertices, cells, values, order), expected)

    def test_zero_field_includes_exact_unit_relative_error(self):
        vertices, elements, nodes = grid()
        result = integral.enclose(vertices, elements, [0.0] * len(nodes))
        self.assertLessEqual(result["lower_1e15"], 10**15)
        self.assertGreaterEqual(result["upper_1e15"], 10**15)
        self.assertLessEqual(result["upper_1e15"] - result["lower_1e15"], 2)
        for value in (0, 1, Fraction(1, 7), Fraction(2, 3) ** 97, Fraction(10**120, 11)):
            a, b = integral._sqrt(Fraction(value))
            self.assertLessEqual(a * a, value)
            self.assertGreaterEqual(b * b, value)

    def test_reject_invalid_geometry_or_order(self):
        vertices, elements, nodes = grid()
        u = [0.0] * len(nodes)
        for args in (
            (vertices, elements[:-1], u),
            (vertices, elements + [[0, 0, 1, 2]], u),
            (vertices, elements, u[:-1]),
            ([(-1, 0, 0), *vertices[1:]], elements, u),
        ):
            with self.assertRaises(ValueError):
                integral.enclose(*args)
        with self.assertRaises(ValueError):
            integral.enclose(vertices, elements, u, order=24)


@unittest.skipUnless(os.getenv("PRAXIC_POISSON_HANDOFF"), "requires a saved screened-slab table")
class SavedFieldsTest(unittest.TestCase):
    def test_corrected_report_selects_the_right_claims(self):
        from examples.science.correct_slab import review_links
        from praxic_evidence.graph import View
        from praxic_evidence.store import Store

        root = Path(os.environ["PRAXIC_POISSON_HANDOFF"]).parent / "revised"
        if not (root / "report.json").is_file():
            self.skipTest("requires the revised study")
        view = View(Store(root / "handoff"))
        data = json.loads((root / "report.json").read_bytes())
        review_links(view, data)
        for override in (
            {"previous_snapshot": data["snapshot"]},
            {"status": {**data["status"], "withdrawn": data["status"]["before"]}},
            {"gate": data["comparison"]},
            {"note": data["conclusion"]},
            {"conclusion": data["threshold"]},
            {"false_threshold": data["threshold"]},
            {"rows": data["rows"][::-1]},
            {"rows": [{**data["rows"][0], "upper_ceil_ppb": 0}, *data["rows"][1:]]},
        ):
            with self.subTest(field=next(iter(override))), self.assertRaises(Error):
                review_links(view, {**data, **override})

        from praxic_evidence.tables import read

        rows = read(view, data["original_table"])["metrics"]
        report = parse(external_bounds.WITNESS.read_bytes())
        manifest = external_bounds.convert(report, rows, data["rows"])
        self.assertEqual(len(manifest["metrics"]), 5)
        for change in (
            {"n": 165622},
            {"mesh": rows[1]["case_id"]},
            {"solution": rows[1]["sha256"]["solution"]},
            {"A": [1, 2]},
            {"C": [0, 1]},
            {"A": [False, True]},
            {"archived": 165620},
        ):
            altered = report | {"rows": [report["rows"][0] | change, *report["rows"][1:]]}
            with self.subTest(field=next(iter(change))), self.assertRaises(Error):
                external_bounds.convert(altered, rows, data["rows"])

    def test_discredit_blocks_each_poisson_data_source(self):
        import shutil
        import tempfile

        from praxic_evidence import bindings
        from praxic_evidence.graph import View
        from praxic_evidence.science import Science

        for node, name in (("p2_assess", "metrics.json"), ("p2_solve_native", "solver-meta.json")):
            with self.subTest(node=node), tempfile.TemporaryDirectory() as work:
                root = Path(work) / "study"
                shutil.copytree(os.environ["PRAXIC_POISSON_HANDOFF"], root)
                graph = Science(root)
                (table,) = [
                    t
                    for t in View(graph.store).by_kind["measurement_table"]
                    if t["projection"] == "poisson-p2-v1"
                ]
                exp = graph.from_table(table["id"], text="Trial", scope="test")
                self.assertEqual(graph.status(exp)["status"], "available")
                file = bindings.run_file(graph, table["runs"][0], node, name, scope="test")
                bindings.discredit(graph, file, reason="Invalid acquisition")
                self.assertEqual(graph.status(exp)["status"], "unavailable")

    def test_tighter_remainder_keeps_all_five_integer_ceilings(self):
        from praxic_evidence import tables
        from praxic_evidence.graph import View
        from praxic_evidence.store import Store

        store = Store(Path(os.environ["PRAXIC_POISSON_HANDOFF"]))
        (table,) = [
            t
            for t in View(store).by_kind["measurement_table"]
            if t["projection"] == "poisson-p2-v1"
        ]
        files = store.path / "blobs"
        ceilings = []
        for row in tables.read(store, table["id"])["metrics"]:
            mesh = files / row["sha256"]["mesh"]
            solution = files / row["sha256"]["solution"]
            a, b = [integral.measure(mesh, solution, order=n) for n in (25, 29)]
            self.assertLessEqual(
                max(a["lower_1e15"], b["lower_1e15"]), min(a["upper_1e15"], b["upper_1e15"])
            )
            for result in (a, b):
                self.assertEqual(result["lower_ceil_ppb"], result["upper_ceil_ppb"])
                self.assertEqual(result["n_nodes"], row["n_nodes"])
            self.assertEqual(a["upper_ceil_ppb"], b["upper_ceil_ppb"])
            ceilings.append(a["upper_ceil_ppb"] - row["l2_rel_ceil_ppb"])
        self.assertEqual(ceilings, [0, 12, 13, 4, 0])

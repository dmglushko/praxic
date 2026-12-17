"""Exercise the range calculation independently of HDF5 and any workflow manager."""

import math
import unittest

from examples.science.field_range import coefficients

NODES = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
CELLS = [(0, 1, 2, 3)]


class RangeTest(unittest.TestCase):
    def test_linear_interpolation_and_constants_touch_endpoints(self):
        for v in ([0] * 10, [1] * 10, [0, 1, 0, 0, 0.5, 0, 0, 0.5, 0.5, 0]):
            row = coefficients(NODES, CELLS, v)
            self.assertEqual(row["coefficients"], 10)
            self.assertEqual((row["below"], row["above"]), (0, 0))

    def test_nodal_range_alone_can_miss_a_bad_bernstein_coefficient(self):
        for value in [math.nextafter(0.5, 1.0), 0.75]:
            row = coefficients(NODES, CELLS, [0] * 4 + [value] + [0] * 5)
            self.assertEqual(row["nodal_outside"], 0)
            self.assertEqual((row["below"], row["above"]), (0, 1))
        row = coefficients(NODES, CELLS, [1] * 4 + [math.nextafter(0.5, 0.0)] + [1] * 5)
        self.assertEqual(row["nodal_outside"], 0)
        self.assertEqual(row["below"], 1)

    def test_shared_edges_count_once(self):
        points = NODES + [(0, 0, -1)]
        row = coefficients(points, CELLS + [(0, 2, 1, 4)], [1] * 14)
        self.assertEqual(row["edges"], 9)
        self.assertEqual(row["cells"], 2)

    def test_rejects_bad_geometry_layout_and_nonfinite_data(self):
        for grid, cells, values in (
            (NODES, [(1, 1, 2, 3)], [0] * 10),
            (NODES, [(0, 1, 2, 4)], [0] * 10),
            (NODES, CELLS, [0] * 9),
            (NODES, CELLS, [0] * 9 + [float("nan")]),
            (NODES[:3] + [NODES[1]], CELLS, [0] * 10),
        ):
            with self.subTest(grid=grid, cells=cells), self.assertRaises(ValueError):
                coefficients(grid, cells, values)

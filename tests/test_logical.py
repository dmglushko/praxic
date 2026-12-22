import unittest

from praxic_evidence.logical import LogicalGraph


class LogicalGraphTests(unittest.TestCase):
    def setUp(self):
        g = self.graph = LogicalGraph()
        g.root("x")
        g.root("y")
        g.apply("split", ["x"], ["a", "b"])
        g.apply("add", ["a", "y"], ["c"])
        g.apply("add", ["b", "c"], ["d"])

    def test_logical_reachability(self):
        g = self.graph
        self.assertEqual(g.dependencies("d"), {"x", "y", "a", "b", "c"})
        self.assertEqual(g.dependencies("c"), {"x", "y", "a"})
        self.assertEqual(g.affected("x"), {"a", "b", "c", "d"})
        self.assertEqual(g.affected("y"), {"c", "d"})
        self.assertEqual(g.affected("b"), {"d"})
        self.assertIs(g.producer("a"), g.producer("b"))
        self.assertIsNone(g.producer("x"))
        for query in (g.producer, g.dependencies, g.affected):
            with self.assertRaises(KeyError):
                query("missing")

    def test_question_every_use_of_one_definition(self):
        g = self.graph
        g.apply("add", ["x", "y"], ["e"])
        g.apply("negate", ["d"], ["f"])
        self.assertEqual(g.affected_by_definition("add"), {"c", "d", "e", "f"})
        with self.assertRaises(KeyError):
            g.affected_by_definition("missing")

    def test_positional_inputs_are_frozen(self):
        inputs = ["y", "x", "y"]
        app = self.graph.apply("combine", inputs, ["z"])
        inputs.clear()
        self.assertEqual(app.inputs, ("y", "x", "y"))
        self.assertEqual(self.graph.dependencies("z"), {"x", "y"})

    def test_invalid_additions_leave_no_partial_edges(self):
        g = self.graph
        with self.assertRaises(ValueError):
            g.root("a")
        for outputs in ([], ["z", "z"], ["z", "x"], ["z", "d"], [""]):
            with self.assertRaises(ValueError):
                g.apply("bad", ["d"], outputs)
        with self.assertRaises(KeyError):
            g.apply("cycle", ["d", "z"], ["z"])
        with self.assertRaises(TypeError):
            g.apply("bad", "xy", ["z"])
        self.assertFalse(g.affected("d"))
        g.root("z")

    def test_deep_chain(self):
        g = self.graph
        g.root("0")
        for i in range(2000):
            g.apply("next", [str(i)], [str(i + 1)])
        self.assertEqual(len(g.dependencies("2000")), 2000)
        self.assertEqual(len(g.affected("0")), 2000)

    def test_different_work_for_the_same_target(self):
        # A tiny evaluator for this fixture. Values belong to a single evaluation.
        g = self.graph
        rules = {"split": lambda x: (x, -x), "add": lambda x, y: (x + y,)}

        def evaluate(values):
            calls = []

            def get(name):
                if name not in values:
                    app = g.producer(name)
                    if app is None:
                        raise LookupError(name)
                    args = [get(i) for i in app.inputs]
                    results = rules[app.definition](*args)
                    calls.append(app.outputs)
                    values.update(zip(app.outputs, results, strict=True))
                return values[name]

            return get("d"), calls

        self.assertEqual(evaluate({"x": 2, "y": 5}), (5, [("a", "b"), ("c",), ("d",)]))
        self.assertEqual(evaluate({"b": -2, "c": 7}), (5, [("d",)]))
        self.assertEqual(evaluate({"d": 5}), (5, []))
        with self.assertRaisesRegex(LookupError, "x"):
            evaluate({"c": 7})
        self.assertIn("x", g.dependencies("d"))
        self.assertIn("d", g.affected("x"))

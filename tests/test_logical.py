import contextlib
import hashlib
import io
import itertools
import os
import random
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from praxic_evidence.logical import (
    EdgeKind,
    GraphError,
    Input,
    LogicalGraph,
    Output,
    StillUsed,
    UnknownName,
)

ROOT = Path(__file__).resolve().parent.parent


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def dump(graph):
    return list(graph._db.iterdump())


class GraphCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "graph.db"
        self.graph = self.open(create=True)

    def tearDown(self):
        # Whatever a test did, the stored graph must still satisfy every rule.
        with LogicalGraph(self.path, readonly=True) as graph:
            self.assertEqual(graph.check(), ())

    def open(self, **options):
        graph = LogicalGraph(self.path, **options)
        self.addCleanup(graph.close)
        return graph

    def roots(self, *names):
        for name in names:
            self.graph.add(name)

    @contextlib.contextmanager
    def rejected(self, error=GraphError, message=""):
        before = dump(self.graph)
        with self.assertRaisesRegex(error, message) as caught:
            yield caught
        self.assertEqual(dump(self.graph), before)


class StudyTests(GraphCase):
    """compile -> solver -> solve -> solution -> measure -> error, plus verify."""

    def setUp(self):
        super().setUp()
        g = self.graph
        self.roots("compiler", "source", "libm", "mesh", "metric", "checker", "proof")
        g.execute("compile", ["compiler", "source"], ["solver", "log"])
        g.execute("solve", ["solver", "mesh", Input("libm", "library", "rounding")], ["solution"])
        g.execute("measure", ["metric", "solution"], ["error"])
        g.execute("verify", ["checker", "solver", "proof"], ["verdict"])

    def test_code_is_data_and_reaches_both_branches(self):
        g = self.graph
        self.assertEqual(g.datum("solver").producer, "compile")
        self.assertIsNone(g.datum("compiler").producer)
        self.assertEqual(set(g.affected("solver")), {"solution", "error", "verdict"})
        self.assertEqual(g.affected("proof"), ("verdict",))
        self.assertNotIn("proof", g.upstream("error"))
        self.assertEqual(
            g.upstream("error"),
            ("compiler", "source", "libm", "mesh", "metric", "solver", "solution"),
        )

    def test_start_from_an_operation(self):
        g = self.graph
        self.assertEqual(g.upstream("compile"), ("compiler", "source"))
        self.assertEqual(g.affected("measure"), ("error",))
        self.assertEqual(g.downstream("compile")[:2], ("solver", "log"))
        self.assertEqual(set(g.reconsider("measure")), {"error"})

    def test_program_is_input_zero(self):
        g = self.graph
        self.assertEqual(g.operation("compile").program, Input("compiler"))
        self.assertEqual(g.operation("solve").program, g.operation("solve").inputs[0])
        # Position decides, not the role, and the program may even be ignored.
        first = Input("mesh", "data", "assumed fixed")
        run = g.execute("odd", [first, Input("solver", "program")], ["odd output"])
        self.assertEqual(run.program, first)
        self.assertEqual(g.affected("mesh"), ("solution", "error"))
        # Rewiring replaces the whole list, so the first entry is the program.
        self.assertEqual(g.rewire("odd", ["solver"]), ("odd output",))
        self.assertEqual(g.operation("odd").inputs, (Input("solver"),))
        self.assertEqual(g.operation("odd").program, Input("solver"))

    def test_flags_must_be_real_booleans(self):
        g = self.graph
        for flag in ("false", "", 0, 1, None):
            with self.subTest(flag=flag):
                with self.rejected(TypeError, "cascade"):
                    g.remove("source", cascade=flag)
                with self.rejected(TypeError, "adopt"):
                    g.execute("build", ["source"], ["mesh"], adopt=flag)
                for query in (
                    lambda: g.upstream("error", propagating=flag),  # noqa: B023
                    lambda: g.path("mesh", "error", propagating=flag),  # noqa: B023
                    lambda: g.paths("mesh", "error", limit=1, propagating=flag),  # noqa: B023
                ):
                    with self.assertRaisesRegex(TypeError, "propagating"):
                        query()
                missing = self.path.parent / "new.db"
                for option in ("create", "readonly"):
                    with self.assertRaisesRegex(TypeError, option):
                        LogicalGraph(missing, **{"create": True, option: flag})
                    with self.assertRaisesRegex(TypeError, option):
                        LogicalGraph(self.path, **{option: flag})
                self.assertFalse(missing.exists())

    def test_positions_and_limits_must_be_integers(self):
        g = self.graph
        for number in (False, True, "0", 0.0, None):
            with self.subTest(number=number):
                with self.rejected(TypeError, "position"):
                    g.ignore_changes("solve", number, "reason")
                with self.rejected(TypeError, "position"):
                    g.follow_changes("solve", number)
                with self.assertRaisesRegex(TypeError, "limit"):
                    g.paths("mesh", "error", limit=number)
        for limit in (0, -1):
            with self.assertRaisesRegex(ValueError, "positive"):
                g.paths("mesh", "error", limit=limit)

    def test_rejected_flag_rolls_back_an_enclosing_transaction(self):
        g = self.graph
        with self.rejected(TypeError, "cascade"), g.transaction():
            g.add("extra")
            g.remove("source", cascade="false")

    def test_ignored_input_is_visible_but_does_not_propagate(self):
        g = self.graph
        self.assertIn("libm", g.upstream("error"))
        self.assertNotIn("libm", g.upstream("error", propagating=True))
        self.assertEqual(g.downstream("libm"), ("solution", "error"))
        self.assertEqual(g.affected("libm"), ())
        (edge,) = g.outgoing("libm")
        self.assertEqual((edge.kind, edge.assumption), (EdgeKind.IGNORES, "rounding"))
        impact = g.impact("libm")
        self.assertEqual(impact.affected, ())
        self.assertEqual(impact.spared, ("solution", "error"))
        self.assertEqual(impact.assumptions, (edge,))
        self.assertIsNone(g.path("libm", "error", propagating=True))
        self.assertEqual(len(g.path("libm", "error")), 4)

        g.update("libm", version="1")
        self.assertEqual(g.update("libm", version="2"), ())
        self.assertEqual(g.reconsider("libm"), ("libm",))
        self.assertEqual(g.pending(), ("libm",))
        # New uses of the questioned library decide for themselves.
        g.execute("a", ["metric", Input("libm", assumption="unused")], ["fine"])
        g.execute("b", ["metric", "libm"], ["doubtful"])
        self.assertEqual(set(g.pending()), {"libm", "doubtful"})

    def test_mixed_paths_propagate_through_any_open_route(self):
        g = self.graph
        g.execute("wrap", ["libm"], ["wrapper"])
        g.execute("plot", ["solution", "wrapper"], ["figure"])
        g.execute("twice", ["metric", Input("libm", assumption="a"), "libm"], ["both"])
        self.assertEqual(set(g.affected("libm")), {"wrapper", "figure", "both"})
        impact = g.impact("libm")
        self.assertEqual(impact.spared, ("solution", "error"))
        self.assertEqual([edge.target for edge in impact.assumptions], ["solve"])

    def test_toggle_one_use(self):
        g = self.graph
        self.assertEqual(g.follow_changes("solve", 2), ("solution", "error"))
        self.assertEqual(g.pending(), ("solution", "error"))
        self.assertEqual(g.affected("libm"), ("solution", "error"))
        g.ignore_changes("solve", 2, "bounded separately")
        self.assertEqual(g.pending(), ("solution", "error"))  # Assuming never settles.
        self.assertEqual(
            g.operation("solve").inputs[2], Input("libm", "library", "bounded separately")
        )
        for position in (-1, 3):
            with self.rejected(message="no input at position"):
                g.follow_changes("solve", position)
        for reason in ("", "  "):
            with self.rejected(message="assumption"):
                g.ignore_changes("solve", 0, reason)

    def test_update_propagates_only_known_changes(self):
        g = self.graph
        self.assertEqual(g.update("mesh", content=digest("m1"), version="1"), ())
        self.assertEqual(g.update("mesh", content=digest("m1")), ())
        self.assertEqual(g.pending(), ())
        self.assertEqual(g.update("mesh", content=digest("m2")), ("solution", "error"))
        self.assertEqual(g.datum("mesh").version, "1")
        self.assertFalse(g.datum("mesh").pending)
        self.assertEqual(g.update("mesh", version="2"), ("solution", "error"))
        self.assertEqual(g.update("mesh", content=None), ("solution", "error"))
        self.assertIsNone(g.datum("mesh").content)
        g.describe("mesh", "text")
        g.describe("solve", "more text")
        self.assertEqual(g.datum("mesh").description, "text")
        self.assertEqual(g.operation("solve").description, "more text")

    def test_settle_in_dependency_order(self):
        g = self.graph
        self.assertEqual(set(g.reconsider("solver")), {"solver", "solution", "error", "verdict"})
        with self.rejected(message="settle first: solution") as caught:
            g.settle("error")
        self.assertEqual(caught.exception.names, ("solution",))
        for name in g.pending():
            g.settle(name, content=digest(name))
        self.assertEqual(g.pending(), ())
        self.assertEqual(g.settle("solution", content=digest("solution")), ())
        self.assertEqual(g.settle("solution", content=digest("other")), ("error",))
        self.assertEqual(g.pending(), ("error",))
        # An ignored input in doubt does not block settling.
        g.reconsider("libm", "solution")
        g.settle("solution")
        self.assertFalse(g.datum("solution").pending)

    def test_rewire(self):
        g = self.graph
        g.add("fine mesh")
        self.assertEqual(
            g.rewire("solve", ["solver", "fine mesh", Input("libm", "library", "rounding")]),
            ("solution", "error"),
        )
        self.assertEqual(g.affected("mesh"), ())
        for name in g.pending():
            g.settle(name)
        # Only text changes: nothing to reconsider.
        same = ["solver", "fine mesh", Input("libm", "library", "checked")]
        self.assertEqual(g.rewire("solve", same), ())
        self.assertEqual(g.rewire("solve", same[::-1]), ("solution", "error"))
        with self.rejected(message="its own output"):
            g.rewire("compile", ["compiler", "error"])
        with self.rejected(message="its own output"):
            g.rewire("compile", ["compiler", Input("error", assumption="still a cycle")])
        with self.rejected(UnknownName):
            g.rewire("compile", ["compiler", "missing"])
        with self.rejected(message="at least"):
            g.rewire("compile", [])

    def test_removal_is_explicit(self):
        g = self.graph
        with self.rejected(StillUsed) as caught:
            g.remove("solution")
        self.assertEqual(caught.exception.names, ("solve", "measure", "error"))
        with self.rejected(StillUsed, "solve"):  # An ignored use still counts.
            g.remove("libm")
        with self.rejected(StillUsed) as caught:
            g.remove("verify")
        self.assertEqual(caught.exception.names, ("verdict",))
        self.assertEqual(set(g.remove("verify", "verdict")), {"verify", "verdict"})
        self.assertIn("proof", g)
        g.remove("proof")
        self.assertEqual(
            set(g.removal("log")),
            {"compile", "solver", "log", "solve", "solution", "measure", "error"},
        )
        g.remove("log", cascade=True)
        self.assertEqual(g.data(), ("compiler", "source", "libm", "mesh", "metric", "checker"))
        self.assertEqual(g.operations(), ())
        self.assertEqual(g.edges(), ())
        with self.rejected(UnknownName):
            g.remove("mesh", "missing", cascade=True)
        g.add("solution")  # A removed name is free again.

    def test_detach_and_adopt(self):
        g = self.graph
        with self.rejected(message="already produced by compile"):
            g.execute("build", ["source"], ["solver"], adopt=True)
        self.assertEqual(
            set(g.detach("compile")), {"solver", "log", "solution", "error", "verdict"}
        )
        self.assertIsNone(g.datum("solver").producer)
        for name in g.pending():
            g.settle(name)
        with self.rejected(message="already defined"):
            g.execute("build", ["source"], ["solver"])
        with self.rejected(message="its own output"):
            g.execute("build", ["error"], ["solver"], adopt=True)
        with self.rejected(message="its own output"):
            g.execute("build", ["solver"], ["solver"], adopt=True)
        g.execute("build", ["source"], ["solver", "map"], adopt=True)
        self.assertEqual(g.datum("solver").producer, "build")
        self.assertEqual(set(g.pending()), {"solver", "solution", "error", "verdict"})

    def test_reopen(self):
        g = self.graph
        g.update("mesh", version="1", content=digest("m"))
        g.reconsider("solution")
        before = dump(g), g.edges(), g.pending(), g.operation("solve"), g.datum("mesh")
        g.close()
        g = self.open(readonly=True)
        after = dump(g), g.edges(), g.pending(), g.operation("solve"), g.datum("mesh")
        self.assertEqual(after, before)
        self.assertEqual(self.open(create=True).data(), g.data())  # create keeps old data.
        with self.assertRaisesRegex(GraphError, "read-only"):
            g.add("x")

    def test_check_finds_damage(self):
        damage = {
            "UPDATE datum SET pending = 1 WHERE id = 1": "not pending although",
            "UPDATE input SET position = 7 WHERE position = 2": "gap in input",
            "UPDATE output SET position = 7 WHERE position = 1": "gap in output",
            "DELETE FROM input": "without inputs",
            "DELETE FROM output": "without outputs",
            "INSERT INTO operation VALUES(1)": "exactly one",
            "UPDATE input SET datum = (SELECT id FROM node WHERE name = 'error') "
            "WHERE operation = (SELECT id FROM node WHERE name = 'compile')": "cycle",
            "UPDATE input SET datum = 999 WHERE position = 0": "broken reference",
        }
        for statement, message in damage.items():
            with self.subTest(message):
                copy = self.path.parent / "damaged.db"
                copy.write_bytes(self.path.read_bytes())
                with contextlib.closing(sqlite3.connect(copy, isolation_level=None)) as other:
                    self.assertGreater(other.execute(statement).rowcount, 0)
                with LogicalGraph(copy) as graph:
                    self.assertIn(message, "\n".join(graph.check()))


class StructureTests(GraphCase):
    def test_identity_is_not_content(self):
        g = self.graph
        same = digest("same bytes")
        g.add("a", content=same)
        g.add("b", content=same)
        g.execute("f", ["a"], ["c"])
        self.assertEqual(g.data(content=same), ("a", "b"))
        self.assertEqual(g.affected("b"), ())
        self.assertEqual(g.update("b", content=digest("new")), ())
        self.assertEqual(g.data(content=same), ("a",))

    def test_order_repeats_roles_and_outputs(self):
        g = self.graph
        self.roots("x", "f")
        g.add("z")
        g.execute("mk", ["f"], ["y"])
        inputs = [Input("f", "program"), "y", "x", Input("y", "again", "why"), "y"]
        operation = g.execute("op", inputs, [Output("late", "stdout"), Output("early")])
        inputs.clear()
        self.assertEqual([use.data for use in operation.inputs], ["f", "y", "x", "y", "y"])
        self.assertEqual([use.data for use in operation.outputs], ["late", "early"])
        self.assertEqual(g.operation("op"), operation)
        self.assertEqual([edge.source for edge in g.incoming("op")], ["f", "y", "x", "y", "y"])
        self.assertEqual([edge.position for edge in g.outgoing("y")], [1, 3, 4])
        self.assertEqual([edge.target for edge in g.outgoing("op")], ["late", "early"])
        (edge,) = g.incoming("late")
        self.assertEqual((edge.source, edge.kind, edge.role), ("op", EdgeKind.PRODUCES, "stdout"))
        self.assertEqual(g.incoming("x"), ())
        self.assertEqual(len(g.edges()), 9)
        self.assertEqual(len(g.paths("y", "early", limit=10)), 3)
        self.assertEqual(len(g.paths("y", "early", limit=10, propagating=True)), 2)

    def test_adopted_outputs_keep_their_declared_order(self):
        g = self.graph
        self.roots("f", "second", "first")
        g.execute("op", ["f"], ["first", "new", "second"], adopt=True)
        self.assertEqual([edge.target for edge in g.outgoing("op")], ["first", "new", "second"])

    def test_diamond_paths(self):
        g = self.graph
        self.roots("f", "d0")
        for i in range(30):
            g.execute(f"left{i}", ["f", f"d{i}"], [f"l{i}"])
            g.execute(f"right{i}", ["f", f"d{i}"], [f"r{i}"])
            g.execute(f"join{i}", ["f", f"l{i}", f"r{i}"], [f"d{i + 1}"])
        self.assertEqual(len(g.affected("d0")), 90)  # 2**30 routes, 90 data.
        self.assertEqual(len(g.path("d0", "d30")), 120)
        some = g.paths("d0", "d30", limit=5)
        self.assertEqual(len(set(some)), 5)
        for route in some:
            for left, right in itertools.pairwise(route):
                self.assertEqual(left.target, right.source)
        self.assertEqual(len(g.paths("d0", "d2", limit=5)), 4)
        self.assertEqual(g.path("d0", "d0"), ())
        self.assertEqual(g.paths("d0", "d0", limit=1), ((),))
        self.assertIsNone(g.path("d1", "d0"))
        self.assertEqual(g.paths("d1", "d0", limit=1), ())
        with self.assertRaises(ValueError):
            g.paths("d0", "d1", limit=0)

    def test_deep_chain(self):
        g, depth = self.graph, 5000
        self.roots("f", "0")
        with g.transaction():
            for i in range(depth):
                g.execute(f"op{i}", ["f", str(i)], [str(i + 1)])
        names = tuple(str(i) for i in range(1, depth + 1))
        self.assertEqual(g.affected("0"), names)
        self.assertEqual(len(g.upstream(str(depth))), depth + 1)
        self.assertEqual(len(g.path("0", str(depth))), 2 * depth)
        self.assertEqual(len(g.paths("0", str(depth), limit=2)[0]), 2 * depth)
        self.assertEqual(g.reconsider("0"), ("0", *names))
        self.assertEqual(g.pending(), ("0", *names))
        self.assertEqual(g.check(), ())
        self.assertEqual(len(g.remove("0", cascade=True)), 2 * depth + 1)

    def test_routes_refuse_a_damaged_cyclic_file(self):
        g = self.graph
        self.roots("p", "q")
        for name, source, target in (("one", "p", "a"), ("two", "a", "b"), ("three", "b", "c")):
            g.execute(name, [source], [target])
        g.execute("four", ["q"], ["d"])
        damaged = self.path.parent / "cyclic.db"
        damaged.write_bytes(self.path.read_bytes())
        with contextlib.closing(sqlite3.connect(damaged, isolation_level=None)) as db:
            changed = db.execute(
                """UPDATE input SET datum = (SELECT id FROM node WHERE name = 'b')
                WHERE operation = (SELECT id FROM node WHERE name = 'one')"""
            )
            self.assertEqual(changed.rowcount, 1)
        # A separate process, so that a regression fails instead of hanging.
        code = """
import sys
from praxic_evidence.logical import GraphError, LogicalGraph
with LogicalGraph(sys.argv[1], readonly=True) as g:
    for query in (
        lambda: g.paths("a", "c", limit=1),
        lambda: g.paths("a", "c", limit=1, propagating=True),
        lambda: g.path("a", "c"),
        lambda: g.downstream("a"),
        lambda: g.upstream("c"),
    ):
        try:
            print("no error", query())
        except GraphError as error:
            assert "cycle" in str(error)
    assert len(g.paths("q", "d", limit=1)) == 1  # Unrelated routes still work.
    assert "cycle" in g.check()[0]
"""
        done = subprocess.run(
            [sys.executable, "-c", code, damaged],
            check=True,
            cwd=ROOT,
            stdout=subprocess.PIPE,
            text=True,
            timeout=30,
        )
        self.assertEqual(done.stdout, "")

    def test_invalid_declarations_change_nothing(self):
        g = self.graph
        self.roots("x", "f")
        g.execute("op", ["f", "x"], ["y"])
        bad = [
            ("e", [], ["z"], GraphError),
            ("e", ["f"], [], GraphError),
            ("e", ["f"], ["z", "z"], GraphError),
            ("e", ["f"], ["z", "y"], GraphError),
            ("e", ["f"], ["z", "x"], GraphError),
            ("e", ["f"], ["z", "e"], GraphError),
            ("e", ["f", "z"], ["z"], UnknownName),
            ("e", ["f", "op"], ["z"], UnknownName),
            ("op", ["f"], ["z"], GraphError),
            ("x", ["f"], ["z"], GraphError),
            ("e", "fx", ["z"], TypeError),
            ("e", ["f"], "z", TypeError),
            ("e", ["f", 3], ["z"], TypeError),
        ]
        for name, inputs, outputs, error in bad:
            with self.subTest(name=name, inputs=inputs, outputs=outputs), self.rejected(error):
                g.execute(name, inputs, outputs)
        for name in ("", " x", "a\nb", "\0", "\ud800"):
            with self.subTest(name=name), self.rejected():
                g.add(name)
        for content in ("abc", "A" * 64, digest("x") + "\n"):
            with self.subTest(content=content), self.rejected():
                g.update("x", content=content)
        with self.rejected(message="version"):
            g.update("x", version="")
        for query in (g.datum, g.operation, g.upstream, g.affected, g.incoming, g.removal):
            with self.assertRaises(UnknownName) as caught:
                query("missing")
            self.assertEqual(caught.exception.names, ("missing",))
        with self.assertRaisesRegex(UnknownName, "not a datum"):
            g.datum("op")
        with self.assertRaisesRegex(UnknownName, "not an operation"):
            g.operation("x")

    def test_matches_a_simple_model(self):
        """Random edits agree with set-based propagation written separately."""
        for seed in range(12):
            with self.subTest(seed=seed), LogicalGraph() as g:
                self.run_model(g, random.Random(seed))

    def run_model(self, g, rng):
        operations, data, pending = {}, set(), set()  # name -> (inputs, outputs)

        def reach(starts, propagating):
            found, size = set(), -1
            while size != len(found):
                size = len(found)
                for inputs, outputs in operations.values():
                    if any(
                        name in found | starts and (open_ or not propagating)
                        for name, open_ in inputs
                    ):
                        found |= set(outputs)
            return found

        def pick():
            count = rng.randint(1, 3)
            uses = [(rng.choice(sorted(data)), rng.random() < 0.6) for _ in range(count)]
            return uses, [Input(name, "", None if open_ else "why") for name, open_ in uses]

        for step in range(150):
            actions = ["add", "rewire", "doubt", "settle", "remove", *["execute"] * 3]
            action = rng.choice(actions)
            if action == "add" or not data:
                g.add(f"d{step}")
                data.add(f"d{step}")
            elif action == "execute":
                uses, inputs = pick()
                outputs = [f"o{step}.{i}" for i in range(rng.randint(1, 2))]
                g.execute(f"op{step}", inputs, outputs)
                operations[f"op{step}"] = uses, outputs
                data.update(outputs)
                if any(open_ and name in pending for name, open_ in uses):
                    pending.update(outputs)
            elif action == "rewire" and operations:
                name = rng.choice(sorted(operations))
                (old, outputs), (uses, inputs) = operations[name], pick()
                downstream = reach(set(outputs), False) | set(outputs)
                if any(datum in downstream for datum, _ in uses):
                    with self.assertRaises(GraphError):
                        g.rewire(name, inputs)
                    continue
                g.rewire(name, inputs)
                operations[name] = uses, outputs
                same = [use[0] for use in old] == [use[0] for use in uses]
                if not same or any(b and not a for (_, a), (_, b) in zip(old, uses)):
                    pending |= set(outputs) | reach(set(outputs), True)
            elif action == "doubt":
                name = rng.choice(sorted(data))
                g.reconsider(name)
                pending |= {name} | reach({name}, True)
            elif action == "settle" and pending:
                name = g.pending()[0]
                g.settle(name)
                pending.remove(name)
            elif action == "remove" and rng.random() < 0.3:
                name = rng.choice(sorted(data))
                doomed, size = {name}, 0
                while size != len(doomed):
                    size = len(doomed)
                    for op, (uses, outputs) in operations.items():
                        members = {op, *outputs}
                        if doomed & (members | {use[0] for use in uses}):
                            doomed |= members
                self.assertEqual(set(g.remove(name, cascade=True)), doomed)
                operations = {k: v for k, v in operations.items() if k not in doomed}
                data -= doomed
                pending -= doomed
            self.assertEqual(set(g.pending()), pending)
        self.assertEqual(g.check(), ())
        self.assertEqual(set(g.data()), data)
        for name in data:
            down, hit = reach({name}, False), reach({name}, True)
            self.assertEqual(set(g.downstream(name)), down)
            self.assertEqual(set(g.affected(name)), hit)
            self.assertEqual(set(g.impact(name).spared), down - hit)
            self.assertEqual(
                set(g.upstream(name)), {other for other in data if name in reach({other}, False)}
            )


class StorageTests(GraphCase):
    def test_transactions_group_and_nest(self):
        g = self.graph
        with self.assertRaises(ZeroDivisionError), g.transaction():
            g.add("lost")
            raise ZeroDivisionError
        self.assertEqual(g.data(), ())
        with g.transaction():
            g.add("kept")
            with self.assertRaises(GraphError):
                g.execute("op", ["kept"], ["new", "kept"])
            with self.assertRaises(ZeroDivisionError), g.transaction():
                g.add("undone")
                raise ZeroDivisionError
            self.assertEqual(self.open().data(), ())  # Others see only commits.
        self.assertEqual(self.open().data(), ("kept",))
        self.assertEqual(g.operations(), ())

    def test_abandoned_transaction_never_half_commits(self):
        g = self.graph
        with self.assertRaisesRegex(GraphError, "rolled back"), g.transaction():
            g.add("a")
            g._db.execute("ROLLBACK")  # As SQLite does after some disk errors.
            with self.assertRaisesRegex(GraphError, "rolled back"):
                g.add("b")
        self.assertEqual(g.data(), ())
        g.add("c")
        self.assertEqual(self.open().data(), ("c",))

    def test_killed_writer_leaves_the_last_commit(self):
        self.graph.add("before")
        code = """
import os, sys
from praxic_evidence.logical import LogicalGraph
g = LogicalGraph(sys.argv[1])
with g.transaction():
    g._db.execute("PRAGMA cache_size=1")  # Spill uncommitted pages to the file.
    g._db.execute("PRAGMA cache_spill=1")
    for i in range(3000):
        g.add(f"{i} " + "x" * 100)
    print(os.path.getsize(sys.argv[1] + "-journal"), flush=True)
    os._exit(9)
"""
        done = subprocess.run(
            [sys.executable, "-c", code, self.path],
            check=False,
            cwd=ROOT,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(done.returncode, 9)
        self.assertGreater(int(done.stdout), 0)
        with self.open() as g:
            self.assertEqual(g.data(), ("before",))
            self.assertEqual(g.check(), ())

    def test_blocked_writer_fails_cleanly(self):
        other = self.open(timeout=0)
        with self.graph.transaction():
            self.graph.add("a")
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                other.add("b")
        other.add("b")
        self.assertEqual(self.graph.data(), ("a", "b"))

    def test_busy_commit_rolls_back(self):
        other, g = self.open(), self.open(timeout=0)
        with other._reading():
            self.assertEqual(other.data(), ())
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                g.add("a")
            self.assertEqual(other.data(), ())
        g.add("b")
        self.assertEqual(other.data(), ("b",))

    def test_open_refuses_other_files(self):
        directory = self.path.parent
        with self.assertRaisesRegex(GraphError, "create=True"):
            LogicalGraph(directory / "missing.db")
        self.assertFalse((directory / "missing.db").exists())
        (directory / "text").write_text("not a database, " * 100)
        with contextlib.closing(sqlite3.connect(directory / "records.db")) as db:
            db.executescript("CREATE TABLE record(id); PRAGMA user_version=1;")
        with contextlib.closing(sqlite3.connect(directory / "future.db")) as db:
            db.executescript(f"PRAGMA application_id={0x50784C47}; PRAGMA user_version=2;")
        for name, message in (
            ("text", "not a Praxic"),
            ("records.db", "not a Praxic"),
            ("future.db", "unsupported"),
        ):
            before = (directory / name).read_bytes()
            for create in (False, True):
                with self.subTest(name=name), self.assertRaisesRegex(GraphError, message):
                    LogicalGraph(directory / name, create=create)
            self.assertEqual((directory / name).read_bytes(), before)
        with self.assertRaises(ValueError):
            LogicalGraph(self.path, create=True, readonly=True)

    def test_awkward_path(self):
        path = self.path.parent / "odd name?mode=ro#%41.db"
        with LogicalGraph(path, create=True) as g:
            g.add("x")
        self.assertTrue(path.is_file())
        with LogicalGraph(path) as g:
            self.assertEqual(g.data(), ("x",))


class ExampleTests(unittest.TestCase):
    def test_heat_example(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "heat.db")
            out = io.StringIO()
            with mock.patch.object(sys, "argv", ["heat", path]), contextlib.redirect_stdout(out):
                runpy.run_path(str(ROOT / "examples/logical_graph/heat.py"), run_name="__main__")
            text = out.getvalue()
            self.assertIn("Pending after the libm upgrade: nothing", text)
            self.assertIn("Pending without one assumption: fine solution, error", text)
            self.assertIn("Integrity problems: nothing", text)
            with LogicalGraph(path, readonly=True) as g:
                self.assertEqual(g.datum("libm").version, "2.42")


if __name__ == "__main__":
    unittest.main()

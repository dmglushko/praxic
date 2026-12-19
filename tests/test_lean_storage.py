"""Lean publication boundaries and declaration lookup without a compiler."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import lean_graph, lean_project
from praxic_evidence.graph import View
from praxic_evidence.science import Science
from praxic_evidence.store import Error, Store


class LeanStorage(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.init()

    def test_interrupted_import_does_not_publish_a_partial_project(self):
        source = self.root / "Test.lean"
        source.write_text("theorem test : True := by trivial\n")
        report = {
            "test": {
                "file": source.name,
                "category": "theorem",
                "type": "True",
                "type_uses": [],
                "body_uses": [],
                "axioms": [],
                "conditions": [],
            }
        }
        graph = Science(self.store)

        def interrupt(*args):
            # A second reader cannot see the proof while its justification is pending.
            self.assertEqual(Store(self.root).ids(), [])
            raise InterruptedError

        with patch.object(lean_project, "inspect", return_value=report):
            with (
                patch.object(lean_graph, "justify", interrupt),
                self.assertRaises(InterruptedError),
            ):
                graph.import_lean(source, toolchain="/unused")
            self.assertEqual(self.store.ids(), [])
            imported = graph.import_lean(source, toolchain="/unused")
        proof = imported["proofs"]["test"]
        self.assertIn(proof, View(self.store).walk(imported["statements"]["test"])["records"])

    def test_malformed_project_links_are_not_published(self):
        for binding in ({"role": "previous"}, {"role": "previous", "object": "invalid"}):
            fields = {"bindings": {"x": binding}, "targets": {}}
            with self.subTest(binding=binding), self.assertRaises(Error) as caught:
                self.store.add("lean_project", "s", fields)
            self.assertEqual(caught.exception.code, "corrupt")
        self.assertEqual(self.store.ids(), [])

    def test_late_binding_reaches_only_the_project_that_uses_it(self):
        # Record the calculation's project before transferring a bound premise.
        def assumption(store):
            return Science(store).assume("External premise", "True", scope="test")

        premise = assumption(self.root / "source")

        def declare(bindings):
            project = self.store.add("lean_project", "s", {"bindings": bindings, "targets": {}})
            return self.store.add(
                "lean_declaration",
                "s",
                {
                    "project": project["id"],
                    "name": "x",
                    "info": {"type_uses": [], "body_uses": []},
                },
                parents=[project["id"]],
            )["id"]

        first = declare({"x": {"role": "previous", "object": premise}})
        second = declare({})
        # The second project has a conflicting name. Only a lookup in that
        # project should see the conflict, even though both use the same name.
        other = self.store.get(second)["project"]
        self.store.add(
            "lean_declaration",
            "s",
            {"project": other, "name": "x", "info": {"type_uses": ["y"], "body_uses": []}},
            parents=[other],
        )
        self.assertIn(premise, View(self.store).walk(first)["missing"])
        self.assertEqual(assumption(self.store), premise)
        view = View(self.store)
        self.assertIn(premise, view.walk(first)["records"])
        impacted = view.walk(premise, forward=True)["records"]
        self.assertIn(first, impacted)
        self.assertNotIn(second, impacted)
        with self.assertRaisesRegex(Error, "Conflicting Lean declaration"):
            view.walk(second)

import json
import subprocess
import sys
import tempfile
import unittest
from decimal import localcontext
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import capture
from praxic_evidence import science_lean as lean
from praxic_evidence.poisson import ceil_ppb, poisson_trial
from praxic_evidence.science import Science, fact, quantity, readout
from praxic_evidence.store import Error, canonical, digest

DEMO = Path(__file__).resolve().parents[1] / "examples" / "science" / "manifest.json"


class ScienceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.graph = Science(self.root, study="unit")
        self.path = self.root / "manifest.json"
        self.doc = {
            "provenance": {"engine": "test", "command": ["solver", "x"]},
            "metrics": [{"case_id": "left", "q": -5}, {"case_id": "right", "q": -5}],
        }
        self.scope = {"units": "u", "run": 1}

    def import_doc(self, doc):
        self.path.write_text(json.dumps(doc))
        return self.graph.experiment(self.path, text="Two cases", scope=self.scope)

    def test_artifact_snapshot_exact_results_and_trace(self):
        g = self.graph
        exp = self.import_doc(self.doc)
        raw_digest = digest(self.path.read_bytes())
        self.path.write_text("changed")
        self.assertEqual(g.manifest(exp), self.doc)
        r = g.result(exp, "left", "q")
        self.assertEqual(g[r]["manifest"], raw_digest)
        self.assertEqual(g[r]["value"], -5)
        self.assertEqual(g[r]["index"], 0)
        self.assertEqual(r, g.result(exp, "left", "q"))
        other = g.result(exp, "right", "q")
        self.assertNotEqual(r, other)
        self.assertNotEqual(readout(r), readout(other))
        self.assertNotEqual(readout(r), quantity(r))
        self.assertEqual(g.status(exp)["role"], "Experiment")
        self.assertEqual(g.status(r)["role"], "Result")
        note = g.note("Review this observation", about=[r])
        self.assertEqual(g.status(r)["notes"][0]["id"], note)
        self.assertEqual(g.status(note)["role"], "Note")
        self.assertFalse(g.status(note)["usable"])
        self.assertIn(g[exp]["artifact"], g.trace(r)["records"])
        self.assertIn(r, g.impact(exp)["records"])
        with self.assertRaisesRegex(Error, "Missing case"):
            g.result(exp, "absent", "q")
        with self.assertRaisesRegex(Error, "different replacement|case_id"):
            g.retract(r, reason="different row", replacement=other)
        (g.store.path / "blobs" / raw_digest).unlink()
        self.assertEqual(g.status(exp)["status"], "unavailable")
        self.assertEqual(g.status(r)["status"], "unavailable")

    def test_only_reads_blobs_on_relevant_paths(self):
        g = self.graph
        unrelated = self.import_doc(self.doc)
        exp = self.import_doc(self.doc | {"provenance": {"engine": "second"}})
        r = g.result(exp, "left", "q")
        original = g.store.blob

        def selective(key):
            self.assertNotEqual(key, g[unrelated]["manifest"])
            return original(key)

        with patch.object(g.store, "blob", side_effect=selective) as checked:
            self.assertTrue(g.status(r)["usable"])
            self.assertEqual(checked.call_count, 1)
            self.assertIn(exp, g.trace(r)["objects"])
            self.assertIn(r, g.impact(exp)["objects"])
            self.assertEqual(checked.call_count, 3)

    def test_captured_workflow_stays_connected_and_failed_output_is_refused(self):
        g = self.graph
        g.store.init()
        command = f"print({json.dumps(self.doc)!r})"

        def run(exit_code):
            return capture.run(
                g.store,
                "producer",
                [sys.executable, "-c", f"{command}; raise SystemExit({exit_code})"],
                cwd=self.root,
            )

        success = run(0)
        exp = g.from_artifact(success["stdout"], text="Captured", scope=self.scope)
        result = g.result(exp, "right", "q")
        key = g.hypothesis("A measurement", f"{readout(result)} = -5", scope=self.scope)
        trace = g.trace(key)
        for field in ("stdout", "execution", "request"):
            self.assertIn(success[field], trace["records"])
        self.assertIn(key, g.impact(success["request"])["objects"])
        self.assertEqual(g.status(key)["role"], "Hypothesis")
        with self.assertRaises(Error) as caught:
            g.from_artifact(run(1)["stdout"], text="Failed", scope=self.scope)
        self.assertEqual(caught.exception.code, "unsuccessful_execution")

    def test_strict_manifest(self):
        for doc in (
            [],
            {"metrics": self.doc["metrics"]},
            self.doc | {"provenance": {}},
            self.doc | {"metrics": []},
            self.doc | {"metrics": [{"case_id": ""}]},
            self.doc | {"metrics": [{"case_id": 1}]},
            self.doc | {"metrics": [{"case_id": "x"}] * 2},
            self.doc | {"metrics": [{"case_id": "left", "q": 2.5}]},
        ):
            with self.subTest(doc=doc), self.assertRaises(Error):
                self.import_doc(doc)
        for value in (None, True, "-5", []):
            doc = self.doc | {"metrics": [{"case_id": "left", "q": value}]}
            exp = self.import_doc(doc)
            with self.subTest(value=value), self.assertRaisesRegex(Error, "integer"):
                self.graph.result(exp, "left", "q")
        self.path.write_text('{"provenance":{"a":1},"metrics":[],"metrics":[]}')
        with self.assertRaisesRegex(Error, "duplicate key"):
            self.graph.experiment(self.path, scope="x", text="ambiguous")

    def test_citation_is_an_unchecked_premise(self):
        g = self.graph
        raw = b"Simulated reference\nTable 1\n"
        self.path.write_bytes(raw)
        with self.assertRaisesRegex(Error, "locator"):
            g.assume("Missing locator", fact("p"), scope="x", source=self.path)
        a = g.assume(
            "Assume transfer to this mesh",
            fact("transfer"),
            scope="x",
            source=self.path,
            locator="Table 1, row 4",
            explanation="Same boundary conditions",
        )
        self.path.unlink()
        item = g.status(a)
        self.assertEqual(item["role"], "Assumption")
        self.assertEqual(item["deduction"], "unchecked")
        self.assertTrue(item["usable"])
        self.assertEqual(item["citation"]["sha256"], digest(raw))
        self.assertEqual(g.store.blob(item["citation"]["sha256"]), raw)
        with self.assertRaisesRegex(Error, "science_statement"):
            g.bind(a, using=[])
        (g.store.path / "blobs" / digest(raw)).unlink()
        self.assertFalse(g.status(a)["usable"])
        self.assertEqual(g.status(a)["deduction"], "unchecked")

    def test_bind_fixes_exact_sources_and_cannot_use_unchecked_proposals_or_notes(self):
        g = self.graph
        exp = self.import_doc(self.doc)
        a, b = [g.result(exp, case, "q") for case in ("left", "right")]
        text = 'work note\n#eval IO.println "evil"\naxiom x : False'
        h = g.hypothesis(text, f"{readout(a)} = -5", scope=self.scope)
        other = g.hypothesis("New description", g[h]["proposition"], scope=self.scope)
        self.assertEqual(g.status(h)["role"], "Hypothesis")
        self.assertEqual(g.status(h)["deduction"], "unverified")
        self.assertNotEqual(h, other)
        inputs = g.inputs(g.bind(h, using=[a]))
        self.assertNotIn("#eval", inputs["challenge"])
        self.assertIn(str(int(a, 16)), inputs["challenge"])
        challenges = {
            g.inputs(g.bind(target, using=using))["challenge"]
            for target, using in ((h, [a]), (other, [a]), (h, [b]), (h, [a, b]), (h, [b, a]))
        }
        self.assertEqual(len(challenges), 5)
        for using in ([other], [h], [a, a], [exp], [g.note("checked!", about=[h])]):
            with self.subTest(using=using), self.assertRaises(Error):
                g.bind(h, using=using)
        wrong = g.assume("Other scope", fact("p"), scope={"units": "u", "run": True})
        with self.assertRaisesRegex(Error, "scopes"):
            g.bind(h, using=[wrong])
        with self.assertRaisesRegex(Error, "scopes"):
            g.hypothesis("Other scope", g[h]["proposition"], scope="elsewhere")
        with self.assertRaisesRegex(Error, "not found"):
            g.hypothesis("Missing", f"{quantity('a' * 64)} < 10", scope="x")

    def test_changes_block_sealed_but_unchecked_paths_before_lean(self):
        g = self.graph
        a = g.assume("Observed in A", fact("p"), scope="x")
        b = g.assume("Observed in B", fact("p"), scope="x")
        h = g.hypothesis("To check", fact("p"), scope="x")
        bound = g.bind(h, using=[a])
        change = g.retract(a, replacement=b, reason="Correction issued")
        self.assertEqual(g.status(a)["status"], "superseded")
        self.assertEqual(g.status(a)["changes"][0]["id"], change)
        self.assertEqual(g.inputs(bound)["using"][0]["id"], a)
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            with self.assertRaisesRegex(Error, "unavailable premise"):
                g.check(bound, "h0", toolchain=self.root)
            self.assertNotEqual(g.bind(h, using=[b]), bound)
            g.retract(b, reason="All withdrawn")
            self.assertEqual(g.status(b)["status"], "retracted")
            self.assertFalse(g.status(h)["usable"])

    def test_challenge_and_term_containment(self):
        for proposition in (
            "",
            "True) := by trivial",
            "(False",
            "True\n#eval 0",
            "by sorry",
            "(by exact True)",
            "True /- comment -/",
            "True ∧ sorryAx False",
            "True) ∧ (True",
            "True\naxiom fake : False",
            "I am a checked fact",
            "fact_abc",
            "«True»",
            "True\u202e",
        ):
            with self.subTest(proposition=proposition), self.assertRaises(Error):
                self.graph.hypothesis("test", proposition, scope="x")
        for proof in (
            "by trivial)\naxiom extra : False\n#check (1",
            "by trivial)\nexample : True := (",
            "by trivial -- (",
            'by trace "("; trivial',
            "by let c := '('; trivial)\\naxiom unused : False",
            "by trivial\x00",
            "\n",
        ):
            with self.subTest(proof=proof), self.assertRaises(Error):
                lean.solution("header", 0, proof)
        for placeholder in ("by sorry", "by admit", "sorryAx _ false", "axiom untrusted"):
            self.assertTrue(lean.has_placeholder(placeholder))

    def test_accepted_label_and_successful_exit_are_not_a_report(self):
        g = self.graph
        h = g.hypothesis("Yes", "False", scope="x")
        binding = g.bind(h, using=[])
        header = lean.statement(g[h], [])
        term = "by trivial"
        solution = g.store.put_blob(lean.solution(header, 0, term).encode())
        g.store.add(
            "science_proof",
            "unit",
            {
                "binding": binding,
                "term": g.store.put_blob(term.encode()),
                "solution": solution,
                "status": "accepted",
                "comparator": {
                    "exit_code": 0,
                    "accepted": True,
                    "solution_sha256": solution,
                    "challenge_sha256": g[binding]["challenge"],
                },
            },
            parents=[binding],
        )
        state = g.status(h)
        self.assertEqual(state["role"], "Hypothesis")
        self.assertFalse(state["usable"])
        self.assertEqual(state["proofs"][0]["status"], "unknown")

    def test_missing_toolchain_leaves_hypothesis_unverified(self):
        g = self.graph
        h = g.hypothesis("A tautology", "True", scope="math")
        with self.assertRaises(Error) as caught:
            g.prove(h, "by trivial", using=[], toolchain=self.root / "no-toolchain")
        self.assertEqual(caught.exception.code, "lean_unavailable")
        self.assertEqual(g.status(h)["role"], "Hypothesis")
        self.assertEqual(g.status(h)["proofs"], [])

    def test_missing_retraction_changes_the_inventory_even_without_dangling_links(self):
        g = self.graph
        key = g.assume("An unchecked premise", "True", scope=self.scope)
        withdrawal = g.retract(key, reason="Withdrew the source")
        snapshot = g.status(key)["snapshot"]
        self.assertEqual(g.status(key, snapshot=snapshot)["status"], "retracted")
        self.assertIn(withdrawal, g.trace(key, snapshot=snapshot)["records"])
        (g.store.path / "records" / f"{withdrawal}.json").unlink()
        # A retraction points to its target. The target cannot know about a missing retraction.
        self.assertEqual(g.status(key)["status"], "unchecked")
        for query in (g.status, g.trace, g.impact):
            with self.assertRaises(Error) as failure:
                query(key, snapshot=snapshot)
            self.assertEqual(failure.exception.code, "snapshot_mismatch")
        command = [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            self.root,
            "science",
            "trace",
            key,
            "--snapshot",
            snapshot,
        ]
        run = subprocess.run(command, capture_output=True, check=False)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(json.loads(run.stderr)["error"], "snapshot_mismatch")

    def test_read_only_cli(self):
        g = self.graph
        h = g.hypothesis("Lemma", "∀ (x : Nat), x + 0 = x", scope="math")
        binding = g.bind(h, using=[])
        ids = g.store.ids()
        for action, key in (("status", h), ("inputs", binding), ("trace", h), ("impact", h)):
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "praxic_evidence",
                    "--root",
                    str(self.root),
                    "--json",
                    "science",
                    action,
                    key,
                ],
                check=True,
                capture_output=True,
            )
            self.assertTrue(json.loads(result.stdout))
        self.assertEqual(g.store.ids(), ids)

    def test_decimal_conversion_and_bad_poisson_manifests(self):
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(ceil_ppb("0.00100000000000000000000000000000001"), 1000001)
            self.assertEqual(ceil_ppb("3.35211e-5"), 33522)
            self.assertEqual(ceil_ppb("1e-100"), 1)
            self.assertEqual(ceil_ppb("0"), 0)
        for value in ("-1", "NaN", "inf", "1_0", "1e99999", " 2", True, 0.1):
            with self.subTest(value=value), self.assertRaises(Error):
                ceil_ppb(value)
        for change in (
            {"l2_rel": "0.001"},
            {"l2_rel_ceil_ppb": True},
            {"degree": 1},
            {"case_id": "mesh-02"},
            {"l2_rel": "-0.1"},
            None,
        ):
            doc = json.loads(DEMO.read_text())
            if change is None:
                doc["metrics"].pop()
            else:
                doc["metrics"][0].update(change)
            self.path.write_bytes(canonical(doc))
            with self.subTest(change=change), self.assertRaises(Error) as caught:
                poisson_trial(self.root, self.path, toolchain=self.root)
            self.assertNotEqual(caught.exception.code, "lean_unavailable")

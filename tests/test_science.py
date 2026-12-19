import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import localcontext
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import capture, research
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
            g.proof_source(a, "by trivial", using=[])
        (g.store.path / "blobs" / digest(raw)).unlink()
        self.assertFalse(g.status(a)["usable"])
        self.assertEqual(g.status(a)["deduction"], "unchecked")

    def test_proof_source_fixes_exact_premises_and_cannot_use_proposals_or_notes(self):
        g = self.graph
        exp = self.import_doc(self.doc)
        a, b = [g.result(exp, case, "q") for case in ("left", "right")]
        text = 'work note\n#eval IO.println "evil"\naxiom x : False'
        h = g.hypothesis(text, f"{readout(a)} = -5", scope=self.scope)
        other = g.hypothesis("New description", g[h]["proposition"], scope=self.scope)
        self.assertEqual(g.status(h)["role"], "Hypothesis")
        self.assertEqual(g.status(h)["deduction"], "unverified")
        self.assertNotEqual(h, other)
        source = g.proof_source(h, "h0", using=[a])["source"]
        self.assertNotIn("#eval", source)
        self.assertIn(f"(h0 : ((readout {int(a, 16)}) = - 5))", source)
        sources = {
            g.proof_source(target, "h0", using=using)["module"]
            for target, using in ((h, [a]), (other, [a]), (h, [b]), (h, [a, b]), (h, [b, a]))
        }
        self.assertEqual(len(sources), 5)
        for using in ([other], [h], [a, a], [exp], [g.note("checked!", about=[h])]):
            with self.subTest(using=using), self.assertRaises(Error):
                g.proof_source(h, "h0", using=using)
        wrong = g.assume("Other scope", fact("p"), scope={"units": "u", "run": True})
        with self.assertRaisesRegex(Error, "scopes"):
            g.proof_source(h, "h0", using=[wrong])
        with self.assertRaisesRegex(Error, "scopes"):
            g.hypothesis("Other scope", g[h]["proposition"], scope="elsewhere")
        with self.assertRaisesRegex(Error, "not found"):
            g.hypothesis("Missing", f"{quantity('a' * 64)} < 10", scope="x")

    def test_changes_block_sealed_but_unchecked_paths_before_lean(self):
        g = self.graph
        a = g.assume("Observed in A", fact("p"), scope="x")
        b = g.assume("Observed in B", fact("p"), scope="x")
        h = g.hypothesis("To check", fact("p"), scope="x")
        change = g.retract(a, replacement=b, reason="Correction issued")
        self.assertEqual(g.status(a)["status"], "superseded")
        self.assertEqual(g.status(a)["changes"][0]["id"], change)
        ids = g.store.ids()
        with patch("subprocess.run", side_effect=AssertionError("unexpected command")):
            with self.assertRaisesRegex(Error, "unavailable premise"):
                g.prove(h, "h0", using=[a], toolchain=self.root)
            self.assertEqual(g.store.ids(), ids)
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
                lean.proof_module(
                    "M", "E", {"kind": "science_statement", "proposition": "True"}, [], proof
                )
        for placeholder in ("by sorry", "by admit", "sorryAx _ false", "axiom untrusted"):
            self.assertTrue(lean.has_placeholder(placeholder))

    def test_retired_proof_records_are_disclosed_but_grant_nothing(self):
        g = self.graph
        h = g.hypothesis("Yes", "True", scope="x")
        fields = {"target": h, "using": [], "protocol": "science-lean/v1", "challenge": "0" * 64}
        binding = g.store.add("science_binding", "old", fields, parents=[h])["id"]
        receipt = {"binding": binding, "status": "accepted", "comparator": {"accepted": True}}
        proof = g.store.add("science_proof", "old", receipt, parents=[binding])["id"]
        g.store.add("science_proof", "old", {**receipt, "status": "rejected"}, parents=[binding])
        notice = {"records": {"science_binding": 1, "science_proof": 2}, "check_with": "d50d0d5"}
        state = g.status(h)
        self.assertEqual(
            (state["role"], state["status"], state["proofs"]), ("Hypothesis", "proposed", [])
        )
        snapshot = state["snapshot"]
        self.assertEqual(state["archived"], notice)
        self.assertEqual(g.brief(h)["archived"], notice)
        self.assertEqual(g.trace(h)["archived"], notice)
        self.assertEqual(g.catalog()["archived"], notice)
        self.assertEqual(g.store.get(proof)["kind"], "science_proof")
        # Old proofs are not Lean proofs, so replay finds nothing to run and never calls Lean.
        missing = self.root / "no-toolchain"
        for replayed in (
            g.replay(h, toolchain=missing, snapshot=snapshot),
            g.replay_all(toolchain=missing, snapshot=snapshot),
        ):
            self.assertEqual((replayed["ok"], replayed["integrity"]), (True, "no_proofs"))
            self.assertEqual(replayed["archived"], notice)
            self.assertFalse(replayed["live"].get("supported", False))
        self.assertEqual(g.status(h)["snapshot"], snapshot)
        line = research.archived_line(notice)
        self.assertIn("1 science_binding", line)
        self.assertIn("d50d0d5", line)
        fresh = Science(self.root / "fresh")
        self.assertNotIn("archived", fresh.status(fresh.hypothesis("New", "True", scope="x")))

    def test_missing_toolchain_leaves_hypothesis_unverified(self):
        g = self.graph
        h = g.hypothesis("A tautology", "True", scope="math")
        before = g.store.ids()
        with self.assertRaises(Error) as caught:
            g.prove(h, "by trivial", using=[], toolchain=self.root / "no-toolchain")
        self.assertEqual(caught.exception.code, "lean_unavailable")
        # The release is checked before export, so no project or attempt is written.
        self.assertEqual(g.store.ids(), before)
        self.assertEqual(g.status(h)["role"], "Hypothesis")
        self.assertEqual(g.status(h)["proofs"], [])

    def test_cli_refuses_an_oversized_proof_file_before_reading_it_whole(self):
        h = self.graph.hypothesis("A tautology", "True", scope="math")
        proof = self.root / "proof.lean"
        proof.write_bytes(b"by trivial" + b" " * lean.LIMIT)
        before = self.graph.store.ids()
        for action in ("proof-source", "prove"):
            command = [sys.executable, "-B", "-m", "praxic_evidence", "--root", str(self.root)]
            command += ["science", action, h, "--proof", str(proof)]
            if action == "prove":
                command += ["--toolchain", str(self.root / "no-toolchain")]
            with self.subTest(action=action):
                done = subprocess.run(command, capture_output=True, text=True, check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("bounded Lean proof term", done.stderr + done.stdout)
        self.assertEqual(self.graph.store.ids(), before)

    def test_missing_retraction_changes_the_inventory_even_without_dangling_links(self):
        g = self.graph
        key = g.assume("An unchecked premise", "True", scope=self.scope)
        earlier = self.root / "before-withdrawal"
        shutil.copytree(g.store.path, earlier / ".praxic")
        withdrawal = g.retract(key, reason="Withdrew the source")
        snapshot = g.status(key)["snapshot"]
        self.assertEqual(g.status(key, snapshot=snapshot)["status"], "retracted")
        self.assertIn(withdrawal, g.trace(key, snapshot=snapshot)["records"])
        # A consistent earlier copy has no dangling links to reveal the missing withdrawal.
        stale = Science(earlier)
        self.assertEqual(stale.status(key)["status"], "unchecked")
        for query in (stale.status, stale.trace, stale.impact):
            with self.assertRaises(Error) as failure:
                query(key, snapshot=snapshot)
            self.assertEqual(failure.exception.code, "snapshot_mismatch")
        command = [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            earlier,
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
        term = self.root / "term.lean"
        term.write_text("fun x => rfl")
        ids = g.store.ids()
        proof_source = ("proof-source", h, "--proof", str(term))
        for action, key, *extra in (("status", h), ("trace", h), ("impact", h), proof_source):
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
                    *extra,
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

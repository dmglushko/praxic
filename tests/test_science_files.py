"""Named binary and external results and their separate scientific interpretation."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from praxic_evidence import dispatch
from praxic_evidence.science import Science, fact, readout
from praxic_evidence.store import METADATA, Error, digest


class FileResultTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.graph = Science(self.root)
        self.scope = {"experiment": "first batch"}
        self.source = self.root / "field.bin"
        self.payload = b"\x00\xff\x00\x02"
        self.source.write_bytes(self.payload)
        self.label = {"text": "Stored field", "scope": self.scope}
        self.file = self.graph.file_result(source=self.source, **self.label)
        self.p = fact("The field is valid")
        self.citation = {
            "scope": self.scope,
            "source_result": self.file,
            "locator": "Field header, offset 3",
            "explanation": "Interpret the final byte as the degree",
        }

    def test_external_binary_is_named_but_has_no_automatic_proof_meaning(self):
        g = self.graph
        self.source.write_bytes(b"replaced")
        self.assertEqual(g.read_file(self.file), self.payload)
        self.assertEqual(g[self.file]["sha256"], digest(self.payload))
        self.assertEqual(g.status(self.file)["role"], "Result")
        self.assertFalse(g.status(self.file)["usable"])
        artifact = g[self.file]["artifact"]
        self.assertEqual(g.file_result(artifact=artifact, **self.label), self.file)
        self.assertIn(self.file, g.impact(digest(self.payload), by_digest=True)["records"])
        note = g.note("Review this field before publishing.", about=[self.file])
        self.assertEqual(g.status(self.file)["notes"][0]["id"], note)
        with self.assertRaises(Error):
            g.hypothesis("No implicit number", f"{readout(self.file)} = 2", scope=self.scope)
        target = g.hypothesis("Field quality", self.p, scope=self.scope)
        with self.assertRaises(Error):
            g.proof_source(target, "by trivial", using=[self.file])
        for bad in (
            {},
            {"source": self.source, "artifact": artifact},
            {"artifact": artifact, "node": "step"},
            {"run": artifact},
        ):
            with self.subTest(bad=bad), self.assertRaises(Error):
                g.file_result(**self.label, **bad)

    def test_reference_tracks_the_version_that_was_cited(self):
        g = self.graph
        for change in ({"source": self.source}, {"scope": "another context"}, {"locator": ""}):
            with self.assertRaises(Error):
                g.assume("Reading", self.p, **(self.citation | change))
        a = g.assume("Reading", self.p, **self.citation)
        g.accept(a, reasoning="Test premise")
        self.assertEqual(g.status(a)["status"], "accepted")
        self.assertIn(self.file, g.trace(a)["objects"])
        self.assertIn(a, g.impact(self.file)["records"])
        self.source.write_bytes(b"replacement")
        new = g.file_result(source=self.source, **self.label)
        g.retract(self.file, replacement=new, reason="Revised the field")
        self.assertEqual(g.status(a)["status"], "unresolved")
        self.assertEqual(g.status(new)["status"], "available")
        self.assertEqual(g.read_file(self.file), self.payload)
        with self.assertRaises(Error):
            g.assume("Old reading", self.p, **self.citation)

    def test_lost_or_misidentified_bytes_block_the_interpretation(self):
        g = self.graph
        a = g.assume("Reading", self.p, **self.citation)
        g.accept(a, reasoning="Test premise")
        row = g[self.file]
        fields = {k: v for k, v in row.items() if k not in METADATA}
        fields["sha256"] = "0" * 64
        forged = g.store.add("file_result", "science", fields, parents=row["parents"])["id"]
        self.assertEqual(g.status(forged)["status"], "unavailable")
        (g.store.path / "blobs" / row["sha256"]).unlink()
        self.assertEqual(g.status(a)["status"], "unresolved")
        self.assertEqual(g.status(self.file)["status"], "unavailable")
        with self.assertRaises(Error):
            g.read_file(self.file)

    def test_workflow_file_rechecks_the_named_output_and_run(self):
        g = self.graph
        source = self.root / "emit.py"
        source.write_text("open('a','wb').write(b'a')\nopen('b','wb').write(b'b')\n")
        spec = {
            "name": "write",
            "code": ["emit.py"],
            "argv": [sys.executable, "-I", "-B", "emit.py"],
            "outputs": ["a", "b"],
        }
        report = dispatch.prepare(
            g.store, "bytes", "one", [dispatch.Stage("emit", spec)], cwd=self.root, engine="local"
        ).run()
        run = report["id"]
        key = g.file_result(run=run, node="emit", output="a", **self.label)
        self.assertEqual(g.read_file(key), b"a")
        trace = g.trace(key)
        for obj in [run, report["nodes"]["emit"]["worker"], report["nodes"]["emit"]["execution"]]:
            self.assertIn(obj, trace["records"])
        with self.assertRaises(Error):
            g.file_result(run=run, node="emit", output="missing", **self.label)
        row = g[key]
        fields = {k: v for k, v in row.items() if k not in METADATA}
        fields["output"] = "b"
        mismatch = g.store.add("file_result", "science", fields, parents=row["parents"])["id"]
        self.assertEqual(g.status(mismatch)["status"], "unavailable")

    @unittest.skipUnless(os.getenv("PRAXIC_LEAN_TOOLCHAIN"), "requires Lean")
    def test_replay_preserves_the_deduction_after_file_withdrawal(self):
        g = self.graph
        a = g.assume("Interpreted field", f"{self.p} ∧ {fact('degree two')}", **self.citation)
        g.accept(a, reasoning="Test premise")
        target = g.hypothesis("Field quality", self.p, scope=self.scope)
        toolchain = os.environ["PRAXIC_LEAN_TOOLCHAIN"]
        proof = g.prove(target, "h0.1", using=[a], toolchain=toolchain)
        self.assertEqual(proof["status"], "accepted")
        self.assertEqual(g.status(target)["status"], "supported")
        g.retract(self.file, reason="Remove the only supporting measurement")
        replay = g.replay(target, toolchain=toolchain)
        self.assertTrue(replay["ok"])
        self.assertFalse(replay["live"]["supported"])
        self.assertEqual(replay["results"][0]["id"], self.file)
        self.assertEqual(replay["results"][0]["status"], "retracted")
        self.assertEqual(replay["proofs"][0]["outcome"], "confirmed_accepted")

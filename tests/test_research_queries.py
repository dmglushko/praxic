"""A new reader can inspect and extend a copy without changing the handed-off inventory."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.dispatch import Stage
from praxic_evidence.graph import View
from praxic_evidence.science import Science, fact, quantity, readout
from praxic_evidence.store import Error, digest, parse


def command(root, *args, compact=True, success=True):
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "praxic_evidence",
            "--root",
            str(root),
            *(["--json"] if compact else []),
            "science",
            *map(str, args),
        ],
        capture_output=True,
        check=False,
    )
    if success:
        if result.returncode:
            raise AssertionError(result.stderr)
        return parse(result.stdout) if compact else result.stdout.decode()
    if not result.returncode:
        raise AssertionError(result.stdout)
    return parse(result.stderr)["error"]


class ReadingTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "project"
        g = self.graph = Science(self.root, study="instruments")
        self.raw = self.home / "paper"
        self.raw.write_bytes(b'{"sample":[0.000123,"0.000234"]}')
        f = self.file = g.file_result(source=self.raw, text="Published file", scope="calibration")
        self.a, self.b = [
            g.measure(
                f, metric="tolerance", case=key, scale=10**6, unit="ppm", pointer=f"/sample/{i}"
            )
            for i, key in enumerate(("left", "right"))
        ]
        self.claim = g.hypothesis(
            "Test a sensor",
            f"{quantity(self.a)} < {readout(self.a)} + {readout(self.b)} ∧ {fact('sensor')}",
            scope="calibration",
        )
        self.note = g.note("Review this figure", about=[self.file, self.claim])
        self.snapshot = View(g.store).snapshot

    def test_brief_escapes_supplied_controls(self):
        claim = self.graph.hypothesis("Claim\nSupported\x1b[2J", "True", scope="test")
        brief = command(self.root, "brief", claim, compact=False)
        self.assertIn(r"Claim\nSupported\x1b[2J", brief)
        self.assertNotIn("\nSupported", brief)

    def test_interpretation_and_recorded_value_remain_distinct(self):
        g = self.graph
        symbols = g.symbols(self.claim, snapshot=self.snapshot)
        self.assertEqual(symbols["display"], "quantity[1] < readout[1] + readout[2] ∧ fact[1]")
        self.assertEqual(symbols["facts"][0]["name_digest"], digest(b"sensor"))
        self.assertEqual([x["recorded_value"] for x in symbols["results"]], [123, 234])
        self.assertEqual([x["id"] for x in symbols["results"]], [self.a, self.b])
        self.assertNotIn("quantity_value", symbols["results"][0])
        self.assertEqual(command(self.root, "symbols", self.claim), symbols)
        self.assertEqual(View(g.store).snapshot, self.snapshot)

    def test_catalog_filters_and_related_note(self):
        g = self.graph
        found = command(
            self.root,
            "catalog",
            "--metric",
            "tolerance",
            "--case-id",
            "right",
            "--role",
            "Result",
            "--in-study",
            "instruments",
            "--status",
            "available",
        )
        self.assertEqual(
            found["objects"], g.catalog(metric="tolerance", case_id="right")["objects"]
        )
        self.assertEqual(found["objects"][0]["id"], self.b)
        self.assertEqual(g.catalog(text="PUBLISHED")["objects"][0]["id"], self.file)
        self.assertFalse(g.catalog(study="other")["objects"])
        info = g.brief(self.claim)
        self.assertEqual(info["proofs"], [])
        self.assertEqual(info["notes"][0]["related"][0]["sha256"], digest(self.raw.read_bytes()))
        self.assertEqual(info["notes"][0]["id"], self.note)
        text = command(self.root, "brief", self.claim, compact=False)
        self.assertIn("Hypothesis · proposed", text)
        self.assertIn("Published file", text)
        self.assertNotIn(quantity(self.a), text)
        self.assertEqual(command(self.root, "brief", self.claim), info)
        self.assertEqual(View(g.store).snapshot, self.snapshot)

    def test_file_retrieval_never_overwrites_or_uses_current_source(self):
        expected = self.raw.read_bytes()
        self.raw.write_bytes(b"edited")
        output = self.home / "extracted"
        r = command(self.root, "file", self.file, "--output", output, "--snapshot", self.snapshot)
        self.assertEqual((r["bytes"], r["sha256"]), (len(expected), digest(expected)))
        self.assertEqual(output.read_bytes(), expected)
        output.write_bytes(b"new")
        command(self.root, "file", self.file, "--output", output, success=False)
        self.assertEqual(output.read_bytes(), b"new")
        self.assertEqual(View(self.graph.store).snapshot, self.snapshot)
        self.assertEqual(
            command(
                self.root,
                "withdraw",
                self.file,
                "--reason",
                "changed",
                "--snapshot",
                "0" * 64,
                success=False,
            ),
            "snapshot_mismatch",
        )
        result = command(
            self.root, "withdraw", self.file, "--reason", "changed", "--snapshot", self.snapshot
        )
        self.assertEqual(result["status"], "retracted")
        self.assertEqual(self.graph.status(self.a)["status"], "unavailable")
        self.assertEqual(self.graph.read_file(self.file), expected)

    def test_scenario_has_no_side_effects_and_rejects_bad_roots(self):
        g = self.graph
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            scenario = g.what_if(self.file, snapshot=self.snapshot)
        expected = sorted([self.a, self.b, self.file])
        self.assertEqual(scenario["lost_objects"], expected)
        by_digest = command(self.root, "what-if", "--digest", digest(self.raw.read_bytes()))
        self.assertEqual(by_digest["lost_objects"], expected)
        self.assertEqual(by_digest["conclusions"], [])
        self.assertEqual(View(g.store).snapshot, self.snapshot)
        self.assertTrue(g.status(self.a)["usable"])
        for call in (
            lambda: g.what_if(),
            lambda: g.what_if("0" * 64),
            lambda: g.what_if(self.note),
            lambda: g.what_if(digests=["0" * 64]),
            lambda: g.what_if(digests="0" * 64),
            lambda: g.what_if(self.a, snapshot="0" * 64),
        ):
            with self.assertRaises(Error):
                call()

    def test_reconfigure_changes_only_requested_settings(self):
        g = self.graph
        plan = g.plan(
            "Demo",
            scope="demo",
            cwd=self.root,
            stages=[Stage("one", {"name": "demo", "argv": ["/usr/bin/true"]})],
        )
        changed = command(
            self.root,
            "configure",
            plan.id,
            "--cpus",
            2,
            4,
            "--jobs",
            3,
            "--stage-seconds",
            60,
        )
        new = g.open_experiment(changed["id"])
        self.assertEqual(new.history(), [])
        self.assertEqual(new.record["policy"]["placement"], {"cpus": [2, 4]})
        self.assertEqual(new.record["stage_seconds"], 60)
        self.assertEqual(new.record["jobs"], 3)
        self.assertEqual(new.record["materials"], plan.record["materials"])
        self.assertEqual(new.record["engine"], "local")
        self.assertEqual(plan.record["engine"], "local")
        for args in (
            ("configure", plan.id, "--engine", "snakemake"),
            ("run", plan.id, "--run-id", "one", "--python", "/usr/bin/python3"),
        ):
            self.assertEqual(command(self.root, *args, success=False), "usage")
        self.assertEqual(plan.history(), [])

    def test_all_project_replay_is_explicit(self):
        for choices in ([], ["--all", self.claim], ["--all", "--require-supported"]):
            self.assertEqual(
                command(self.root, "replay", *choices, "--toolchain", "/missing", success=False),
                "usage",
            )
        r = command(self.root, "replay", "--all", "--toolchain", "/unused")
        self.assertEqual(r["scope"], "project")
        self.assertFalse(r["toolchain_checked"])
        self.assertEqual(r["live"][self.claim]["role"], "Hypothesis")


@unittest.skipUnless(os.getenv("PRAXIC_LEAN_TOOLCHAIN"), "optional Lean 4.37.0 checks")
class ProofPathsTest(unittest.TestCase):
    def test_withdrawing_one_or_both_citations_and_replaying_every_proof(self):
        toolchain = os.environ["PRAXIC_LEAN_TOOLCHAIN"]
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        src = work / "study"
        g = Science(src)
        p = fact("calibration")
        a, b = [g.assume(name, p, scope="test") for name in ("source a", "source b")]
        target = g.hypothesis("Calibrated", p, scope="test")
        results = [g.prove(target, "h0", using=[key], toolchain=toolchain) for key in (a, b)]
        proofs = [result["id"] for result in results]
        downstream = g.hypothesis("Twice", f"{p} ∧ {p}", scope="test")
        last = g.prove(downstream, "⟨h0, h0⟩", using=[target], toolchain=toolchain)
        control = g.hypothesis("False", "False", scope="test")
        rejected = g.prove(control, "by decide", using=[], toolchain=toolchain)
        self.assertEqual(rejected["status"], "rejected")
        snap = View(g.store).snapshot
        detail = g.brief(downstream)
        self.assertEqual({row["id"] for row in detail["assumptions"]}, {a, b})
        self.assertFalse(any(row["required"] for row in detail["assumptions"]))
        for exclude in (a, proofs[0], results[0]["justification"]):
            preview = {row["id"]: row for row in g.what_if(exclude)["conclusions"]}
            self.assertEqual(preview[target]["lost_proofs"], proofs[:1])
            self.assertEqual(preview[target]["remaining_proofs"], proofs[1:])
            self.assertEqual(preview[downstream]["outcome"], "retained")
            self.assertEqual(preview[downstream]["remaining_proofs"], [last["id"]])
        applications = {last["justification"], *(r["justification"] for r in results)}
        self.assertEqual(
            set(g.what_if(a, b)["lost_objects"]), {a, b, target, downstream, *applications}
        )
        self.assertEqual(
            set(g.what_if(proofs[0], proofs[1])["lost_objects"]),
            {target, downstream, *proofs, *applications},
        )
        self.assertEqual(View(g.store).snapshot, snap)
        copy = work / "transfer"
        transfer = command(src, "export", downstream, copy, "--snapshot", snap)
        self.assertEqual(transfer["snapshot"], snap)
        self.assertEqual({p.name for p in (copy / ".praxic").iterdir()}, {"records.db", "blobs"})
        with self.assertRaisesRegex(Error, "limit is 2"):
            Science(copy).replay_all(toolchain=toolchain, max_proofs=2)
        audit = command(copy, "replay", "--all", "--snapshot", snap, "--toolchain", toolchain)
        self.assertTrue(audit["ok"])
        # The rejected control is a diagnostic attempt, not a proof to replay.
        self.assertEqual(audit["replayed_proofs"], 3)
        self.assertFalse(audit["live"][control]["supported"])
        self.assertTrue(audit["live"][downstream]["supported"])
        self.assertEqual({p.name for p in (copy / ".praxic").iterdir()}, {"records.db", "blobs"})
        moved = Science(copy)
        moved.retract(a, reason="unavailable")
        self.assertEqual(moved.brief(downstream)["assumptions"][0]["id"], b)
        self.assertTrue(moved.brief(downstream)["assumptions"][0]["required"])
        moved.retract(b, reason="withdrawn")
        self.assertEqual(moved.status(downstream)["status"], "unsupported")
        self.assertEqual(View(g.store).snapshot, snap)

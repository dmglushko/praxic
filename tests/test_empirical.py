"""Offline empirical checks on received inventories and their saved blobs."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import client as px
from praxic_evidence.store import METADATA, Store
from tests.cli import run_cli
from tests.record_damage import record_db


def payload(answer):
    return {
        k: v for k, v in answer.items() if k not in {"operation", "schema", "exit_code", "causes"}
    }


class Example(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.p = px.open(self.home / "project", study="lab")
        self.store = Store(self.p.root)
        self.table = self.capture("i,x\n1,15\n2,30\n")
        self.roster = self.capture("i\n2\n1\n")
        self.group = self.select(self.table)

    def capture(self, text):
        path = self.home / "input"
        path.write_text(text)
        return self.p.capture(path, scope="test")

    def select(self, table):
        return self.p.select(
            table,
            fields={"v": px.column("x", unit="s")},
            csv={"keys": [{"column": "i", "type": "integer"}], "roster": {"file": self.roster}},
        )

    def run_copy(self, source, name, reuse=True):
        (self.home / "copy.py").write_text(
            "from pathlib import Path\nPath('out').write_bytes(Path('data').read_bytes())\n"
            "Path('sibling').write_text('also required')\n"
        )
        stage = px.Stage(
            "copy",
            {
                "name": "copy",
                "argv": [sys.executable, "-I", "-S", "copy.py"],
                "code": ["copy.py"],
                "inputs": {"data": source},
                "outputs": ["out", "sibling"],
            },
        )
        policy = px.Policy(reuse={"*": {"mode": "content"}}) if reuse else px.Policy()
        return self.p.plan(
            "Copy",
            scope="test",
            cwd=self.home,
            stages=[stage],
            policy=policy,
            jobs=1,
        ).run(name)

    def forge(self, row, **changes):
        fields = {k: v for k, v in row.items() if k not in METADATA}
        return self.store.add(row.kind, row.study, fields | changes, parents=row.parents)["id"]

    def cli(self, *args):
        reply = run_cli(self.p.root, "--json", *args)
        result = json.loads(reply.stdout)
        self.assertEqual(reply.returncode, result["exit_code"])
        return result

    def freeze(self, directory):
        for path in [directory, *directory.rglob("*")]:
            self.addCleanup(path.chmod, path.stat().st_mode)
            path.chmod(0o500 if path.is_dir() else 0o400)

    @staticmethod
    def tree(folder):
        return {
            p.relative_to(folder): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in folder.rglob("*")
        }


class VerifyTest(Example):
    def test_standalone_reading_ignores_group_but_checks_its_own_dependencies(self):
        p = self.p
        reading = self.group["v[1]"]
        p.retract(self.group["v[2]"], reason="unrelated observation")
        pin = p.snapshot()
        before = self.tree(p.root)
        self.assertFalse(p.verify(self.group, snapshot=pin).supported)
        with (
            patch("praxic_evidence.selection.load", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            checked = p.verify(reading, snapshot=pin, require_support=True)
            self.assertEqual(checked.value, 15)
            self.assertEqual(checked.source.roster, self.roster.id)
            self.assertEqual(set(checked.dependencies), {self.table.id, self.roster.id})
            self.assertEqual(checked.reading.id, reading.id)
            self.assertIn("csv_roster", checked.checked)
            self.assertNotIn("selection_members", checked.checked)
            self.assertTrue(
                {"selection_members", "selection_order", "group_coverage"} <= set(checked.not_run)
            )
            self.assertNotIn("coverage", checked)
            self.assertEqual(
                payload(checked),
                self.cli("verify", reading.id, "--snapshot", pin, "--require", "supported")[
                    "result"
                ],
            )
        self.assertEqual(self.tree(p.root), before)
        p.retract(self.roster, reason="bad roster")
        with record_db(self.store) as db:
            db.execute("DELETE FROM links WHERE kind='science_change'")
        with self.assertRaises(px.GateError) as caught:
            p.verify(reading, snapshot=p.snapshot(), require_support=True)
        self.assertEqual(caught.exception.exit_code, 3)
        self.assertEqual(caught.exception.result.integrity, "verified")

    def test_standalone_json_and_damaged_readings(self):
        p = self.p
        source = self.capture('{"v":1.5}')
        value = p.select(source, fields={"v": px.decimal("/v", unit="K", scale=10)})["v"]
        forged = [self.forge(r.record, value=16) for r in (value, self.group["v[1]"])]
        pin = p.snapshot()
        self.assertEqual(p.verify(value, snapshot=pin).value, 15)
        for key in forged:
            with self.assertRaises(px.GateError) as caught:
                p.verify(key, snapshot=pin)
            self.assertEqual(caught.exception.result.causes[0].code, "result_mismatch")
        (self.store.path / "blobs" / source.record.sha256).unlink()
        with self.assertRaises(px.GateError) as caught:
            p.verify(value, snapshot=pin)
        self.assertEqual(caught.exception.result.causes[0].code, "missing_evidence")

    def test_read_only_offline_and_pin(self):
        p = self.p
        pin = p.snapshot()
        self.assertEqual(self.cli("verify", self.group.id)["exit_code"], 2)
        with self.assertRaises(TypeError):
            p.verify(self.group)
        with self.assertRaises(px.Error):
            p.verify(self.group, snapshot=pin, toolchain="absent")
        self.freeze(p.root)
        before = self.tree(p.root)
        with patch("subprocess.Popen", side_effect=AssertionError):
            checked = p.verify(self.group, snapshot=pin, require_support=True)
            self.assertEqual([r.value for r in checked.readings], [30, 15])
            self.assertIn("csv_roster", checked.checked)
            self.assertEqual(checked.integrity, "verified")
            self.assertEqual(checked.not_run, ["lean", "numerical_reproduction"])
            args = ["verify", self.table.id, "--snapshot", pin]
            self.assertEqual(self.cli(*args)["result"], payload(p.verify(self.table, snapshot=pin)))
            self.assertIn("integrity verified", run_cli(p.root, *args).stdout)
            stale = self.cli("verify", self.group.id, "--snapshot", "0" * 64)
            self.assertEqual(stale["causes"][0]["code"], "snapshot_mismatch")
        self.assertEqual(self.tree(p.root), before)
        self.assertEqual(p.snapshot(), pin)

    def test_preview_does_not_count_a_hidden_withdrawal_twice(self):
        p = self.p
        p.retract(self.table, reason="bad units")
        pin = p.snapshot()
        with record_db(self.store) as db:
            db.execute("DELETE FROM links WHERE kind='science_change'")
        before = self.tree(p.root)
        change = px.Discredit(self.table, reason="faulty sensor")
        preview = p.preview_change(change, snapshot=pin)
        self.assertEqual(preview.newly_blocked_interpretations, [])
        self.assertEqual(preview.newly_blocked_readings, [])
        self.assertEqual(self.tree(p.root), before)
        copy = px.open(shutil.copytree(p.root, self.home / "copy"), study="lab")
        decision = copy.discredit(self.table.id, reason=change.reason, snapshot=pin)
        self.assertEqual(preview.decision, decision.id)
        for root in (self.table.id, *self.group.record.members.values()):
            self.assertFalse(p.verify(root, snapshot=pin).supported)
            self.assertFalse(copy.verify(root, snapshot=copy.snapshot()).supported)

    def test_withdrawal_hidden_in_index_and_member_decisions(self):
        p = self.p
        p.retract(self.roster, reason="bad roster")
        p.retract(self.group["v[1]"], reason="wrong")
        with record_db(self.store) as db:
            db.execute("DELETE FROM links WHERE kind='science_change'")
        pin = p.snapshot()
        before = self.tree(p.root)
        checked = p.verify(self.group, snapshot=pin)
        self.assertFalse(checked.supported)
        self.assertEqual(checked.integrity, "verified")
        self.assertEqual(
            {b.id for b in checked.blockers if b.status == "retracted"},
            {self.roster.id, self.group["v[1]"].id},
        )
        with self.assertRaises(px.GateError) as caught:
            p.verify(self.roster, snapshot=pin, require_support=True)
        self.assertEqual(caught.exception.exit_code, 3)
        self.assertEqual(self.tree(p.root), before)

    def test_faults(self):
        p = self.p
        bad = self.forge(self.group.record, members={})
        blob = self.store.path / "blobs" / self.roster.record.sha256
        pin = p.snapshot()
        for root, code in [
            (bad, "selection_mismatch"),
            (self.group.id, "digest_mismatch"),
            (self.group.id, "missing_evidence"),
        ]:
            if code == "digest_mismatch":
                blob.chmod(0o600)
                blob.write_bytes(b"i\n2\n3\n")
            if code == "missing_evidence":
                blob.unlink()
            result = self.cli("verify", root, "--snapshot", pin)
            self.assertEqual(result["exit_code"], 5)
            self.assertEqual(result["causes"][0]["code"], code)
            self.assertFalse(result["result"]["supported"])
            self.assertEqual(p.snapshot(), pin)

    def test_cache_hit_and_original_acquisition(self):
        p = self.p
        run = self.run_copy(self.table, "first")
        other = self.capture("i,x\n1,15\n2,30\n")
        second = self.run_copy(other, "second")
        out = second.file("copy", "out")
        sibling = second.file("copy", "sibling")
        selected = self.select(out)
        fresh = self.run_copy(other, "fresh", reuse=False).file("copy", "out")
        forged = self.forge(out.record, producer=fresh.record.producer)
        self.assertNotEqual(out.record.producer, fresh.record.producer)
        self.assertEqual(out.record.sha256, fresh.record.sha256)
        pin = p.snapshot()
        self.assertTrue(p.verify(run, snapshot=pin).supported)
        with self.assertRaises(px.GateError) as caught:
            p.verify(forged, snapshot=pin)
        self.assertEqual(caught.exception.result.causes[0].code, "producer_mismatch")
        ext = p.external(
            second, name="outside", required_for=["reproduce"], path=self.home / "input"
        )
        change = px.Discredit(self.table, reason="original instrument")
        preview = p.preview_change(change, snapshot=p.snapshot())
        effects = {e.run: e for e in preview.stage_effects}
        self.assertEqual(set(effects), {run.id, second.id})
        self.assertFalse(effects[second.id].plan_blocked)
        cached = effects[second.id].stages["copy"]
        self.assertTrue(cached.cached)
        self.assertEqual(cached.effect, "direct")
        self.assertEqual(cached.inputs[0].via, "producer")
        self.assertEqual(cached.inputs[0].source, self.table.artifact.id)
        p.discredit(self.table, reason="original instrument")
        pin = p.snapshot()
        copy = self.home / "received"
        shutil.copytree(self.store.path, copy / ".praxic")
        reader = px.open(copy)
        with patch("subprocess.Popen", side_effect=AssertionError):
            for root in (out, selected, selected["v[1]"], second):
                result = reader.verify(root.id, snapshot=pin)
                self.assertEqual(result.integrity, "verified")
                self.assertIn("cache_hits", result.checked)
                self.assertFalse(result.supported)
                self.assertIn(self.table.artifact.id, result.artifacts)
                self.assertIn(other.artifact.id, result.artifacts)
                self.assertEqual(result.evidence.external[0].id, ext.id)
                self.assertEqual(result.evidence.external[0].status, "unexamined")
        (copy / ".praxic" / "blobs" / sibling.record.sha256).unlink()
        with self.assertRaises(px.GateError) as err:
            reader.verify(out.id, snapshot=pin)
        self.assertEqual(err.exception.result.causes[0].code, "missing_evidence")

    def test_scoped_input_withdrawal_and_byte_only_discredit(self):
        p = self.p
        scoped = self.run_copy(self.table, "scoped")
        byte_only = self.run_copy(self.table.artifact, "bytes")
        output = scoped.file("copy", "out")
        p.retract(self.table, reason="scope withdrawn")
        pin = p.snapshot()
        for root in (scoped, output):
            checked = p.verify(root, snapshot=pin)
            self.assertEqual(checked.integrity, "verified")
            self.assertFalse(checked.supported)
            self.assertIn(self.table.id, [blocker.id for blocker in checked.blockers])
        self.assertTrue(p.verify(byte_only, snapshot=pin).supported)
        p.discredit(self.table, reason="acquisition invalid")
        self.assertFalse(p.verify(byte_only, snapshot=p.snapshot()).supported)

    def test_external_and_manifest(self):
        p = self.p
        path = self.home / "manifest"
        path.write_text('{"provenance":{"test":1},"metrics":[{"case_id":"a","x":7}]}')
        exp = p.experiment(path, text="trial", scope="test")
        group = p.select(exp, fields={"x": px.metric("x", case="a")})
        ext = p.external(exp, name="data", required_for=["support"], path=path)
        pin = p.snapshot()
        self.assertEqual(p.verify(group, snapshot=pin).missing_external[exp.id], [ext.id])
        checked = p.verify(group, snapshot=pin, resolve={ext: path}, require_support=True)
        self.assertEqual(checked.readings[0].value, 7)
        self.assertEqual(p.verify(group["x"], snapshot=pin).missing_external[exp.id], [ext.id])
        reading = p.verify(group["x"], snapshot=pin, resolve={ext: path}, require_support=True)
        self.assertEqual((reading.value, reading.source.id), (7, exp.id))
        path.write_text("changed")
        with self.assertRaises(px.GateError) as caught:
            p.verify(group, snapshot=pin, resolve={ext: path})
        self.assertEqual(caught.exception.result.causes[0].code, "external_mismatch")


class ExportTest(Example):
    def test_selected_payloads_and_stable_manifest(self):
        other = self.capture("i,x\n1,15\n2,30\n")
        ext = self.p.external(other, name="raw", path=self.home / "input", required_for=["audit"])
        pin = self.p.snapshot()
        roots = [self.table, self.group, other]
        self.freeze(self.p.root)
        before = self.tree(self.p.root)
        first = self.home / "one"
        second = self.home / "two"
        manifest = self.p.export_evidence(roots, first, snapshot=pin).manifest
        reply = self.cli(
            "export-evidence", second, *(x.id for x in reversed(roots)), "--snapshot", pin
        )
        self.assertEqual(reply["result"]["manifest"], manifest)
        self.assertEqual(
            (first / "manifest.json").read_bytes(), (second / "manifest.json").read_bytes()
        )
        self.assertEqual(manifest.schema, "praxic-empirical/1")
        self.assertNotEqual(
            manifest.entries[self.table.id].occurrence, manifest.entries[other.id].occurrence
        )
        self.assertEqual(manifest.entries[self.group.id].readings[0].value, 30)
        self.assertEqual(manifest.external_not_included[ext.id].status, "unexamined")
        self.assertEqual(
            list((first / "blobs").iterdir()), [first / "blobs" / self.table.record.sha256]
        )
        self.assertEqual(self.tree(self.p.root), before)

    def test_export_refusals(self):
        p = self.p
        pin = p.snapshot()
        destination = self.home / "new"
        (self.home / "link").symlink_to(self.home, target_is_directory=True)
        for roots, path, snapshot in [
            ([], destination, pin),
            ([self.table] * 2, destination, pin),
            ([self.group["v[1]"]], destination, pin),
            ([self.group], self.home, pin),
            ([self.group], self.home / "link" / "new", pin),
            ([self.group], p.root / "bad", pin),
            ([self.group], destination, "0" * 64),
        ]:
            with self.assertRaises(px.Error):
                p.export_evidence(roots, path, snapshot=snapshot)
        self.assertFalse(destination.exists())
        self.assertFalse((p.root / "bad").exists())
        with (
            patch.object(Store, "copy_blob", side_effect=px.Error("corrupt", "damaged")),
            self.assertRaises(px.Error),
        ):
            p.export_evidence([self.table], destination, snapshot=pin)
        self.assertFalse(destination.exists())

    def test_reuse_identity_in_export(self):
        self.run_copy(self.table, "one")
        other = self.capture("i,x\n1,15\n2,30\n")
        second = self.run_copy(other, "two")
        out = second.file("copy", "out")
        self.p.retract(out, reason="withdrawn interpretation")
        manifest = self.p.export_evidence(
            [out], self.home / "out", snapshot=self.p.snapshot()
        ).manifest
        entry = manifest.entries[out.id]
        self.assertEqual(entry.support, "unsupported")
        self.assertEqual((entry.run, entry.node, entry.output), (second.id, "copy", "out"))
        self.assertEqual(entry.inputs[0].artifact, self.table.artifact.id)
        self.assertEqual(entry.producer, out.record.producer)
        node = manifest.runs[second.id].nodes["copy"]
        self.assertEqual(manifest.requests[node.request].inputs[0].artifact, other.artifact.id)


class VerifyExportTest(Example):
    def setUp(self):
        super().setUp()
        self.other = self.capture("i,x\n1,15\n2,30\n")
        self.roots = [self.group, self.other]
        self.pin = self.p.snapshot()
        self.dest = self.home / "sent"
        self.p.export_evidence(self.roots, self.dest, snapshot=self.pin)
        self.manifest = self.dest / "manifest.json"
        self.blob = self.dest / "blobs" / self.other.record.sha256

    def verify(self):
        return self.p.verify_export(self.roots, self.dest, snapshot=self.pin)

    def test_exact_export(self):
        self.freeze(self.p.root)
        self.freeze(self.dest)
        before = self.tree(self.home)
        result = self.verify()
        self.assertEqual(
            self.cli(
                "verify-export", self.dest, *(k.id for k in self.roots), "--snapshot", self.pin
            )["result"],
            payload(result),
        )
        self.assertEqual(result.integrity, "verified")
        self.assertEqual(result.measurements, "verified")
        self.assertTrue(result.supported)
        for roots in [[self.group], [self.group, self.table]]:
            with self.assertRaises(px.Error) as err:
                self.p.verify_export(roots, self.dest, snapshot=self.pin)
            self.assertEqual(err.exception.code, "export_mismatch")
        self.assertEqual(self.tree(self.home), before)

    def test_substitute_occurrence_or_omit_member(self):
        original = self.manifest.read_bytes()
        self.manifest.chmod(0o600)
        for field in ("occurrence", "readings"):
            data = json.loads(original)
            entry = data["entries"][self.group.id]
            if field == "readings":
                entry[field].pop()
            else:
                entry[field] = self.other.occurrence
            self.manifest.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
            with self.assertRaises(px.Error) as err:
                self.verify()
            self.assertEqual(err.exception.code, "export_mismatch")

    def test_untrusted_files(self):
        extra = self.dest / "extra"
        extra.touch()
        with self.assertRaises(px.Error):
            self.verify()
        extra.unlink()
        self.blob.chmod(0o600)
        self.blob.write_bytes(b"i,x\n1,15\n2,31\n")
        for code in ("digest_mismatch", "missing_evidence", "unsafe_path", "unsafe_path"):
            with self.assertRaises(px.Error) as err:
                self.verify()
            self.assertEqual(err.exception.code, code)
            if code == "missing_evidence":
                self.blob.symlink_to(self.home / "input")
            else:
                self.blob.unlink()
                if code == "unsafe_path":
                    os.mkfifo(self.blob)


class BundleTest(Example):
    def setUp(self):
        super().setUp()
        self.dest = self.home / "bundle"
        self.inventory = self.dest / "records.jsonl"

    def test_exact_preview_offline_and_siblings(self):
        p = self.p
        first = self.run_copy(self.table, "one")
        second = self.run_copy(first.file("copy", "out"), "two")
        output = second.file("copy", "out")
        selected = self.select(output)
        sibling = second.file("copy", "sibling")
        unrelated = self.capture("private and unrelated")
        p.note("sensitive metadata", about=[unrelated])
        pin = p.snapshot()
        roots = [selected.id]
        before = self.tree(p.root)
        with patch("subprocess.Popen", side_effect=AssertionError):
            preview = p.preview_export(roots, snapshot=pin, self_contained=True)
            self.assertEqual(
                preview,
                self.cli("preview-export", selected.id, "--snapshot", pin, "--self-contained")[
                    "result"
                ],
            )
            self.assertIn("unrelated", preview.exposure)
            self.assertGreater(preview.records_outside_check, 0)
            self.assertIn("roster", preview.blobs[self.roster.record.sha256].reasons)
            self.assertIn("run_output", preview.blobs[sibling.record.sha256].reasons)
            self.assertNotIn(unrelated.record.sha256, preview.blobs)
            self.assertEqual(self.tree(p.root), before)
            sent = self.cli(
                "export-evidence", self.dest, selected.id, "--snapshot", pin, "--self-contained"
            )
            self.assertEqual(sent["exit_code"], 0, sent)
        self.assertIn(b"sensitive metadata", self.inventory.read_bytes())
        self.assertEqual(self.tree(p.root), before)
        self.assertEqual(
            preview.total_bytes, sum(f.stat().st_size for f in self.dest.rglob("*") if f.is_file())
        )
        self.assertEqual(set(preview.blobs), {f.name for f in (self.dest / "blobs").iterdir()})
        sibling_sha = sibling.record.sha256
        shutil.rmtree(p.root)
        with patch("subprocess.Popen", side_effect=AssertionError):
            before = self.tree(self.dest)
            checked = px.verify_bundle(roots, self.dest, snapshot=pin)
            self.assertEqual(
                payload(checked),
                self.cli("verify-bundle", self.dest, selected.id, "--snapshot", pin)["result"],
            )
            self.assertEqual(checked.integrity, "verified")
            self.assertEqual(checked.measurements, "verified")
            self.assertEqual(checked.reproduction, "not_run")
            self.assertTrue(checked.supported)
            self.assertEqual(checked.entries[selected.id].readings[0].value, 30)
            self.assertEqual(self.tree(self.dest), before)
            self.assertFalse(p.root.exists())
            (self.dest / "blobs" / sibling_sha).unlink()
            failed = self.cli("verify-bundle", self.dest, selected.id, "--snapshot", pin)
            self.assertEqual((failed["operation"], failed["exit_code"]), ("verify_bundle", 5))
            with self.assertRaises(px.GateError) as err:
                px.verify_bundle(roots, self.dest, snapshot=pin)
            self.assertEqual(err.exception.result.causes[0].code, "missing_evidence")

    def test_omitting_decisions_and_using_manifest_for_trust_fail(self):
        p = self.p
        before = p.snapshot()
        p.retract(self.roster, reason="bad roster")
        pin = p.snapshot()
        roots = [self.group.id]
        p.export_evidence(roots, self.dest, snapshot=pin, self_contained=True)
        result = px.verify_bundle(roots, self.dest, snapshot=pin)
        self.assertEqual(result.support, "unsupported")
        with self.assertRaises(px.GateError) as caught:
            px.verify_bundle(roots, self.dest, snapshot=pin, require_support=True)
        self.assertEqual(caught.exception.exit_code, 3)
        with self.assertRaises(px.Error):
            px.verify_bundle([self.table.id], self.dest, snapshot=pin)
        with self.assertRaises(px.Error) as stale:
            px.verify_bundle(roots, self.dest, snapshot=before)
        self.assertEqual(stale.exception.code, "snapshot_mismatch")
        self.inventory.chmod(0o600)
        lines = self.inventory.read_bytes().splitlines(keepends=True)
        for data, code in [
            (
                b"".join(line for line in lines if b'"kind":"science_change"' not in line),
                "snapshot_mismatch",
            ),
            (lines[0] + b"".join(lines), "corrupt"),
            (b"".join(lines)[:-1], "corrupt"),
        ]:
            self.inventory.write_bytes(data)
            with self.assertRaises(px.Error) as err:
                px.verify_bundle(roots, self.dest, snapshot=pin)
            self.assertEqual(err.exception.code, code)

    def test_read_only_transfer_and_optional_files(self):
        p = self.p
        ext = p.external(
            self.table, name="source", required_for=["support"], path=self.home / "input"
        )
        pin = p.snapshot()
        roots = [self.table.id]
        self.freeze(p.root)
        p.export_evidence(roots, self.dest, snapshot=pin, self_contained=True)
        self.freeze(self.dest)
        before = self.tree(self.home)
        result = px.verify_bundle(roots, self.dest, snapshot=pin)
        self.assertIn(ext.id, result.external_not_included)
        self.assertFalse(result.supported)
        with self.assertRaises(px.GateError) as err:
            px.verify_bundle(roots, self.dest, snapshot=pin, require_support=True)
        self.assertEqual(err.exception.exit_code, 4)
        self.assertEqual(self.tree(self.home), before)

    def test_rejects_bundle_links_and_unrelated_payload(self):
        pin = self.p.snapshot()
        roots = [self.group.id]
        self.p.export_evidence(roots, self.dest, snapshot=pin, self_contained=True)
        blob = self.dest / "blobs" / self.roster.record.sha256
        for path in [blob, self.inventory, self.dest / "manifest.json", self.dest / "blobs"]:
            outside = self.home / "outside"
            path.rename(outside)
            path.symlink_to(outside)
            with self.assertRaises(px.Error):
                px.verify_bundle(roots, self.dest, snapshot=pin)
            path.unlink()
            outside.rename(path)
        (self.dest / "blobs" / ("a" * 64)).write_text("extra")
        with self.assertRaises(px.Error) as err:
            px.verify_bundle(roots, self.dest, snapshot=pin)
        self.assertEqual(err.exception.code, "export_mismatch")

    def test_staged_inputs_and_code_are_independently_required(self):
        p = self.p
        source = self.capture("separate input")
        program = self.home / "transform.py"
        program.write_text("open('out','w').write(open('in').read().upper())")
        stage = px.Stage(
            "transform",
            {
                "name": "transform",
                "argv": [sys.executable, "-I", "-S", program.name],
                "inputs": {"in": source.artifact},
                "code": [program.name],
                "outputs": ["out"],
            },
        )
        run = p.plan("Change case", scope="test", stages=[stage], cwd=self.home, jobs=1).run(
            "first"
        )
        out = run.file("transform", "out")
        pin = p.snapshot()
        sent = p.export_evidence([out], self.dest, snapshot=pin, self_contained=True)
        for sha in [
            source.record.sha256,
            sent.manifest.requests[sent.manifest.entries[out.id].original_producer.request]
            .code[0]
            .blob,
        ]:
            blob = self.dest / "blobs" / sha
            original = blob.read_bytes()
            blob.chmod(0o600)
            blob.write_bytes(b"x" * len(original))
            with self.assertRaises(px.GateError) as err:
                px.verify_bundle([out.id], self.dest, snapshot=pin)
            self.assertEqual(err.exception.result.causes[0].code, "digest_mismatch")
            blob.write_bytes(original)

    def test_native_cache_table_and_pointer(self):
        p = self.p
        number = self.capture('{"value":7}')
        task = px.Task(
            "read",
            {
                "name": "read",
                "argv": ["/bin/cp", "data", "out"],
                "inputs": {"data": number},
                "outputs": ["out"],
            },
        )
        plan = p.pool_plan(
            "Native",
            tasks=[task],
            classes=[px.WorkerClass("cpu", 1, 256)],
            allocation_limit=1,
            scope="test",
            cwd=self.home,
            policy=px.Policy(reuse={"*": {"mode": "content"}}),
        )
        plan.run("cold")
        warm = plan.run("warm")
        output = warm.file("read", "out")
        pointer = p.select(output, fields={"v": px.decimal("/value", unit="s")})
        table = p.from_runs([warm], node="read", output="out", text="table", scope="test")
        metric = p.select(table, fields={"v": px.metric("value", case=warm.id)})
        roots = [pointer.id, metric.id]
        pin = p.snapshot()
        with patch("subprocess.Popen", side_effect=AssertionError):
            checked = p.verify(warm, snapshot=pin)
            self.assertIn("cache_hits", checked.checked)
            p.export_evidence(roots, self.dest, snapshot=pin, self_contained=True)
            result = px.verify_bundle(roots, self.dest, snapshot=pin)
        for key in roots:
            self.assertEqual(result.entries[key].readings[0].value, 7)

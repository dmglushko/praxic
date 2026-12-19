"""Transactional publication and the trust boundary between local reads and handoffs."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from praxic_evidence import assessment, client
from praxic_evidence.graph import View
from praxic_evidence.handoff import rebuild
from praxic_evidence.store import Error, Store, canonical, digest
from tests.record_damage import record_db, remove_record, replace_body


class RecordTransactions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.home / "project")
        self.store.root.mkdir()
        self.store.init()

    def test_batch_checks_one_shared_parent_once_and_does_not_compute_a_pin(self):
        s = self.store
        key = s.add("note", "s", {})["id"]
        with patch.object(s, "get", wraps=s.get) as read, s.batch():
            with s.connection() as db:
                statements = []
                db.set_trace_callback(statements.append)
            for i in range(520):
                s.add("note", "s", {"n": i}, parents=[key])
            read.assert_called_once_with(key)
            self.assertFalse(any("ORDER BY" in sql.upper() for sql in statements))
        self.assertEqual(View(s).snapshot, digest(canonical(s.ids())))
        replace_body(s, key, b"changed")
        with self.assertRaises(Error) as err, s.batch():
            s.add("note", "s", {"n": 555}, parents=[key])
        self.assertEqual(err.exception.code, "corrupt")
        self.assertEqual(len(s.ids()), 521)

    def test_two_writers_deduplicate_and_publish_whole_batches(self):
        def publish(i):
            with self.store.batch():
                parent = self.store.add("note", "s", {})["id"]
                return self.store.add("note", "s", {"i": i}, parents=[parent])["id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            keys = list(pool.map(publish, [1, 2, 1, 2]))
        view = View(self.store)
        view.require_complete()
        self.assertEqual(len(view.records), 3)
        self.assertEqual(keys[:2], keys[2:])
        self.assertEqual(len(set(keys)), 2)

    def test_crashed_writer_leaves_only_the_previous_commit(self):
        s = self.store
        key = s.add("note", "s", {"text": "previous"})["id"]
        script = """
import os, sys
from praxic_evidence.store import Store
s = Store(sys.argv[1])
with s.batch(), s.connection() as db:
    db.execute("PRAGMA cache_size=2")
    for n in range(25):
        s.add("note", "s", {"n": n, "text": "a" * 8192}, parents=[sys.argv[2]])
    os._exit(23)
"""
        rc = subprocess.run([sys.executable, "-B", "-c", script, s.root, key], check=False)
        self.assertEqual(rc.returncode, 23)
        journal = s.path / "records.db-journal"
        self.assertTrue(journal.is_file())
        # A read-only reader cannot recover a hot journal. Explicit init can.
        with self.assertRaises(Error):
            s.ids()
        self.assertTrue(journal.is_file())
        s.init()
        self.assertEqual(s.ids(), [key])
        self.assertFalse(journal.exists())
        self.assertEqual(View(s).walk(key, forward=True)["records"], [key])
        s.add("note", "s", {"text": "after"}, parents=[key])
        View(s).require_complete()

    def test_verification_rederives_withdrawal_even_without_sender_indexes(self):
        p = client.open(self.store.root)
        claim = p.state("Check", "True", scope="test")
        withdrawal = p.retract(claim, reason="Reconsider")
        pin = p.snapshot()
        copy = self.home / "handoff"
        with self.assertWarns(UserWarning):
            p.pack(claim, copy, snapshot=pin)
        received = Store(copy)
        with record_db(received) as db:
            db.execute("DROP TABLE links")
            db.execute("DROP TABLE runs")
            db.execute("UPDATE records SET kind='note' WHERE id=?", (withdrawal.id,))
        original = (received.path / "records.db").read_bytes()
        result = client.open(copy).verify(claim.id, snapshot=pin, handoff=True)
        self.assertEqual(result.support, "retracted")
        destination = self.home / "trusted"
        output = subprocess.check_output(
            [
                sys.executable,
                "-B",
                "-m",
                "praxic_evidence",
                "--root",
                copy,
                "--json",
                "rebuild",
                destination,
                "--snapshot",
                pin,
            ]
        )
        self.assertEqual(json.loads(output)["records"], 2)
        trusted = client.open(destination)
        self.assertEqual(trusted.review(claim.id, snapshot=pin).support, "retracted")
        self.assertIn(withdrawal.id, trusted.trace(claim.id).records)
        self.assertEqual(original, (received.path / "records.db").read_bytes())
        self.assertEqual({p.name for p in received.path.iterdir()}, {"blobs", "records.db"})

    def test_support_gate_checks_hidden_withdrawals_without_repairing_the_store(self):
        p = client.open(self.store.root)
        claim = p.state("Check", "True", scope="test")
        withdrawal = p.retract(claim, reason="Reconsider")
        pin = p.snapshot()
        with record_db(self.store) as db:
            deleted = db.execute("DELETE FROM links WHERE kind='science_change'")
            self.assertEqual(deleted.rowcount, 1)
        before = (self.store.path / "records.db").read_bytes()
        self.assertEqual(p.snapshot(), pin)
        with self.assertRaises(client.GateError) as err:
            p.review(claim, snapshot=pin, require_support=True)
        result = err.exception.result
        self.assertEqual(
            (result.operation, result.support, result.exit_code), ("review", "retracted", 3)
        )
        self.assertIn(withdrawal.id, [c.id for b in result.blockers for c in b.get("changes", [])])
        self.assertEqual((self.store.path / "records.db").read_bytes(), before)

    def test_assessment_hashes_one_inventory_per_request(self):
        p = client.open(self.store.root)
        claim = p.state("Check", "True", scope="test")
        p.label(claim, "named")
        other = p.state("Other", "False", scope="test")
        path = self.home / "values.json"
        path.write_text('{"value":7}')
        data = p.capture(path, scope="test")
        group = p.select(data, fields={"v": client.decimal("/value", unit="ticks")})
        p.label(group, "readings")
        pin = p.snapshot()
        connect = sqlite3.connect
        statements = []

        def trace(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        def check_one_scan():
            scans = [sql for sql in statements if sql.startswith("SELECT id FROM records WHERE")]
            statements.clear()
            self.assertEqual(len(scans), 1, scans)

        with patch.object(sqlite3, "connect", trace):
            for root in (claim, "named"):
                for snapshot in (None, pin):
                    with self.subTest(root=root, snapshot=snapshot):
                        result = p.review(root, snapshot=snapshot)
                        self.assertEqual(result.snapshot, pin)
                        self.assertEqual(result.pinned, snapshot is not None)
                        self.assertNotIn("record_inventory", result.checked)
                        check_one_scan()
            for inspect in (p.review, p.verify):
                with self.subTest(operation=inspect.__name__):
                    with self.assertRaises(client.GateError) as err:
                        inspect(claim, snapshot=pin, require_support=True, also=[other])
                    self.assertEqual(err.exception.result.also[0].snapshot, pin)
                    self.assertIn("record_inventory", err.exception.result.checked)
                    self.assertIn("record_inventory", err.exception.result.also[0].checked)
                    check_one_scan()
            for inspect in (p.status, p.trace, p.impact, p.get):
                with self.subTest(operation=inspect.__name__):
                    self.assertEqual(inspect("named", snapshot=pin).id, claim.id)
                    check_one_scan()
            for root in ("readings", group.id):
                with self.subTest(selection=root):
                    self.assertEqual(p.get(root, snapshot=pin).id, group.id)
                    check_one_scan()

        p.note("Later commit")
        with self.assertRaises(Error) as err:
            p.review(claim, snapshot=pin, require_support=True)
        self.assertEqual(err.exception.code, "snapshot_mismatch")
        self.assertNotEqual(p.review(claim).snapshot, pin)

    def test_support_gate_rejects_a_commit_during_assessment(self):
        p = client.open(self.store.root)
        claim = p.state("Check", "True", scope="test")
        pin = p.snapshot()
        inspect = assessment._inspect

        def concurrent_writer(*args, **kwargs):
            result = inspect(*args, **kwargs)
            p.retract(claim, reason="Concurrent withdrawal")
            return result

        with (
            patch.object(assessment, "_inspect", concurrent_writer),
            self.assertRaises(Error) as err,
        ):
            p.review(claim, snapshot=pin, require_support=True)
        self.assertEqual(err.exception.code, "snapshot_mismatch")

    def test_full_verification_rejects_bad_unrelated_bytes_and_wrong_pins(self):
        p = client.open(self.store.root)
        claim = p.state("Check", "True", scope="test")
        old = p.snapshot()
        other = p.note("Something else")
        pin = p.snapshot()
        destination = self.home / "trusted"
        with self.assertRaises(Error) as err:
            rebuild(self.store, destination, snapshot=old)
        self.assertEqual(err.exception.code, "snapshot_mismatch")
        self.assertFalse(destination.exists())
        replace_body(self.store, other.id, b"damage")
        self.assertEqual(p.review(claim, snapshot=pin).support, "proposed")
        with self.assertRaises(Error) as err:
            p.verify(claim, snapshot=pin)
        self.assertEqual(err.exception.code, "corrupt")
        with self.assertRaises(Error):
            rebuild(self.store, destination, snapshot=pin)
        self.assertFalse(destination.exists())
        remove_record(self.store, other.id)
        with self.assertRaises(Error) as err:
            p.verify(claim, snapshot=pin)
        self.assertEqual(err.exception.code, "snapshot_mismatch")

    def test_find_rejects_an_empty_record_id(self):
        with record_db(self.store) as db:
            db.execute("INSERT INTO records (id,kind,body) VALUES ('','note',X'00')")
        with self.assertRaises(Error) as err:
            client.open(self.store.root).find()
        self.assertEqual(err.exception.code, "corrupt")

    def test_verify_rejects_replacement_immediately_after_open(self):
        s = self.store
        s.add("note", "s", {})
        pin = View(s).snapshot
        replacement = self.home / "replacement"
        replacement.write_bytes((s.path / "records.db").read_bytes())
        connect = s._connect

        def replace_on_open():
            db = connect()
            os.replace(replacement, s.path / "records.db")
            return db

        with (
            patch.object(s, "_connect", replace_on_open),
            self.assertRaises(Error) as err,
            s.verified(pin),
        ):
            pass
        self.assertEqual(err.exception.code, "snapshot_mismatch")

    def test_missing_blob_does_not_publish_a_partial_copy(self):
        p = client.open(self.store.root)
        path = self.home / "source"
        path.write_bytes(b"evidence")
        source = p.capture(path, scope="test")
        (self.store.path / "blobs" / source.record.sha256).unlink()
        destination = self.home / "trusted"
        with self.assertRaises(Error) as err:
            rebuild(self.store, destination, snapshot=p.snapshot())
        self.assertEqual(err.exception.code, "corrupt")
        self.assertFalse(destination.exists())

    def test_verify_rejects_a_concurrent_commit_replacement_or_removal(self):
        s = self.store
        s.add("note", "s", {})
        for change in ("commit", "replace", "remove"):
            with (
                self.subTest(change=change),
                self.assertRaises(Error) as err,
                s.verified(View(s).snapshot),
            ):
                if change == "replace":
                    other = self.home / "replacement"
                    other.write_bytes((s.path / "records.db").read_bytes())
                    os.replace(other, s.path / "records.db")
                elif change == "remove":
                    (s.path / "records.db").unlink()
                else:
                    Store(s.root).add("note", "s", {"text": "new"})
            self.assertEqual(err.exception.code, "snapshot_mismatch")

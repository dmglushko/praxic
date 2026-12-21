import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from praxic_evidence.store import Error, Store, canonical, digest, parse
from tests.record_damage import record_db, replace_body

EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


class CanonicalTest(unittest.TestCase):
    def test_sorted_compact_utf8(self):
        self.assertEqual(
            canonical({"b": [1, True, None], "a": "é"}), '{"a":"é","b":[1,true,null]}'.encode()
        )

    def test_rejects_unsupported_values(self):
        for value in (1.5, {"a": 0.0}, {1: "x"}, (1, 2), {"a": {1, 2}}, b"x", "\ud800"):
            with self.subTest(value=value), self.assertRaises(Error) as ctx:
                canonical(value)
            self.assertEqual(ctx.exception.code, "invalid_value")

    def test_parse_round_trip(self):
        value = {"z": [1, {"y": None}], "a": -7}
        self.assertEqual(parse(canonical(value)), value)
        self.assertEqual(parse('{"a": 1}'), {"a": 1})

    def test_parse_rejects(self):
        cases = [
            b'{"a":1,"a":2}',
            b'{"a":1.0}',
            b"1e3",
            b"NaN",
            b"[Infinity]",
            b"\xff",
            b"",
            b"{",
            b"[] []",
            "﻿{}".encode(),
        ]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(Error) as ctx:
                parse(data)
            self.assertEqual(ctx.exception.code, "invalid_json")
        with self.assertRaises(Error):
            parse(None)

    def test_digest_and_error_shape(self):
        self.assertEqual(digest(b""), EMPTY)
        error = Error("some_code", "readable message")
        self.assertIsInstance(error, ValueError)
        self.assertEqual((error.code, str(error)), ("some_code", "readable message"))
        with self.assertRaises(Error):
            digest("text")


class StoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = Store(self.root)
        self.store.init()

    def tearDown(self):
        self._tmp.cleanup()

    def code(self, call, *args, **kwargs):
        with self.assertRaises(Error) as ctx:
            call(*args, **kwargs)
        return ctx.exception.code

    def test_uninitialized_store_is_never_written(self):
        with tempfile.TemporaryDirectory() as other:
            store = Store(other)
            self.assertEqual(self.code(store.ids), "not_initialized")
            self.assertEqual(self.code(store.get, EMPTY), "not_initialized")
            self.assertEqual(self.code(store.blob, EMPTY), "not_initialized")
            self.assertEqual(self.code(store.put_blob, b"x"), "not_initialized")
            self.assertEqual(self.code(store.add, "note", "s", {}), "not_initialized")
            with self.assertRaises(Error) as ctx, store.lock("k"):
                pass
            self.assertEqual(ctx.exception.code, "not_initialized")
            self.assertEqual(os.listdir(other), [])
        self.assertEqual(self.code(Store(self.root / "missing").init), "not_found")

    def test_init_is_idempotent(self):
        self.store.init()
        self.assertEqual(
            sorted(os.listdir(self.root / ".praxic")), ["blobs", "locks", "records.db", "tmp"]
        )
        self.assertEqual(self.store.ids(), [])

    def test_reading_a_wal_database_does_not_create_sidecars(self):
        with record_db(self.store) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        before = set(self.store.path.iterdir())
        with self.assertRaises(Error):
            self.store.ids()
        self.assertEqual(set(self.store.path.iterdir()), before)

    def test_partial_evidence_is_not_a_writable_handoff(self):
        base = self.store.path
        for name in ("tmp", "locks", "blobs"):
            (base / name).rmdir()
        self.assertEqual(self.code(self.store.add, "note", "s", {}), "not_initialized")
        with self.assertRaises(Error) as ctx, self.store.lock("k"):
            pass
        self.assertEqual(ctx.exception.code, "not_initialized")
        self.assertEqual(os.listdir(base), ["records.db"])

    def test_loose_records_are_never_silently_replaced_or_mixed(self):
        project = self.root / "legacy"
        store = Store(project)
        records = store.path / "records"
        records.mkdir(parents=True)
        for name in ("blobs", "locks", "tmp"):
            (store.path / name).mkdir()
        data = canonical({"kind": "note", "schema": 1, "study": "s", "parents": []})
        original = records / f"{digest(data)}.json"
        original.write_bytes(data)
        self.assertEqual(self.code(store.init), "legacy_store")
        self.assertEqual(self.code(store.ids), "legacy_store")
        self.assertEqual(self.code(store.add, "note", "s", {}), "legacy_store")
        self.assertEqual(self.code(store.put_blob, b"new"), "legacy_store")
        with self.assertRaises(Error) as caught, store.lock("token"):
            pass
        self.assertEqual(caught.exception.code, "legacy_store")
        self.assertEqual([p for p in store.path.rglob("*") if p.is_file()], [original])
        self.assertEqual(original.read_bytes(), data)

    def test_blob_round_trip_and_corruption(self):
        blob_id = self.store.put_blob(b"hello")
        self.assertEqual(blob_id, digest(b"hello"))
        self.assertEqual(self.store.put_blob(bytearray(b"hello")), blob_id)
        self.assertEqual(self.store.blob(blob_id), b"hello")
        path = self.root / ".praxic" / "blobs" / blob_id
        os.chmod(path, 0o644)
        path.write_bytes(b"jello")
        self.assertEqual(self.code(self.store.blob, blob_id), "corrupt")
        self.assertEqual(self.code(self.store.put_blob, b"hello"), "corrupt")
        self.assertEqual(self.code(self.store.blob, digest(b"absent")), "not_found")
        self.assertEqual(self.code(self.store.blob, "ABC"), "invalid_id")
        self.assertEqual(self.code(self.store.put_blob, "text"), "invalid_value")

    def test_add_and_get(self):
        first = self.store.add("note", "s1", {"text": "a"})
        record = self.store.add(
            "claim", "s1", {"text": "b", "nested": {"k": [1]}}, parents=[first["id"], first["id"]]
        )
        expected = {
            "schema": 1,
            "kind": "claim",
            "study": "s1",
            "parents": [first["id"]],
            "text": "b",
            "nested": {"k": [1]},
        }
        record_id = record.pop("id")
        self.assertEqual(record, expected)
        self.assertEqual(record_id, digest(canonical(expected)))
        self.assertEqual(self.store.get(record_id), dict(expected, id=record_id))
        with record_db(self.store) as db:
            (stored,) = db.execute("SELECT body FROM records WHERE id = ?", (record_id,)).fetchone()
        self.assertEqual(stored, canonical(expected))
        self.assertEqual(self.store.ids(), sorted([first["id"], record_id]))
        again = self.store.add(
            "claim", "s1", {"nested": {"k": [1]}, "text": "b"}, parents=(first["id"],)
        )
        self.assertEqual(again["id"], record_id)
        self.assertEqual(len(self.store.ids()), 2)
        self.assertEqual(os.listdir(self.root / ".praxic" / "tmp"), [])

    def test_parents_sorted_and_must_exist(self):
        a = self.store.add("note", "s", {"n": 1})["id"]
        b = self.store.add("note", "s", {"n": 2})["id"]
        child = self.store.add("note", "s", {}, parents={b, a})
        self.assertEqual(child["parents"], sorted([a, b]))
        self.assertEqual(
            self.code(self.store.add, "note", "s", {}, parents=[digest(b"x")]), "missing_parent"
        )
        self.assertEqual(
            self.code(self.store.add, "note", "s", {}, parents=["nothex"]), "invalid_id"
        )
        self.assertEqual(self.code(self.store.add, "note", "s", {}, parents=a), "invalid_record")
        blob_id = self.store.put_blob(b"data")
        self.assertEqual(
            self.code(self.store.add, "note", "s", {}, parents=[blob_id]), "missing_parent"
        )

    def test_add_rejects_invalid_input(self):
        for name in ("id", "schema", "kind", "study", "parents"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.code(self.store.add, "note", "s", {name: 1}), "invalid_record"
                )
        self.assertEqual(self.code(self.store.add, "", "s", {}), "invalid_record")
        self.assertEqual(self.code(self.store.add, "note", None, {}), "invalid_record")
        self.assertEqual(self.code(self.store.add, "note", "s", []), "invalid_record")
        self.assertEqual(self.code(self.store.add, "note", "s", {"x": 0.5}), "invalid_value")
        self.assertEqual(self.store.ids(), [])

    def test_get_rejects_tampered_records(self):
        def plant(value: object | bytes) -> str:
            data = value if isinstance(value, bytes) else canonical(value)
            record_id = digest(data)
            with record_db(self.store) as db:
                db.execute(
                    "INSERT INTO records (id, kind, body) VALUES (?, 'note', ?)", (record_id, data)
                )
            return record_id

        good = {"schema": 1, "kind": "note", "study": "s", "parents": []}
        zero, one = "0" * 64, "1" * 64
        bad = [
            b'{"kind":"note", "parents":[],"schema":1,"study":"s"}',
            b'{"kind":"note","kind":"x","parents":[],"schema":1,"study":"s"}',
            b'{"kind":"note","parents":[],"schema":1.0,"study":"s"}',
            [1],
            dict(good, schema=2),
            dict(good, schema=True),
            dict(good, kind=""),
            dict(good, id=zero),
            dict(good, parents=[one, zero]),
            dict(good, parents=[zero, zero]),
            dict(good, parents="x"),
            {k: v for k, v in good.items() if k != "study"},
        ]
        for value in bad:
            with self.subTest(value=value):
                self.assertEqual(self.code(self.store.get, plant(value)), "corrupt")
        record_id = self.store.add("note", "s", {"text": "x"})["id"]
        replace_body(self.store, record_id, canonical(dict(good, text="y")))
        self.assertEqual(self.code(self.store.get, record_id), "corrupt")
        self.assertEqual(self.code(self.store.add, "note", "s", {"text": "x"}), "corrupt")
        self.assertEqual(self.code(self.store.get, digest(b"none")), "not_found")
        self.assertEqual(self.code(self.store.get, record_id.upper()), "invalid_id")

    def test_ids_ignores_unrelated_names(self):
        (self.store.path / "notes.txt").write_text("x")
        (self.store.path / f"{'a' * 64}.json").write_text("x")
        (self.store.path / "records.db.tmp").write_text("x")
        self.assertEqual(self.store.ids(), [])

    def test_symbolic_links_are_rejected(self):
        outside = self.root / "outside"
        outside.write_bytes(b"secret")
        blob_id = digest(b"secret")
        os.symlink(outside, self.root / ".praxic" / "blobs" / blob_id)
        self.assertEqual(self.code(self.store.blob, blob_id), "unsafe_path")
        self.assertEqual(self.code(self.store.put_blob, b"secret"), "unsafe_path")

        other = Path(tempfile.mkdtemp(dir=self.root))
        os.symlink(self.root / ".praxic", other / ".praxic")
        linked = Store(other)
        self.assertEqual(self.code(linked.ids), "unsafe_path")
        self.assertEqual(self.code(linked.init), "unsafe_path")

        db = self.store.path / "records.db"
        db.rename(self.root / "records-real")
        db.symlink_to(self.root / "records-real")
        self.assertEqual(self.code(self.store.ids), "unsafe_path")
        self.assertEqual(self.code(self.store.add, "note", "s", {}), "unsafe_path")
        self.assertEqual(self.code(self.store.init), "unsafe_path")

    def test_special_files_are_rejected(self):
        fifo = self.root / ".praxic" / "blobs" / digest(b"fifo")
        os.mkfifo(fifo)
        self.assertEqual(self.code(self.store.blob, fifo.name), "unsafe_path")
        db = self.store.path / "records.db"
        db.unlink()
        os.mkfifo(db)
        self.assertEqual(self.code(self.store.ids), "unsafe_path")

    def _stale_stat(self, target, count):
        real_stat = os.stat
        with tempfile.TemporaryFile(dir=self.root) as file:
            unlinked = os.fstat(file.fileno())
        self.assertEqual(unlinked.st_nlink, 0)

        def race(name, **kwargs):
            nonlocal count
            if name == target and count:
                count -= 1
                return unlinked
            return real_stat(name, **kwargs)

        return patch("os.stat", race)

    @patch("time.sleep")
    def test_journal_unlinked_during_stat(self, sleep):
        journal = self.store.path / "records.db-journal"
        with self._stale_stat(journal.name, 1):
            self.assertEqual(self.store.ids(), [])
        sleep.assert_not_called()
        with self._stale_stat(journal.name, 4):
            self.assertEqual(self.store.ids(), [])
        sleep.assert_called()
        journal.touch()
        with self._stale_stat(journal.name, 2):
            self.assertEqual(self.store.ids(), [])

    @patch("time.sleep")
    def test_journal_replacement_is_checked(self, _sleep):
        journal = self.store.path / "records.db-journal"
        outside = self.root / "outside"
        outside.write_bytes(b"untouched")
        for link in (os.symlink, os.link):
            with self.subTest(link=link.__name__), self._stale_stat(journal.name, 2):
                link(outside, journal)
                self.assertEqual(self.code(self.store.add, "note", "s", {}), "unsafe_path")
                self.assertEqual(outside.read_bytes(), b"untouched")
                journal.unlink()

    @patch("time.sleep")
    def test_persistent_zero_links_stop_before_writing(self, sleep):
        with self._stale_stat("records.db", 1):
            self.assertEqual(self.code(self.store.ids), "unsafe_path")
        sleep.assert_not_called()
        with self._stale_stat("records.db-journal", 100), self.assertRaises(Error) as ctx:
            self.store.add("note", "s", {})
        self.assertEqual(ctx.exception.code, "io_error")
        self.assertIn("records.db-journal", str(ctx.exception))
        self.assertEqual(
            [c.args[0] for c in sleep.call_args_list], [0.001, 0.002, 0.004, 0.008, 0.016]
        )
        self.assertEqual(self.store.ids(), [])

    def test_database_and_sidecars_cannot_alias_other_files(self):
        secret = self.root / "outside"
        secret.write_bytes(b"untouched")
        for suffix in ("-journal", "-wal", "-shm"):
            with self.subTest(suffix=suffix):
                link = self.store.path / ("records.db" + suffix)
                link.symlink_to(secret)
                self.assertEqual(self.code(self.store.ids), "unsafe_path")
                self.assertEqual(self.code(self.store.add, "note", "s", {}), "unsafe_path")
                self.assertEqual(secret.read_bytes(), b"untouched")
                link.unlink()
        os.link(self.store.path / "records.db", self.root / "database-alias")
        self.assertEqual(self.code(self.store.add, "note", "s", {}), "unsafe_path")

    def test_lock_excludes_and_forbids_nesting(self):
        events = []
        entered = threading.Event()

        def worker():
            with Store(self.root).lock("token"):
                events.append("worker")

        with self.store.lock("token"):
            thread = threading.Thread(target=worker)
            thread.start()
            time.sleep(0.05)
            events.append("main")
            with self.assertRaises(Error) as ctx, self.store.lock("other"):
                pass
            self.assertEqual(ctx.exception.code, "nested_lock")
        thread.join(2)
        self.assertEqual(events, ["main", "worker"])

        def other_key():
            with Store(self.root).lock("different"):
                entered.set()

        with self.store.lock("token"):
            thread = threading.Thread(target=other_key)
            thread.start()
            self.assertTrue(entered.wait(2))
            thread.join(2)
        with self.store.lock("token"):
            pass
        self.assertEqual(self.code(lambda: self.store.lock("").__enter__()), "invalid_value")


if __name__ == "__main__":
    unittest.main()

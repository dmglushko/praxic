"""Bypass normal publication to exercise damaged, temporary test stores."""

import sqlite3
from contextlib import closing


def record_db(store):
    path = (store.path / "records.db").as_uri()
    return closing(sqlite3.connect(path + "?mode=rw", uri=True, isolation_level=None))


def remove_record(store, key):
    with record_db(store) as db:
        deleted = db.execute("DELETE FROM records WHERE id = ?", (key,))
        if deleted.rowcount != 1:
            raise AssertionError(f"Expected one record at {key}")


def replace_body(store, key, data):
    with record_db(store) as db:
        changed = db.execute("UPDATE records SET body = ? WHERE id = ?", (data, key))
        if changed.rowcount != 1:
            raise AssertionError(f"Expected one record at {key}")

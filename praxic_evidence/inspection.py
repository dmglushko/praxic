"""A bounded evidence read, and explicitly resolved, action-scoped external data."""

import hashlib
import re
from collections import OrderedDict
from copy import copy
from pathlib import Path

from .graph import View
from .records import nonempty, require
from .store import Error

EXTERNAL = "external_file"
ACTIONS = {"support", "audit", "reproduce"}


class EvidenceView(View):
    """Reuse only bytes already verified in this assessment. Replay opens two views."""

    budget = 96 * 1024**2

    def __init__(self, store):
        super().__init__(store)
        self._bytes = OrderedDict()
        self._size = 0
        self.checked = set()
        self.csv_tables = OrderedDict()
        self.documents = OrderedDict()
        self.failures = {}

    def context(self):
        """Inspect contextual records without counting unrelated problems as proof failures."""
        other = copy(self)
        other.checked = set()
        other.failures = {}
        other._bytes = self._bytes.copy()
        return other

    def blob_size(self, key):
        if key in self._bytes:
            return len(self._bytes[key])
        return self.copy_blob(key, None)

    def copy_blob(self, key, destination):
        try:
            size = self.store.copy_blob(key, destination)
        except Error as exc:
            self.failures[key] = "missing" if exc.code == "not_found" else "corrupt"
            raise
        self.checked.add(key)
        return size

    def blob(self, key):
        if key in self._bytes:
            self._bytes.move_to_end(key)
            return self._bytes[key]
        try:
            data = self.store.blob(key)
        except Error as exc:
            self.failures[key] = "missing" if exc.code == "not_found" else "corrupt"
            raise
        self.checked.add(key)
        if len(data) <= self.budget:
            while self._bytes and self._size + len(data) > self.budget:
                self._size -= len(self._bytes.popitem(last=False)[1])
            self._bytes[key] = data
            self._size += len(data)
        return data


def check_external_link(row):
    """Check all the fields a review uses to identify and resolve an external file."""
    uses = row.get("required_for")
    require(
        row["parents"] == [row.get("target")]
        and nonempty(row.get("name"))
        and isinstance(row.get("sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", row["sha256"])
        and type(row.get("size")) is int
        and row["size"] >= 0
        and isinstance(uses, list)
        and all(isinstance(s, str) and s in ACTIONS for s in uses)
        and sorted(set(uses)) == uses,
        "Invalid external evidence link",
        "corrupt",
    )


def file_identity(path):
    path = Path(path)
    require(path.is_file(), f"External file unavailable: {path}", "external_unavailable")
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def check_external(view, paths):
    """Only caller-supplied paths are opened. Ignore all locator hints from the store."""
    outcomes = {}
    for key, path in paths.items():
        row = view.get(key)
        require(row["kind"] == EXTERNAL, "Expected an external file ID")
        try:
            sha, size = file_identity(path)
            outcomes[key] = (
                "verified" if (sha, size) == (row["sha256"], row["size"]) else "mismatch"
            )
        except (Error, OSError):
            outcomes[key] = "unavailable"
    return outcomes

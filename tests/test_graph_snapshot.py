"""Test live parent lookup during concurrent publication and fixed verdict inventories."""

import os
import tempfile
import unittest
from pathlib import Path

from praxic_evidence.graph import View
from praxic_evidence.store import Error, Store, canonical, digest


class PartialStore(Store):
    """A store whose listing hides chosen records, as a racing readdir can."""

    def __init__(self, root, hidden=()):
        super().__init__(root)
        self.hidden = set(hidden)
        self.listings = 0

    def ids(self):
        self.listings += 1
        return [key for key in super().ids() if key not in self.hidden]


def index(view):
    return {
        "records": list(view.records),
        "by_kind": {kind: [r["id"] for r in rows] for kind, rows in view.by_kind.items()},
        "dependencies": {k: sorted(v) for k, v in view.dependencies.items() if v},
        "consumers": {k: sorted(v) for k, v in view.consumers.items() if v},
        "verdicts": sorted(view.verdict_ids),
        "errors": sorted(view.errors),
        "inventory": view.inventory,
        "snapshot": view.snapshot,
    }


class GraphSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = PartialStore(self.root)
        self.store.init()

    def add(self, kind, name, *parents):
        return self.store.add(kind, "s", {"name": name}, parents=parents)["id"]

    def chain(self):
        """root <- left, right <- join <- leaf, plus an unrelated record."""
        root = self.add("note", "root")
        left = self.add("note", "left", root)
        right = self.add("other", "right", root)
        join = self.add("note", "join", left, right)
        leaf = self.add("other", "leaf", join)
        alone = self.add("note", "alone")
        return root, left, right, join, leaf, alone

    def verdict(self, inventory, *parents):
        inventory = sorted(inventory)
        return self.store.add(
            "verdict",
            "s",
            {"inventory": inventory, "assessment": {"snapshot": digest(canonical(inventory))}},
            parents=parents,
        )["id"]

    def path(self, key):
        return self.root / ".praxic" / "records" / f"{key}.json"

    def test_live_view_reads_multi_level_omitted_parents_once(self):
        root, left, right, join, leaf, alone = self.chain()
        complete = index(View(self.store))
        self.assertEqual(complete["inventory"], sorted([root, left, right, join, leaf, alone]))
        # The listing shows the newest record but none of its ancestry.
        self.store.hidden = {root, left, right, join}
        view = View(self.store)
        view.require_complete()
        self.assertEqual(index(view), complete)
        for rows in view.by_kind.values():
            ids = [r["id"] for r in rows]
            self.assertEqual(ids, sorted(set(ids)))
        self.assertEqual(view.walk(leaf)["records"], sorted([root, left, right, join, leaf]))

    def test_every_partial_listing_gives_the_complete_view(self):
        keys = self.chain()
        complete = index(View(self.store))
        leaf, alone = keys[4], keys[5]
        for mask in range(1 << 4):
            with self.subTest(mask=mask):
                self.store.hidden = {k for i, k in enumerate(keys[:4]) if mask >> i & 1}
                view = View(self.store)
                view.require_complete()
                self.assertEqual(index(view), complete)
        # A record no listed record cites is simply not seen.
        self.store.hidden = {alone}
        self.assertNotIn(alone, View(self.store).inventory)
        self.store.hidden = {leaf}
        self.assertNotIn(leaf, View(self.store).inventory)

    def test_omitted_verdict_parent_is_a_verdict_not_a_record(self):
        root = self.add("note", "root")
        verdict = self.verdict([root], root)
        child = self.add("note", "child", verdict)
        complete = index(View(self.store))
        self.store.hidden = {root, verdict}
        view = View(self.store)
        view.require_complete()
        self.assertEqual(index(view), complete)
        self.assertEqual(view.verdict_ids, {verdict})
        self.assertEqual(view.inventory, sorted([root, child]))

    def test_truly_missing_parent_still_fails_closed(self):
        root, left, *_ = self.chain()
        os.unlink(self.path(root))
        self.store.hidden = {left}
        view = View(self.store)
        self.assertNotIn(root, view.inventory)
        self.assertNotIn(root, view.errors)
        self.assertIn(left, view.records)
        with self.assertRaises(Error) as ctx:
            view.require_complete()
        self.assertEqual(ctx.exception.code, "corrupt")
        self.assertIn(f"cites missing {root}", str(ctx.exception))

    def test_unreadable_omitted_parent_is_an_error(self):
        root, left, *_ = self.chain()
        path = self.path(root)
        os.unlink(path)
        path.write_bytes(b'{"schema":1}')
        self.store.hidden = {root, left}
        view = View(self.store)
        self.assertIn(root, view.errors)
        self.assertIn(root, view.inventory)
        self.assertIn(left, view.records)
        with self.assertRaises(Error) as ctx:
            view.require_complete()
        self.assertEqual(ctx.exception.code, "corrupt")
        self.assertIn("Unreadable records", str(ctx.exception))
        with self.assertRaises(Error):
            view.get(root)

    def test_listed_but_vanished_record_is_still_unreadable(self):
        root = self.add("note", "root")

        class Ghost(PartialStore):
            def ids(self):
                return sorted([*super().ids(), "f" * 64])

        view = View(Ghost(self.root))
        self.assertIn("f" * 64, view.errors)
        self.assertIn(root, view.records)

    def test_pinned_view_reads_exactly_its_inventory(self):
        root, left, right, join, leaf, alone = self.chain()
        # A verdict that deliberately lists only part of the ancestry.
        verdict = self.verdict([leaf, alone], leaf)
        later = self.add("note", "later", leaf)
        self.store.hidden = {root, left, right, join, leaf, alone, later}
        before = self.store.listings
        pinned = View(self.store, at=verdict)
        self.assertEqual(self.store.listings, before)
        self.assertEqual(pinned.inventory, sorted([leaf, alone]))
        self.assertEqual(list(pinned.records), sorted([leaf, alone]))
        self.assertEqual(pinned.snapshot, digest(canonical(sorted([leaf, alone]))))
        self.assertEqual(pinned.verdict_ids, set())
        self.assertNotIn(later, pinned.records)
        with self.assertRaises(Error) as ctx:
            pinned.require_complete()
        self.assertIn(f"cites missing {join}", str(ctx.exception))
        with self.assertRaises(Error) as ctx:
            pinned.get(join)
        self.assertEqual(ctx.exception.code, "not_found")

    def test_pinned_view_matches_the_view_it_recorded(self):
        root, _, _, join, leaf, _ = self.chain()
        self.store.hidden = {root, join}
        live = View(self.store)
        verdict = self.verdict(live.inventory)
        self.add("note", "later", leaf)
        pinned = View(self.store, at=verdict)
        self.assertEqual(pinned.snapshot, live.snapshot)
        self.assertEqual(index(pinned), index(live))
        pinned.require_complete()

    def test_pinned_missing_member_stays_unreadable(self):
        root, left, *_ = self.chain()
        verdict = self.verdict([root, left])
        os.unlink(self.path(root))
        pinned = View(self.store, at=verdict)
        self.assertIn(root, pinned.errors)
        self.assertEqual(pinned.inventory, sorted([root, left]))
        with self.assertRaises(Error) as ctx:
            pinned.require_complete()
        self.assertIn("Unreadable records", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

"""Fixed graph views across transactions, damaged records and archived verdicts."""

import tempfile
import unittest
from pathlib import Path

from praxic_evidence.graph import View
from praxic_evidence.science import Science
from praxic_evidence.store import Error, Store, canonical, digest
from tests.record_damage import remove_record, replace_body


class GraphSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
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

    def test_batch_is_visible_as_one_complete_graph(self):
        peer = Store(self.root)
        with self.store.batch():
            root, left, right, join, leaf, alone = self.chain()
            self.assertEqual(self.store.get(leaf)["parents"], [join])
            during = View(peer)
            self.assertEqual(during.inventory, [])
        self.assertEqual(during.by_kind["note"], [])
        self.assertNotIn(leaf, during.records)
        view = View(peer)
        view.require_complete()
        self.assertEqual(view.inventory, sorted([root, left, right, join, leaf, alone]))
        self.assertEqual(view.snapshot, digest(canonical(view.inventory)))
        self.assertEqual(view.walk(leaf)["records"], sorted([root, left, right, join, leaf]))
        self.assertEqual(view.walk(root, forward=True)["records"], view.walk(leaf)["records"])
        self.assertEqual([r["id"] for r in view.by_kind["note"]], sorted([root, left, join, alone]))

    def test_late_annotations_are_absent_even_on_first_lookup(self):
        peer = Science(self.root)
        root = peer.hypothesis("Proposed", "True", scope="test")
        before = View(self.store)
        objection = peer.object(root, reason="Recheck")
        between = View(self.store)
        resolution = peer.resolve(objection, reason="Checked")
        after = View(self.store)
        for view, expected in (
            (before, [root]),
            (between, [root, objection]),
            (after, [root, objection, resolution]),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(view.snapshot, digest(canonical(sorted(expected))))
                self.assertEqual(view.walk(root)["records"], sorted(expected))
                self.assertEqual(list(view.records), sorted(expected))
        self.assertEqual(before.disputes(root), [])
        self.assertEqual(between.disputes(root)[0]["resolutions"], [])
        self.assertEqual(after.disputes(root)[0]["resolutions"], [resolution])

    def test_late_consumers_are_absent_even_on_first_lookup(self):
        parent = self.add("note", "parent")
        before = View(self.store)
        child = self.add("other", "child", parent)
        self.assertEqual(before.walk(parent, forward=True)["records"], [parent])
        self.assertEqual(before.related("other", parent), [])
        self.assertEqual(
            View(self.store).walk(parent, forward=True)["records"], sorted([parent, child])
        )

    def test_inventory_scan_releases_the_reader_between_pages(self):
        with self.store.batch():
            keys = sorted(self.add("note", str(n)) for n in range(300))
        view = View(self.store)
        scan = view.records.scan()
        first = next(scan)
        self.add("note", "later")
        self.assertEqual([first["id"], *(row["id"] for row in scan)], keys)
        self.assertFalse(view.records.loaded)

    def test_archived_verdict_does_not_change_pin_but_satisfies_parent(self):
        root = self.add("note", "root")
        pin = View(self.store).snapshot
        verdict = self.store.add(
            "verdict", "s", {"inventory": [root], "assessment": {"snapshot": pin}}, parents=[root]
        )["id"]
        self.assertEqual(View(self.store).snapshot, pin)
        child = self.add("note", "child", verdict)
        view = View(self.store)
        view.require_complete()
        self.assertNotIn(verdict, view.records)
        self.assertEqual(view.inventory, sorted([root, child]))
        self.assertEqual(view.archived["records"], {"verdict": 1})
        self.assertEqual(self.store.get(verdict)["kind"], "verdict")

    def test_missing_parent_still_fails_closed(self):
        root, *_ = self.chain()
        remove_record(self.store, root)
        with self.assertRaises(Error) as caught:
            View(self.store).require_complete()
        self.assertEqual(caught.exception.code, "corrupt")

    def test_unreadable_parent_rejected_when_read(self):
        root, left, *_ = self.chain()
        replace_body(self.store, root, b'{"schema":1}')
        with self.assertRaises(Error) as caught:
            View(self.store).walk(left)
        self.assertEqual(caught.exception.code, "corrupt")


if __name__ == "__main__":
    unittest.main()

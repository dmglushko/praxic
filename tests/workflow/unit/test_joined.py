"""What crosses pool and study boundaries."""

import tempfile
from pathlib import Path

from praxic import Error, open_study, text
from tests.workflow.unit.test_supplies import QueueCase


class Together(QueueCase):
    def test_disputed_supplier_cannot_hold_back_or_end_the_waiting_job(self):
        s = self.study
        supplier = s.submit("mesh")["pool"]
        waiting = s.submit("solve")["pool"]
        self.upper("mesh", "another")
        queue = self.home / "queue"
        queue.write_text("1 PENDING somebody-else\n")
        s.collect(supplier)
        self.assertEqual(s.batches.state.active()[supplier].outcomes["disputes"], {"1": "somebody-else"})
        preview = s.submit("another", dry_run=True)
        self.assertFalse(any("dependency" in arg for arg in preview["requests"][0]["sbatch"]))
        # An outage followed by a stale matching accounting record cannot establish an end.
        with self.assertRaisesRegex(Error, "somebody-else"):
            s.submit("another")
        self.script("squeue", "exit 1")
        self.script("sacct", f"echo '1|praxic-{supplier}|FAILED'")
        with self.assertRaisesRegex(Error, "squeue"):
            s.collect(supplier)
        self.assertIn("Waiting for make-mesh", s.show("solve")["pending"]["waiting"])
        self.work(supplier)
        self.work(waiting)
        self.script("squeue", "")
        self.assertEqual(s.collect(waiting)[waiting]["ran"], ["make-solve"])
        self.assertEqual(s.read("solve"), b"MESH 1\n")

    def test_import_of_a_part_tells_the_reader_what_was_waiting(self):
        s = self.study
        supplier = s.submit("mesh")["pool"]
        waiting = s.submit("solve")["pool"]
        away = Path(self.enterContext(tempfile.TemporaryDirectory()))
        report = s.extract(away / "part", ["solve"])
        with open_study(away / "mine", create=True) as mine:
            brought = mine.import_study(away / "part", "there")
            for command, answer in (("extract", report), ("import", brought)):
                entry = answer["part"]["unfinished"]["make-solve"]
                self.assertEqual(entry["batch"], waiting)
                self.assertIn(supplier, entry["waiting"])
                self.assertIn("Waiting for make-mesh", text.render(command, answer))
            self.assertFalse(mine.batches.active())
            self.assertEqual(mine.run("there/solve")["ran"], ["there/make-mesh", "there/make-solve"])

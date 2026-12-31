"""What crosses pool and study boundaries."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from praxic import Error, open_study, text
from praxic.graph.records import VERSION
from praxic.workflow import machines
from tests.helpers import downgrade
from tests.workflow.unit.test_machines import DELAYED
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
        self.assertEqual(self.answer(waiting, machines.poll), {})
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

    def install(self):
        installed = self.root / "machines"
        installed.mkdir()
        (installed / "lab.py").write_text(DELAYED)
        (installed / "listing").touch()
        (installed / "reply").write_text("1")
        self.enterContext(patch.dict(os.environ, PRAXIC_MACHINES=str(installed)))
        return installed

    def test_upgraded_study_waits_across_machines_and_hands_over_the_result(self):
        s, installed = self.study, self.install()
        downgrade(s, 9)
        with open_study(s.root, read_only=True) as reader:
            self.assertEqual(reader.read("size"), b"1")
            self.assertEqual(reader.records.version, 9)
        s.tag("later", "solve", hide=True)
        self.assertEqual(s.records.version, VERSION)
        supplier = s.submit("mesh")["pool"]
        # Both machines issue ticket 1. Only the original queue can say what happened to the mesh.
        preview = s.submit(machine="lab", select="later", dry_run=True)
        self.assertEqual(preview["awaits"], {"make-mesh": supplier})
        self.assertNotIn("dependency", str(preview["requests"]))
        self.assertFalse((installed / "calls").exists())
        sent = s.submit(machine="lab", select="later")
        child = sent["pool"]
        self.assertEqual(sent["jobs"], ["1"])
        (installed / "listing").write_text(f"praxic-{child} 1 up")
        self.assertNotIn("dependency", str(s.submit("plot", dry_run=True)["requests"]))
        self.assertEqual(s.submit(select="later", machine="lab", dry_run=True)["elsewhere"], {"make-mesh": supplier, "make-solve": child})
        away = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with open_study(away / "mine", create=True) as mine:
            report = s.extract(away / "before", select="later")
            first = mine.import_study(away / "before", "copy")
            self.assertEqual(report["part"], first["part"])
            work = first["part"]["unfinished"]
            self.assertEqual(work["make-mesh"]["machine"], {"name": "slurm"})
            self.assertEqual(work["make-solve"]["machine"], sent["machine"])
            self.assertIn(supplier, work["make-solve"]["waiting"])
            self.assertFalse(mine.batches.active())
            self.assertIn("copy/later", mine.tags())

            # The worker is already running on the adapter while the mesh is still in the queue.
            batch = s.batches.path(child)
            worker = self.worker(batch, "--slot", "0", "--cores", "1", "--walltime", "20")
            self.addCleanup(worker.wait)
            self.addCleanup(worker.kill)
            self.wait_for(lambda: list((batch / "workers").iterdir()))
            self.assertIsNone(worker.poll())
            self.work(supplier, slot=0)
            self.assertEqual(worker.wait(15), 0)
            (installed / "listing").write_text(f"praxic-{child} 1 down")
            self.gone("1", state="COMPLETED")
            self.assertTrue(s.collect(child)[child]["succeeded"])
            s.collect(supplier)
            s.extract(away / "after", select="later")
            mine.import_study(away / "after", "copy")
            self.assertEqual(mine.read("copy/solve"), b"MESH 1\n")
            for name in ("mesh", "solve"):
                run = mine.show("copy/" + name)["run"]
                self.assertEqual(run["machine"], s.show(name)["run"]["machine"])
                self.assertEqual(run["pool"], supplier if name == "mesh" else child)
                self.assertTrue((mine.root / run["log"]).is_file())

    def test_an_adapter_supplier_with_a_disputed_ticket_cannot_end_a_slurm_wait(self):
        s, installed = self.study, self.install()
        supplier = s.submit("mesh", machine="lab")["pool"]
        listing = installed / "listing"
        listing.write_text(f"praxic-{supplier} 1 up")
        waiting = s.submit("solve")["pool"]
        self.assertNotIn("dependency", str(self.args(1)))
        listing.write_text("office 1 down")
        self.assertEqual(self.answer(waiting, machines.poll), {})
        self.assertTrue(s.collect(supplier)[supplier]["running"])
        self.assertEqual(s.batches.state.active()[supplier].outcomes["disputes"], {"1": "office"})
        listing.write_text("")
        self.assertEqual(self.answer(waiting, machines.poll), {})
        listing.write_text(f"praxic-{supplier} 1 down")
        self.assertFalse(s.collect(supplier)[supplier]["running"])
        self.assertTrue(self.answer(waiting, machines.poll))

    def test_the_adapter_prototypes_format_12_is_not_the_tag_format(self):
        s = self.study
        downgrade(s, 11)
        s.records.db.execute("ALTER TABLE pool ADD COLUMN machine TEXT")
        s.records.db.execute("PRAGMA user_version = 12")
        with self.assertRaisesRegex(Error, "machine adapter prototype"):
            open_study(s.root)
        self.assertEqual(s.records.version, 12)

    def test_an_installed_slurm_adapter_holds_jobs_only_on_its_own_queue(self):
        installed = self.install()
        (installed / "site.py").write_text("from praxic.workflow.delftblue import Adapter\n")
        self.study.submit("mesh", machine="site")
        preview = self.study.submit("solve", machine="site", dry_run=True)
        self.assertIn("--dependency=afterany:1", preview["requests"][0]["sbatch"])
        self.assertNotIn("dependency", str(self.study.submit("solve", dry_run=True)["requests"]))
        self.study.submit("solve", machine="site")
        self.assertIn("--dependency=afterany:1", self.args(2))

    def test_older_studies_keep_tags_and_imports_and_refuse_outstanding_work(self):
        away = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.study.tag("source", "size")
        for version in (10, 11, 12, 13):
            with self.subTest(version=version), open_study(away / str(version), create=True) as s:
                s.import_study(self.root, "base")
                downgrade(s, version)
                if version >= 11:
                    s.records.db.execute("INSERT INTO pool (name, archived) VALUES ('old', 1)")
                    with self.assertRaisesRegex(Error, "version that submitted"):
                        s.value("extra", 1)
                    self.assertEqual(s.records.version, version)
                    s.records.db.execute("DELETE FROM pool WHERE name='old'")
                with open_study(s.root, read_only=True) as reader:
                    self.assertEqual(bool(reader.tags()), version >= 12)
                    self.assertEqual(bool(reader.records.imported()), version >= 13)
                s.value("extra", 1)
                self.assertEqual(s.records.version, VERSION)
                self.assertEqual(bool(s.records.imported()), version >= 13)
                self.assertEqual(s.read("base/size"), b"1")
                s.import_study(self.root, "base")
                self.assertIn("base/source", s.tags())

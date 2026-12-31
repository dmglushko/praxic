"""What crosses pool and study boundaries."""

import errno
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from praxic import Error, open_study, text
from praxic.graph.records import VERSION
from praxic.unattended import Follower
from praxic.workflow import machines
from tests.helpers import downgrade
from tests.machines import on
from tests.unit.test_decisions import DecisionCase, step
from tests.workflow.unit.test_machines import DELAYED
from tests.workflow.unit.test_supplies import QueueCase


class Installed(QueueCase):
    def install(self):
        installed = self.root / "machines"
        installed.mkdir()
        (installed / "lab.py").write_text(DELAYED)
        (installed / "listing").touch()
        (installed / "reply").write_text("1")
        self.enterContext(patch.dict(os.environ, PRAXIC_MACHINES=str(installed)))
        return installed


class Together(Installed):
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

    def test_a_poll_before_the_claim_cannot_clear_a_dispute_that_another_machine_saw_later(self):
        s, installed = self.study, self.install()
        pool = s.submit("mesh", machine="lab")["pool"]
        listing, lock = installed / "listing", s.batches.lock
        listing.write_text(f"praxic-{pool} 1 down")

        def meanwhile(**options):
            listing.write_text("someone-else 1 up")
            with on("other"), open_study(self.root) as other:
                self.assertTrue(other.collect(pool)[pool]["running"])
                self.assertEqual(other.batches.state.active()[pool].outcomes["disputes"], {"1": "someone-else"})
            listing.write_text("")  # The next poll cannot settle the dispute.
            return lock(**options)

        with patch.object(s.batches, "lock", meanwhile), on("first"):
            self.assertTrue(s.collect(pool)[pool]["running"])
        self.assertEqual(s.batches.state.active()[pool].outcomes["disputes"], {"1": "someone-else"})
        self.assertFalse((s.batches.path(pool) / "started-0").exists())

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

    def collect_with_unreachable_supplier(self):
        s, installed = self.study, self.install()
        supplier = s.submit("mesh", machine="lab")["pool"]
        (installed / "listing").write_text(f"praxic-{supplier} 1 up")
        child = s.submit("solve")["pool"]
        self.work(supplier, slot=0)
        self.work(child, slot=0)
        self.gone("1", state="COMPLETED")
        (installed / "lab.py").unlink()
        client = self.start("collect")
        _, err = client.communicate(timeout=15)
        self.assertEqual(client.returncode, 2, err)
        self.assertIn(supplier, err)
        self.assertTrue((s.home / "history" / child).is_dir())
        self.assertEqual(s.batches.active(), [s.batches.path(supplier)])
        return supplier, installed

    def test_collect_imports_the_input_even_when_its_machine_cannot_be_reached(self):
        supplier, installed = self.collect_with_unreachable_supplier()
        self.assertEqual(self.states("mesh", "solve"), {"mesh": "current", "solve": "current"})
        self.assertEqual(self.study.read("solve"), b"MESH 1\n")
        (installed / "lab.py").write_text(DELAYED)
        (installed / "listing").write_text(f"praxic-{supplier} 1 down")
        self.assertTrue(self.study.collect()[supplier]["succeeded"])
        self.assertFalse(self.study.run("solve")["ran"])

    def test_setting_aside_the_unreachable_supplier_keeps_what_collect_imported(self):
        supplier, _ = self.collect_with_unreachable_supplier()
        self.study.collect(supplier, set_aside=True)
        self.assertEqual(self.states("mesh", "solve"), {"mesh": "current", "solve": "current"})
        self.assertFalse(self.study.run("solve")["ran"])

    def test_missing_supplier_manifest_holds_the_dependent_result_for_retry(self):
        s = self.study
        s.use("mesh", name="make-other", inputs={"n": 7}, outputs={"o": "other"})
        supplier, child, side = [s.submit(target)["pool"] for target in ("mesh", "solve", "other")]
        for batch in (supplier, child, side):
            self.work(batch, slot=0)
        self.gone("1", "2", "3", state="COMPLETED")
        manifest = s.batches.path(supplier) / "manifest.json"
        saved = manifest.rename(self.root / "saved")
        for name in (child, None):
            with self.subTest(name=name), self.assertRaisesRegex(Error, f"{child}.*{supplier}"):
                s.collect(name)
        self.assertIsNone(s.run_of("solve"))
        self.assertTrue((s.home / "history" / side).is_dir())
        self.assertTrue(s.batches.path(child).is_dir())
        saved.rename(manifest)
        self.assertTrue(s.collect(child)[child]["succeeded"])
        self.assertEqual(self.states("mesh", "solve"), {"mesh": "current", "solve": "current"})

    def test_an_input_publication_lost_after_use_can_be_restored_before_collection(self):
        s = self.study
        supplier, child = [s.submit(target)["pool"] for target in ("mesh", "solve")]
        for batch in (supplier, child):
            self.work(batch, slot=0)
        self.gone("1", "2", state="COMPLETED")
        result = s.batches.path(supplier) / "results/0"
        saved = result.rename(self.root / "saved")
        for damage in ("missing", "damaged"):
            if damage == "damaged":
                result.write_text("{")
            for name in (child, None):
                with self.subTest(damage=damage, name=name), self.assertRaisesRegex(Error, f"{child}.*{supplier}"):
                    s.collect(name)
            self.assertIsNone(s.run_of("solve"))
            self.assertCountEqual([p.name for p in s.batches.active()], [supplier, child])
        saved.replace(result)
        self.assertTrue(s.collect()[child]["succeeded"])
        self.assertEqual(self.states("mesh", "solve"), {"mesh": "current", "solve": "current"})
        self.assertFalse(s.run("solve")["ran"])

    def test_slurm_with_no_export_can_check_a_supplier_on_an_installed_machine(self):
        s, installed = self.study, self.install()
        supplier = s.submit("mesh", machine="lab")["pool"]
        (installed / "listing").write_text(f"praxic-{supplier} 1 up")
        child = s.submit("solve", extra=["--export=NONE"])["pool"]
        self.assertIn("--export=NONE", self.args(1))
        (installed / "listing").write_text(f"praxic-{supplier} 1 down")
        # No worker ever started for the mesh. Only the adapter knows that its job ended.
        subprocess.run([s.batches.path(child) / "job.sh"], check=True, timeout=15,
                       env={"HOME": str(self.root), "PATH": os.environ["PATH"]})
        self.assertEqual(self.log(child).made["data mesh"]["status"], "unfinished")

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

    def test_an_import_rechecks_copies_after_a_concurrent_clean_and_briefly_stale_reads(self):
        s = self.study
        s.run("mesh")
        with open_study(self.root / "mine", create=True) as mine:
            key = mine.blobs.put(s.read("mesh"))
            lock, put = mine._batch_lock, mine.blobs.put_file
            tried = []

            def race():
                with on("other"), open_study(mine.root) as other:
                    other.clean()
                self.assertFalse(mine.blobs.has(key))
                return lock()

            def stale(path, expected):
                if expected == key:
                    tried.append(path)
                    if len(tried) == 1:
                        raise OSError(errno.ESTALE, "stale")
                    if len(tried) == 2:
                        return "wrong"
                return put(path, expected)

            with patch.object(mine, "_batch_lock", race), patch.object(mine.blobs, "put_file", stale):
                mine.import_study(self.root, "sent")
            self.assertEqual(len(tried), 3)
            self.assertEqual(mine.read("sent/mesh"), b"mesh 1\n")

    def test_a_recovered_ticket_is_saved_once_when_an_editor_writes_first(self):
        s = self.study
        self.script("sbatch", "exit 1")
        with self.assertRaisesRegex(Error, "uncertain"):
            s.submit("mesh")
        pool, = s.status()["running"]
        self.script("squeue", f"echo 48 RUNNING praxic-{pool}")
        add, raced = s.records.files.add, []

        def compete(number, change, **options):
            if not raced and any("UPDATE pool SET jobs" in sql for sql, args in change["sql"]):
                raced.append(number)
                with on("writer"), open_study(self.root) as other:
                    other.tag("check", "mesh")
            return add(number, change, **options)

        with patch.object(s.records.files, "add", compete), on("reader"):
            self.assertEqual(s.collect(pool)[pool]["job_ids"], ["48"])
        self.assertTrue(raced)
        self.assertIn("check", s.tags())
        self.assertEqual(s.batches.state.active()[pool].jobs, ["48"])

    def test_the_adapter_prototypes_format_12_is_not_the_tag_format(self):
        s = self.study
        downgrade(s, 11)
        with sqlite3.connect(s.home / "study.db") as db:
            db.execute("ALTER TABLE pool ADD COLUMN machine TEXT")
            db.execute("PRAGMA user_version = 12")
        with self.assertRaisesRegex(Error, "machine adapter prototype"):
            open_study(s.root)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
        db.close()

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
        for version in (10, 11, 12, 13, 14, 15):
            with self.subTest(version=version), open_study(away / str(version), create=True) as s:
                s.import_study(self.root, "base")
                downgrade(s, version)
                if version >= 11:
                    with sqlite3.connect(s.home / "study.db") as db:
                        db.execute("INSERT INTO pool (name, archived) VALUES ('old', 1)")
                    with self.assertRaisesRegex(Error, "version that submitted"):
                        s.value("extra", 1)
                    self.assertEqual(s.records.version, version)
                    with db:
                        db.execute("DELETE FROM pool WHERE name='old'")
                    db.close()
                with open_study(s.root, read_only=True) as reader:
                    self.assertEqual(bool(reader.tags()), version >= 12)
                    self.assertEqual(bool(reader.records.imported()), version >= 13)
                s.value("extra", 1)
                self.assertEqual(s.records.version, VERSION)
                self.assertEqual(bool(s.records.imported()), version >= 13)
                self.assertEqual(s.read("base/size"), b"1")
                s.import_study(self.root, "base")
                self.assertIn("base/source", s.tags())


class Decisions(DecisionCase, Installed):
    """The same decisions meet local workers, submitted pools and a handover."""

    def test_a_step_keeps_the_shared_failure_after_the_owner_changes_or_goes(self):
        s = self.study
        s.template("bad", ["sh", "-c", "cat {x:path} > {o}; exit 17"], outputs=["o"])
        for name in ("a", "b"):
            s.use("bad", name=name, inputs={"x": "one"}, outputs={"o": name + ".out"})
        self.copy("below", "b.out")
        self.assertIn("a", s.run("below", "a")["failed"])
        s.value("two", 2)
        s.use("bad", name="a", inputs={"x": "two"}, outputs={"o": "a.out"})
        for change in ("changed", "removed"):
            if change == "removed":
                s.remove("a", cascade=True)
            with self.subTest(change=change):
                failure = s.check("b.out")["failures"]["b"]
                self.assertIn("17", failure["error"])
                self.assertTrue((s.root / failure["logs"][0]).is_file())
                check = s.check("b.out", "below")
                self.assertEqual(check["problems"]["b.out"]["state"], "failed")
                self.assertEqual(check["blocked"]["below"]["blocked_by"], "b")

    def test_a_part_keeps_earlier_choices_and_their_failures_inside_the_prefix(self):
        s = self.study
        s.template("say", "cp {x:path} {next}", outputs=["next"], chooses="next", limit=7)
        s.template("bad", ["sh", "-c", "cat {x:path} > {o}; exit 17"], outputs=["o"])
        self.decide("pick", step("a", x=1), step("b", x=2, use="bad"))
        s.run("pick")
        self.says("pick", step("b", x=2, use="bad"))
        s.run("pick")
        s.extract("part", ["b.out"])
        with open_study(self.root / "mine", create=True) as mine:
            mine.value("a.out", 99)
            mine.import_study(self.root / "part", "there")
            self.assertEqual(mine.show("there/a.out")["state"], "no longer chosen")
            self.assertEqual(mine.show("there/b.out")["chosen_by"], "there/pick.next")
            self.assertEqual(mine.template_spec("there/say")["limit"], 7)
            report = mine.follow("there/pick")
            self.assertEqual(report["pools"], [])
            self.assertIn("17", report["failed"]["there/b"]["error"])
            mine.template("there/say", "cp {x:path} {next}", outputs=["next"])
            mine.template("there/say", "cp {x:path} {next}", outputs=["next"], chooses="next")
            mine.value("there/pick-steps", [step("a", x=3)])
            self.assertTrue(mine.run("there/pick")["succeeded"])
            self.assertEqual(mine.read("there/a.out"), b"3")
            self.assertEqual(mine.read("a.out"), b"99")
            self.assertEqual(mine.show("there/b.out")["state"], "no longer chosen")

    def test_a_part_remembers_the_limits_of_an_earlier_attempt(self):
        def declare(study, template, seconds):
            study.template(template, ["sh", "-c", "cat {x:path} > {o}; exit 17"], outputs=["o"],
                           resources={"seconds": seconds})

        s = self.study
        declare(s, "bad", 10)
        s.use("bad", name="a", inputs={"x": "one"}, outputs={"o": "answer"})
        self.assertIn("a", s.run("a")["failed"])
        declare(s, "bad", 20)
        s.extract("part", ["answer"])
        with open_study(self.root / "mine", create=True) as mine:
            mine.import_study(self.root / "part", "there")
            self.assertNotIn("last_failure", mine.show("there/answer"))
            declare(mine, "there/bad", 10)
            report = mine.follow("there/a")
            self.assertEqual(report["pools"], [])
            self.assertIn("17", report["failed"]["there/a"]["error"])

    def test_a_new_choice_there_reaches_the_imported_steps_only(self):
        s = self.study
        self.decide("pick", step("a", "one"))
        s.run("pick")
        with open_study(self.root / "mine", create=True) as mine:
            mine.value("b.out", "local")
            mine.import_study(self.root, "up")
            self.says("pick", step("b", "one"))
            s.run("pick")
            mine.import_study(self.root, "up")
            self.assertEqual(mine.show("up/a.out")["state"], "no longer chosen")
            self.assertEqual(mine.read("up/b.out"), b"1")
            self.assertEqual(mine.read("b.out"), b"local")
            self.assertEqual(mine.show("up/pick.next")["chose"], ["up/b"])

    def test_follow_on_an_installed_machine_waits_for_an_existing_chain(self):
        s, installed = self.study, self.install()
        self.decide("pick", step("a", "solve"))
        s.tag("later", "pick.next", hide=True)
        first, second = [s.submit(target)["pool"] for target in ("mesh", "solve")]
        listing, looks = installed / "listing", []
        launch = Follower._launch

        def next_job(follower):
            launch(follower)
            looks.append(1)
            self.assertLess(len(looks), 8)
            if len(looks) == 1:
                self.work(first)
                self.gone("1", state="COMPLETED")
            elif len(looks) == 2:
                self.work(second)
                self.gone("2", state="COMPLETED")
            if follower._own():
                pool, = follower._own()
                self.work(pool, slot=0)
                listing.write_text(f"praxic-{pool} {(installed / 'reply').read_text()} down")
                (installed / "reply").write_text(str(len(looks) + 1))

        with patch.object(Follower, "_launch", next_job):
            result = s.follow(machine="lab", select="later", idle_seconds=0, every=0.01)
        self.assertTrue(result["succeeded"], result)
        self.assertEqual(result["selected"], 1)
        self.assertEqual(s.read("a.out"), b"MESH 1\n")
        self.assertEqual(len((installed / "calls").read_text().splitlines()), 2)
        self.assertCountEqual(result["ran"], ["make-mesh", "make-solve", "pick", "a"])

    def test_a_rejected_step_never_reappears_when_another_machine_replays_the_changes(self):
        s = self.study
        self.decide("pick", step("first", x=1), step("wrong", x=2, use="unknown"))
        with open_study(self.root) as other:
            self.assertFalse(s.run("pick")["succeeded"])
            with on("other"):
                self.assertNotIn("first.out", other.names())
                self.assertNotIn("first", other.records.ops)
                self.assertEqual(other.show("pick.next")["state"], "not followed")
                other.tag("repair", "pick.next")
            self.says("pick", step("first", x=3))
            self.assertTrue(s.run(select="repair")["succeeded"])
            self.assertEqual(other.read("first.out"), b"3")

    def test_an_import_rechecks_local_edits_when_someone_else_publishes_first(self):
        s = self.study
        self.decide("pick", step("a", "one"))
        s.tag("later", "pick.next", hide=True)
        s.run("pick")
        part = self.root / "part"
        s.extract(part, ["a.out"])
        with open_study(self.root / "mine", create=True) as mine, open_study(mine.root) as other:
            add, raced = mine.records.files.add, []

            def compete(number, change, **options):
                if not raced and any("INTO imported" in sql for sql, args in change["sql"]):
                    raced.append(number)
                    with on("writer"):
                        other.value("private", 7)
                        other.tag("keep", "private")
                return add(number, change, **options)

            with patch.object(mine.records.files, "add", compete), on("reader"):
                mine.import_study(part, "sent")
            self.assertTrue(raced)
            self.assertEqual(other.read("sent/a.out"), b"1")
            self.assertEqual(mine.read("private"), b"7")
            self.assertTrue({"sent/later", "keep"} <= other.tags().keys())
            self.assertTrue(other.records.imported())

    def test_two_followers_take_turns_with_an_editor_and_submit_each_step_once(self):
        s, launch, turns = self.study, Follower._launch, []
        self.decide("pick", step("a", "one"))
        s.tag("later", "pick.next")
        (self.home / "queue").touch()
        with open_study(self.root) as other:
            def interleave(follower):
                launch(follower)
                turns.append(follower.study)
                self.assertLess(len(turns), 10)
                if len(turns) == 1:
                    with on("second"):
                        other.tag("checked", "one")
                        self.assertTrue(other.follow(select="later", every=0.01, idle_seconds=0)["succeeded"])
                elif follower.study is other:
                    for pool in follower._own():
                        job, = other.batches.state.active()[pool].jobs
                        self.work(pool, slot=0)
                        self.gone(job, state="COMPLETED")

            with patch.object(Follower, "_launch", interleave), on("first"):
                self.assertTrue(s.follow(select="later", idle_seconds=0, every=0.01)["succeeded"])
        self.assertIn("checked", s.tags())
        self.assertEqual(len(list(self.home.glob("*.args"))), 2)
        self.assertEqual(s.read("a.out"), b"1")

    def test_a_follower_that_loses_its_claim_cannot_reserve_or_submit_the_job(self):
        s = self.study
        self.decide("pick", step("a", "one"))
        s.tag("later", "pick.next")
        register = s.batches.register
        (self.home / "queue").touch()

        def overtake(*args, **options):
            with on("second"), open_study(self.root) as other:
                other.take_over(other.batches.state.claim()["id"])
                other.tag("peer", "pick.next")
            return register(*args, **options)

        with patch.object(s.batches, "register", overtake), on("first"), patch("praxic.unattended.PATIENCE", 0):
            with self.assertRaisesRegex(Error, "took over"):
                s.follow(select="later", idle_seconds=0, every=0.01)
        self.assertIn("peer", s.tags())
        self.assertFalse(s.batches.active())
        self.assertFalse(list(self.home.glob("*.args")))
        self.assertTrue(s.run(select="later")["succeeded"])

    def test_follow_never_submits_to_an_unreachable_machine(self):
        s, installed = self.study, self.install()
        self.decide("pick", step("a", "one"))
        (installed / "listing").unlink()
        with patch("praxic.unattended.PATIENCE", 0), self.assertRaisesRegex(Error, "lab"):
            s.follow("pick", machine="lab", every=0.01)
        self.assertFalse((installed / "calls").exists())
        self.assertFalse(s.batches.active())

    def test_follow_with_a_disputed_supplier_never_submits_it_again(self):
        s, installed = self.study, self.install()
        supplier = s.submit("mesh", machine="lab")["pool"]
        listing = installed / "listing"
        listing.write_text(f"praxic-{supplier} 1 up")
        waiting = s.submit("solve")["pool"]
        listing.write_text("office 1 down")
        launch = Follower._launch
        looks = []

        def finish(follower):
            launch(follower)
            looks.append(1)
            self.assertLess(len(looks), 5)
            if len(looks) == 1:
                self.assertEqual(s.batches.state.active()[supplier].outcomes["disputes"], {"1": "office"})
                self.assertFalse(follower.idle)
                self.work(supplier, slot=0)
                self.work(waiting)
                listing.write_text(f"praxic-{supplier} 1 down")
                self.gone("1", state="COMPLETED")

        with patch.object(Follower, "_launch", finish):
            report = s.follow("solve", every=0.01)
        self.assertTrue(report["succeeded"], report)
        self.assertCountEqual(report["pools"], [supplier, waiting])
        self.assertEqual(report["awaits"]["make-mesh"]["state"], "supplied")

    def test_a_hidden_decision_in_a_trace_and_a_preview_of_an_undecided_step(self):
        s = self.study
        self.decide("pick", step("a", "one"))
        with self.assertRaisesRegex(Error, "no data"):
            s.submit("a.out")
        s.run("pick")
        s.tag("hidden-rule", "pick.next", hide=True)
        short = s.trace("a.out", exclude_hidden=True)
        self.assertNotIn("pick.next", str(short["steps"]))
        self.assertIn("pick-steps", short["steps"]["a.out"]["through_hidden"])
        self.says("pick")
        s.tag("later", "a.out")
        preview = s.submit(select="later", dry_run=True)
        self.assertEqual(preview["undecided"], ["a"])
        self.assertEqual(preview["run"], ["pick"])
        self.assertFalse(s.batches.active())
        self.assertEqual(s.show("pick.next")["chose"], ["a"])
        self.assertFalse(s.run(select="later")["succeeded"])
        self.assertEqual(s.check(select="no-longer-chosen")["selected"], 1)
        self.assertEqual(s.submit("a.out", dry_run=True)["not_chosen"], ["a.out"])

    def test_the_decision_prototype_is_not_the_parts_format(self):
        s = self.study
        downgrade(s, 13)
        with sqlite3.connect(s.home / "study.db") as db:
            db.execute("ALTER TABLE data ADD COLUMN followed TEXT")
        db.close()
        with self.assertRaisesRegex(Error, "decisions prototype"):
            open_study(s.root)
        self.assertEqual(s.records.version, 13)

    def chain_ends(self, how):
        s = self.study
        self.script("scancel", "true")
        if how != "cancel":
            self.declare_mesh(": {n:value}; exit 17")
        supplier, waiting = [s.submit(target)["pool"] for target in ("mesh", "solve")]
        launch, looks = Follower._launch, []

        def advance(follower):
            launch(follower)
            looks.append(1)
            self.assertLess(len(looks), 8)
            if len(looks) == 1:
                if how == "cancel":
                    s.cancel(supplier)
                    self.gone("1", state="CANCELLED")
                else:
                    self.work(supplier)
                    self.gone("1")
                if how == "correct":
                    self.declare_mesh()
            elif len(looks) == 2:
                self.assertFalse(follower.idle or follower.stopped)
                if how == "correct":
                    replacement, = follower._own()
                    self.assertEqual(self.log(waiting).at["data mesh"]["batch"], replacement)
                    self.work(replacement, slot=0)
                    self.gone("2", "3", state="COMPLETED")
                else:
                    self.gone("2")
                self.work(waiting)

        with patch.object(Follower, "_launch", advance):
            result = s.follow("solve", every=0.01, idle_seconds=0)
        self.assertIn(waiting, result["pools"])
        self.assertEqual(len(list(self.home.glob("*.args"))), 3 if how == "correct" else 2)
        return result

    def test_follow_remembers_a_failed_supplier_and_its_blocked_work(self):
        report = self.chain_ends("fail")
        self.assertFalse(report["succeeded"])
        self.assertIn("17", report["failed"]["make-mesh"]["error"])
        self.assertIn("make-solve", report["blocked"])
        self.assertEqual(report["awaits"]["make-mesh"]["state"], "failed")

    def test_follow_waits_for_the_worker_to_see_its_suppliers_cancellation(self):
        report = self.chain_ends("cancel")
        self.assertFalse(report["succeeded"])
        self.assertIn("cancelled", report["stopped"])

    def test_follow_supplies_a_correction_to_work_that_already_waits(self):
        report = self.chain_ends("correct")
        self.assertTrue(report["succeeded"], report)
        self.assertEqual(self.study.read("solve"), b"MESH 1\n")
        self.assertEqual(report["awaits"]["make-mesh"]["state"], "supplied")
